"""Tổng hợp số liệu từ các file 02, 04, 05. Chạy: python scripts/summarize.py > 07_tong_hop.txt"""
import json, re, statistics as st
from pathlib import Path
E = Path(__file__).resolve().parents[1]


def q(xs, name):
    xs = sorted(xs); n = len(xs)
    print(f'  {name:<34} n={n:<4} trung vị {st.median(xs):7.1f}   p95 {xs[min(n - 1, int(.95 * n))]:7.1f}   '
          f'nhỏ nhất {xs[0]:7.1f}   lớn nhất {xs[-1]:7.1f} ms')


def rows(f): return [json.loads(x) for x in (E / f).read_text(encoding='utf8').splitlines()]


R = rows('04_franka_30_luot.jsonl'); C = [c for r in R for c in r['chunks']]
print(f"FRANKA (X-VLA, :8766, qua STM32): {sum(r['result'] == 'success' for r in R)}/{len(R)} lượt thành công, {len(C)} chunk")
print(f"  STM32: nhận {sum(r['stm32_accepted'] for r in R)}, từ chối {sum(r['stm32_rejected'] for r in R)}, "
      f"không kiểm tra {sum(r['stm32_unchecked'] for r in R)}; chunk có stm32_ms: {sum('stm32_ms' in c for c in C)}/{len(C)}")
q([c['rtt_ms'] for c in C], 'Tổng, laptop đo (RTT)')
q([c['total_ms'] for c in C], 'Model trên IQ8 (NPU + CPU)')
q([c['stm32_ms'] for c in C], 'IQ8 <-> STM32 (gửi + kiểm tra)')
q([c['rtt_ms'] - c['total_ms'] - c['stm32_ms'] for c in C], 'Còn lại: USB-C + đóng gói')

S = rows('05_so101_12_luot.jsonl'); D = [c for r in S for c in r['chunks'] if c['http'] == 200]
print(f"\nSO-101 (SmolVLA, :8767, không qua STM32): {sum(r['result'] == 'SUCCESS' for r in S)}/{len(S)} lượt thành công, "
      f"{len(D)} chunk, lỗi HTTP {sum(c['http'] != 200 for r in S for c in r['chunks'])}")
for r in S:
    if r['result'] != 'SUCCESS': print(f"  fail: seed {r['seed']}, {r['prompt']}: {r['reason']}")
q([c['rtt_ms'] for c in D], 'Tổng, laptop đo (RTT)')
q([c['total'] for c in D], 'Model trên IQ8 (NPU + CPU)')
q([c['rtt_ms'] - c['total'] for c in D], 'Còn lại: USB-C + đóng gói')

log = (E / '02_app_log.txt').read_text(encoding='utf8')
ok = [float(x) for x in re.findall(r'STM32 (?:NHẬN|ACCEPTED) \(([\d.]+) ms\)', log)]
pb = [(int(a), int(b), float(c)) for a, b, c in re.findall(r'(?:phát xong|finished playing) (\d+) (?:điểm, sai lệch|points,) (\d+)(?: mismatches)?, (?:nhịp giữa hai điểm )?([\d.]+) ms', log)]
print(f'\nLOG APP, từ lúc khởi động 08:04 UTC: STM32 nhận {len(ok)} chunk, từ chối {log.count("TỪ CHỐI") + log.count("STM32 REJECTED")} (đều do kiểm thử có chủ đích), '
      f'mất kết nối STM32 {log.count("KHÔNG gọi được") + log.count("STM32 NOT REACHABLE")}')
print(f'  STM32 phát hết {len(pb)} chunk = {sum(p[0] for p in pb)} điểm, sai lệch {sum(p[1] for p in pb)}; '
      f'{len(ok) - len(pb)} chunk chưa phát hết vì chunk sau tới trước')
print(f'  nhịp giữa hai điểm, trung vị của từng chunk: {min(p[2] for p in pb)} .. {max(p[2] for p in pb)} ms, trung vị chung {st.median(p[2] for p in pb)} ms (đặt 50 ms)')
