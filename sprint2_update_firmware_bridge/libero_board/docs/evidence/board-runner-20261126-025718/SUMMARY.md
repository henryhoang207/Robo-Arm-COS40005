# Runner IQ8 trên VENTUNO Q — board-runner-20261126-025718

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init {'vision': 755.4171440001483, 'bart': 231.33382400010305, 'core': 464.3513230003009}
- Task: {'suite': 'libero_object', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 30, 'path': 'mcu', 'encoding': 'png', 'run_tag': '20261126-025719-mcu'}
- Kết quả: `[main] RUN_DONE 20261126-025719-mcu run_20261126-025719-mcu.json {"status": "SUCCESS", "end_reason": "TASK_SUCCESS", "step": 140, "hold_reason": "ABORT", "code": null}`
- MCU: {'forwarded_setpoints': 140, 'error': 'MCU HOLD (ABORT)', 'episode_ended_mid_chunk': 'SUCCESS', 'final_state': 'HOLD', 'hold_reason': 'ABORT', 'forward': {'n': 141, 'median_ms': 7.57, 'p95_ms': 15.43, 'max_ms': 21.5, 'max_queue': 1}}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 365.5 | 83.3 | 6.75 | 223.64 | 36 | 117.01 | 1561 | 30 | RUNNING |
| 1 | 517.6 | 86.15 | 7.88 | 270.1 | 72 | 107.66 | 1539 | 60 | RUNNING |
| 2 | 333.64 | 84.35 | 6.82 | 222.52 | 33 | 112.75 | 1530 | 90 | RUNNING |
| 3 | 455.22 | 85.5 | 7.21 | 226.2 | 64 | 108.67 | 1556 | 120 | RUNNING |
