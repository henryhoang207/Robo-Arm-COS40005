# Runner IQ8 trên VENTUNO Q — board-runner-20261126-044441

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init {'vision': 758.6549329989793, 'bart': 233.53959599990048, 'core': 443.83467999978166}
- Task: {'suite': 'libero_spatial', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 30, 'path': 'mcu', 'encoding': 'png', 'run_tag': '20261126-044442-mcu', 'policy': 'xvla', 'fault': '', 'fault_cycle': 2, 'wait': False}
- Kết quả: `[main] RUN_DONE 20261126-044442-mcu run_20261126-044442-mcu.json {"status": "SUCCESS", "end_reason": "TASK_SUCCESS", "step": 75, "hold_reason": "", "code": null}`
- MCU: {'forwarded_setpoints': 83, 'error': None, 'episode_ended_mid_chunk': 'SUCCESS', 'final_state': 'HOLD', 'hold_reason': 'ABORT', 'forward': {'n': 84, 'median_ms': 6.26, 'p95_ms': 12.91, 'max_ms': 26.66, 'max_queue': 1}}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 342.57 | 82.94 | 6.06 | 223.96 | 30 | 103.32 | 2011 | 30 | RUNNING |
| 1 | 342.75 | 86.69 | 6.27 | 223.25 | 36 | 114.55 | 2305 | 60 | RUNNING |
| 2 | 446.62 | 85.12 | 7.04 | 223.11 | 55 | 100.04 | 1181 | 75 | SUCCESS |
