# Runner IQ8 trên VENTUNO Q — board-runner-20261126-025926

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init {'vision': 760.4346050002277, 'bart': 237.87470999968718, 'core': 463.97215199976927}
- Task: {'suite': 'libero_object', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 30, 'path': 'mcu', 'encoding': 'png', 'run_tag': '20261126-025926-mcu'}
- Kết quả: `[main] RUN_DONE 20261126-025926-mcu run_20261126-025926-mcu.json {"status": "SUCCESS", "end_reason": "TASK_SUCCESS", "step": 140, "hold_reason": "", "code": null}`
- MCU: {'forwarded_setpoints': 140, 'error': None, 'episode_ended_mid_chunk': 'SUCCESS', 'final_state': 'HOLD', 'hold_reason': 'ABORT', 'forward': {'n': 141, 'median_ms': 7.93, 'p95_ms': 13.8, 'max_ms': 25.41, 'max_queue': 1}}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 344.8 | 83.93 | 6.5 | 223.94 | 31 | 114.9 | 1577 | 30 | RUNNING |
| 1 | 470.15 | 85.82 | 7.45 | 222.78 | 58 | 108.71 | 1519 | 60 | RUNNING |
| 2 | 505.2 | 85.66 | 7.23 | 267.49 | 72 | 115.98 | 1534 | 90 | RUNNING |
| 3 | 386.39 | 83.2 | 6.46 | 223.04 | 67 | 113.81 | 1522 | 120 | RUNNING |
| 4 | 371.19 | 83.26 | 6.13 | 260.57 | 39 | 117.9 | 1070 | 140 | SUCCESS |
