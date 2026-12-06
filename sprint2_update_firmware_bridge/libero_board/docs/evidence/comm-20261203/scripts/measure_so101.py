"""Đo đường SO-101: laptop (MuJoCo) -> USB-C -> NPU (SmolVLA, :8767) -> laptop.

Dùng nguyên SimClient + BoardLink của backend web (code nhóm, không sửa), nhưng trên một simulation riêng ở :9000
để không chiếm web đang mở. Chạy bằng measure_so101.sh.
Mỗi chunk ghi: rtt_ms (laptop đo quanh POST /api/infer) và timings_ms do board trả về (total = phần model).
"""
import asyncio, json, sys, time
from app.settings import Settings
from app.sim_client import SimClient
from app.board_link import BoardLink

COLORS, SEEDS = ['red', 'green', 'blue', 'yellow'], [7, 11, 13]


async def main(path):
    s = Settings(_env_file=None, sim_link='real', board_link='real', sim_url='http://127.0.0.1:9000',
                 board_url='http://127.0.0.1:8767')              # sim_randomize=True như web
    sim = SimClient(s); link = BoardLink(s, sim); chunks = []
    post = link._http.post

    async def timed(p, json=None):
        t = time.perf_counter(); r = await post(p, json=json); rtt = (time.perf_counter() - t) * 1000
        row = {'rtt_ms': round(rtt, 1), 'http': r.status_code}
        if r.status_code == 200:
            d = r.json(); row.update(points=len(d['actions_rad']), **d['timings_ms'])
        chunks.append(row)
        return r
    link._http.post = timed
    k = 0
    with open(path, 'w', encoding='utf8') as f:
        for seed in SEEDS:
            for c in COLORS:
                k += 1; chunks.clear()
                await sim.reset(seed, k, c + '_ball'); await asyncio.sleep(2)
                text = f'pick the {c} cube and put it in the box'
                await link.send_prompt(k, 'smolvla-w8a16', text, seed)
                t = time.time()
                while time.time() - t < 120:
                    st = await sim.get_state()
                    if st.episode_status in ('SUCCESS', 'FAILURE', 'ABORTED') or link._loop_task.done():
                        break
                    await asyncio.sleep(.2)
                ep = (await sim._get_json('/api/evaluation'))['episode']
                link.cancel(); await sim.stop(); await sim.release_hold()
                row = {'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'seed': seed, 'prompt': text, 'result': ep['status'],
                       'reason': ep['reason'], 'sim_s': ep['elapsed_sim_s'], 'chunks': list(chunks)}
                f.write(json.dumps(row) + '\n'); f.flush()
                print(seed, text, ep['status'], ep['reason'], len(chunks), flush=True)
    await link.aclose(); await sim.aclose(); print('DONE', flush=True)

asyncio.run(main(sys.argv[1]))
