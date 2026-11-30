# Runner IQ8 trên VENTUNO Q — board-runner-20261126-044346

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init {'vision': 768.8604300001316, 'bart': 248.248734000299, 'core': 453.3966559993132}
- Task: {'suite': 'libero_spatial', 'task_id': 1, 'init_state': 0, 'seed': 1000, 'cycles': 30, 'path': 'mcu', 'encoding': 'png', 'run_tag': '20261126-044346-mcu', 'policy': 'xvla', 'fault': '', 'fault_cycle': 2, 'wait': False}
- Kết quả: `[main] RUN_DONE 20261126-044346-mcu run_20261126-044346-mcu.json {"status": "SUCCESS", "end_reason": "TASK_SUCCESS", "step": 117, "hold_reason": "", "code": null}`
- MCU: {'forwarded_setpoints': 120, 'error': None, 'episode_ended_mid_chunk': None, 'final_state': 'HOLD', 'hold_reason': 'ABORT', 'forward': {'n': 120, 'median_ms': 6.67, 'p95_ms': 12.87, 'max_ms': 30.36, 'max_queue': 1}}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 353.88 | 83.84 | 6.57 | 224.15 | 34 | 121.67 | 2236 | 30 | RUNNING |
| 1 | 434.9 | 84.22 | 7.01 | 224.48 | 53 | 108.17 | 2306 | 60 | RUNNING |
| 2 | 335.8 | 83.9 | 6.71 | 224.52 | 30 | 112.7 | 2557 | 90 | RUNNING |
| 3 | 344.97 | 84.11 | 6.31 | 234.81 | 34 | 104.34 | 2152 | 117 | SUCCESS |
