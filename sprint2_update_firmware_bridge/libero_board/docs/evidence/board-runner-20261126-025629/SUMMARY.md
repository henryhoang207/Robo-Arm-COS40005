# Runner IQ8 trên VENTUNO Q — board-runner-20261126-025629

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init {'vision': 770.9814939998978, 'bart': 248.44167700030084, 'core': 473.38607700021385}
- Task: {'suite': 'libero_spatial', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 30, 'path': 'mcu', 'encoding': 'png', 'run_tag': '20261126-025629-mcu'}
- Kết quả: `[main] RUN_DONE 20261126-025629-mcu run_20261126-025629-mcu.json {"status": "SUCCESS", "end_reason": "TASK_SUCCESS", "step": 75, "hold_reason": "", "code": null}`
- MCU: {'forwarded_setpoints': 85, 'error': None, 'episode_ended_mid_chunk': None, 'final_state': 'HOLD', 'hold_reason': 'ABORT', 'forward': {'n': 85, 'median_ms': 7.14, 'p95_ms': 14.12, 'max_ms': 22.29, 'max_queue': 1}}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 355.29 | 84.08 | 6.53 | 222.19 | 30 | 112.82 | 2233 | 30 | RUNNING |
| 1 | 507.71 | 84.59 | 7.16 | 272.38 | 53 | 102.78 | 2539 | 60 | RUNNING |
| 2 | 331.8 | 83.0 | 5.84 | 222.85 | 36 | 98.33 | 1250 | 75 | SUCCESS |
