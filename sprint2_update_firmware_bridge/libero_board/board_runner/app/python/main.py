"""App Lab entry point của Libero Runner (chạy trong container App Lab trên IQ8).

Một lần Run = một lượt chạy theo config.json:
  1. nạp engine NPU của nhóm AI (xvla_npu_engine.py = bản sao main.py của app xvla-libero-npu, chép lúc deploy)
  2. nối simulation trên laptop qua relay: runtime/control.sock (TCP 5050), runtime/obs.sock (HTTP 18000 -> 8000)
  3. path "mcu": mỗi chunk đi qua STM32 (Bridge "franka_mcu_v1"); path "direct": gửi thẳng tới simulation
Kết quả: results/run_<thời-gian>.json; console in RUN_DONE hoặc RUN_FAILED (deploy_runner.py đọc dòng này).
"""
import json
import os
from pathlib import Path
import threading
import time
import traceback
from types import SimpleNamespace

os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
os.environ.setdefault('OMP_NUM_THREADS', '1')

from arduino.app_utils import App, Bridge  # noqa: E402

APP = Path(__file__).resolve().parents[1]
done = False


def bridge_call_factory():
    lock = threading.Lock()   # pump (PULL) và luồng chính (submit/feedback) không gọi Bridge cùng lúc

    def call(request, timeout=1.0):
        with lock:
            return list(Bridge.call('franka_mcu_v1', request, timeout=timeout))
    return call


def run_once():
    cfg = json.loads((APP / 'config.json').read_text(encoding='utf8'))
    import numpy as np
    import runner as R
    import mcu_link
    from mcu_link import McuGateway, pose6

    npu = []
    engine_init = None
    if cfg.get('policy', 'xvla') == 'xvla':
        from xvla_npu_engine import XVLAOnboardEngine
        t = time.monotonic()
        engine = XVLAOnboardEngine(APP / 'models')
        engine_init = engine.init_ms
        print(f'RUNNER engine ready in {time.monotonic() - t:.1f}s init_ms={engine.init_ms}', flush=True)

        def model(obs):
            rs = obs['robot_state']
            env7, timings = engine.infer_chunk(
                obs['images']['agentview'], obs['images']['wrist'], obs['task']['description'],
                np.asarray(rs['eef_pos'], dtype=np.float32), np.asarray(rs['eef_mat'], dtype=np.float32))
            npu.append(timings)
            return np.asarray(env7, dtype=np.float64)
    else:   # 'wiggle': vòng tròn 3 cm, chạy mãi không SUCCESS — dùng cho test lỗi (cần lượt chạy dài, tất định)
        model = R.WigglePolicy()
        print('RUNNER policy=wiggle (fault-test mode, no NPU)', flush=True)

    # Chèn lỗi có chủ đích (chỉ khi config yêu cầu; dùng cho test lỗi trên board)
    fault, fault_cycle = cfg.get('fault', ''), int(cfg.get('fault_cycle', 2))
    calls = {'n': 0}

    def policy(obs):
        pts = model(obs)
        k = calls['n']
        calls['n'] += 1
        if k == fault_cycle and fault == 'jump':
            pts = np.array(pts, copy=True)
            pts[5:, 0] += 0.30                       # nhảy 30 cm giữa chunk: STM32 phải chặn cả chunk
            print(f'RUNNER FAULT_INJECTED jump at cycle {k}', flush=True)
        if k == fault_cycle and fault == 'crc':
            orig = mcu_link.crc32_points
            mcu_link.crc32_points = lambda wire: orig(wire) ^ 0x5A5A     # CRC sai cho lần gửi này
            policy.restore = lambda: setattr(mcu_link, 'crc32_points', orig)
            print(f'RUNNER FAULT_INJECTED crc at cycle {k}', flush=True)
        elif getattr(policy, 'restore', None):
            policy.restore()
            policy.restore = None
        return pts

    path = cfg.get('path', 'mcu')
    link = R.BoardLink(token=cfg['token'], client='iq8-xvla-npu', path=path,
                       mcu='stm32' if path == 'mcu' else '',
                       control_unix=APP / 'runtime' / 'control.sock', http_unix=APP / 'runtime' / 'obs.sock')
    gateway = None
    if path == 'mcu':
        gateway = McuGateway(link, bridge_call_factory())
        print(f'RUNNER STM32 probe: {gateway.probe()}', flush=True)
    args = SimpleNamespace(no_reset=False, suite=cfg.get('suite', 'libero_object'), task_id=int(cfg.get('task_id', 0)),
                           init_state=int(cfg.get('init_state', 0)), seed=int(cfg.get('seed', 1000)),
                           cycles=int(cfg.get('cycles', 30)), execute=int(cfg.get('execute', 30)),
                           encoding=cfg.get('encoding', 'png'), policy=cfg.get('policy', 'xvla'))
    log = {'policy': 'xvla-npu-w8a16' if engine_init else cfg.get('policy'), 'path': path,
           'started': time.strftime('%Y-%m-%d %H:%M:%S'), 'engine_init_ms': engine_init, 'cycles': [],
           'config': {k: v for k, v in cfg.items() if k != 'token'}}
    if gateway is not None:
        log['mcu_probe_at_start'] = gateway.last_probe
    if cfg.get('wait'):
        # Chế độ chờ lệnh: Backend chọn task (/api/operator/reset) và bấm Start (/api/operator/start).
        out = APP / 'results'
        out.mkdir(exist_ok=True)
        count = {'n': 0}

        def save(ep):
            count['n'] += 1
            ran = [c for c in ep['cycles'] if 'exec_ms' in c]
            for rec, tm in zip(ran, npu[-len(ran):] if ran else []):
                rec['npu'] = tm
            ep.update(engine_init_ms=engine_init, path=path,
                      policy='xvla-npu-w8a16' if engine_init else cfg.get('policy'))
            p = out / f'episode_{cfg.get("run_tag", "wait")}_{count["n"]:03d}.json'
            p.write_text(json.dumps(ep, indent=1), encoding='utf8')
            print(f'EPISODE_DONE {cfg.get("run_tag", "-")} {p.name} {json.dumps(ep.get("final", {}))}', flush=True)

        print('RUNNER WAIT_MODE ready: waiting for operator start', flush=True)
        try:
            R.serve(link, lambda: policy, args, gateway, on_episode=save)
        finally:
            if gateway is not None:
                gateway.stop_pump()
                gateway.abort()
            link.close()
        log['final'] = {'status': 'WAIT_MODE_ENDED', 'episodes': count['n']}
        return out / 'wait_mode', log
    try:
        R._run(args, link, policy, log, gateway)
    finally:
        if gateway is not None:
            gateway.stop_pump()
            gateway.abort()
            log['mcu'] = {'forwarded_setpoints': gateway.forwarded, 'error': gateway.error,
                          'episode_ended_mid_chunk': gateway.episode_ended,
                          'final_state': gateway.mcu_state, 'hold_reason': gateway.mcu_hold_reason,
                          'forward': gateway.forward_stats()}
        link.close()
        ran = [c for c in log['cycles'] if 'exec_ms' in c]
        for rec, tm in zip(ran, npu):
            rec['npu'] = tm
        out = APP / 'results'
        out.mkdir(exist_ok=True)
        path_out = out / f'run_{cfg.get("run_tag") or time.strftime("%Y%m%d-%H%M%S")}.json'
        path_out.write_text(json.dumps(log, indent=1), encoding='utf8')
    return path_out, log


def loop():
    global done
    if done:
        time.sleep(1)
        return
    done = True
    # run_tag: deploy_runner.py chỉ nhận dòng RUN_DONE/RUN_FAILED có đúng mã của lượt mình
    # (`app logs --follow` in lại cả log của lượt trước).
    try:
        tag = json.loads((APP / 'config.json').read_text(encoding='utf8')).get('run_tag', '-')
    except Exception:  # noqa: BLE001
        tag = '-'
    try:
        path, log = run_once()
        print(f'RUN_DONE {tag} {path.name} {json.dumps(log.get("final", {}))}', flush=True)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        print(f'RUN_FAILED {tag} {type(exc).__name__}: {exc}', flush=True)


App.run(user_loop=loop)
