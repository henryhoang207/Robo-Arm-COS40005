# Runner IQ8 trên VENTUNO Q — board-runner-20261126-044219

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init {'vision': 763.2242660001793, 'bart': 240.19643499923404, 'core': 465.0652389991592}
- Task: {'suite': 'libero_spatial', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 30, 'path': 'mcu', 'encoding': 'png', 'run_tag': '20261126-044219-mcu', 'policy': 'xvla', 'fault': '', 'fault_cycle': 2, 'wait': False}
- Kết quả: `[main] RUN_DONE 20261126-044219-mcu run_20261126-044219-mcu.json {"status": "SUCCESS", "end_reason": "TASK_SUCCESS", "step": 75, "hold_reason": "", "code": null}`
- MCU: {'forwarded_setpoints': 87, 'error': None, 'episode_ended_mid_chunk': 'SUCCESS', 'final_state': 'HOLD', 'hold_reason': 'ABORT', 'forward': {'n': 88, 'median_ms': 6.6, 'p95_ms': 14.55, 'max_ms': 23.93, 'max_queue': 1}}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 343.54 | 84.55 | 6.12 | 223.2 | 28 | 105.86 | 2902 | 30 | RUNNING |
| 1 | 442.23 | 87.3 | 7.11 | 223.9 | 55 | 115.33 | 2635 | 60 | RUNNING |
| 2 | 439.81 | 85.23 | 7.73 | 223.47 | 53 | 114.92 | 1371 | 75 | SUCCESS |
