"""Đo đường Franka: laptop (LIBERO) -> USB-C -> NPU (X-VLA) -> STM32 -> laptop, qua demo_bridge đang chạy ở :8002.

Chạy trong WSL, thư mục repo nhóm:
  PYTHONPATH=. ~/libero/bin/python <đường dẫn>/measure_franka.py <file .jsonl> [số vòng]
Mỗi chunk ghi: rtt_ms (laptop đo, từ lúc gửi ảnh tới lúc nhận 30 điểm), total_ms (board đo phần model),
stm32_ms (board đo phần STM32 kiểm tra); còn lại là truyền USB-C + đóng gói.
"""
import asyncio, json, sys, time, urllib.request
import websockets
from demo_bridge.record_prompts import PROMPTS, http

B = 'http://127.0.0.1:8002'


def stm():
    return json.load(urllib.request.urlopen('http://127.0.0.1:8080/api/status', timeout=5))['stm32']


async def episode(text):
    while http('GET', B + '/api/health')['episode_running']:
        await asyncio.sleep(1)
    r = http('POST', B + '/api/episodes', {'suite': 'libero_goal', 'task_id': 8, 'instruction': text})
    chunks, end = [], None
    async with websockets.connect(f'ws://127.0.0.1:8002/ws/episodes/{r["episode_id"]}', max_size=None) as ws:
        async for raw in ws:
            m = json.loads(raw)
            if m['type'] == 'chunk':
                chunks.append({'chunk': m['chunk'], 'step': m['step'], 'rtt_ms': m['rtt_ms'], **m['board']})
            elif m['type'] == 'ended':
                end = m
                break
    return r['episode_id'], chunks, end


async def main(path, rounds):
    with open(path, 'w', encoding='utf8') as f:
        for rnd in range(1, rounds + 1):
            for name, text in PROMPTS[:10]:
                g0 = stm()
                eid, chunks, _ = await episode(text)
                await asyncio.sleep(2.0)                 # STM32 phát nốt chunk cuối
                s, g = http('GET', f'{B}/api/episodes/{eid}'), stm()
                row = {'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'round': rnd, 'prompt': text, 'episode': eid,
                       'result': s['result'], 'error': s['error'], 'steps': s['step'], 'wall_s': s['wall_s'],
                       'stm32_accepted': g['chunks_accepted'] - g0['chunks_accepted'],
                       'stm32_rejected': g['chunks_rejected'] - g0['chunks_rejected'],
                       'stm32_unchecked': g['chunks_unchecked'] - g0['chunks_unchecked'],
                       'last_playback': g['last_playback'], 'chunks': chunks}
                f.write(json.dumps(row, ensure_ascii=False) + '\n'); f.flush()
                print(rnd, text, s['result'], len(chunks), row['stm32_accepted'], flush=True)
    print('DONE', flush=True)

asyncio.run(main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 3))
