# Runner IQ8 trên VENTUNO Q — mcu_reject_jump

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init None
- Task: {'suite': 'libero_object', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 12, 'path': 'mcu', 'encoding': 'png', 'run_tag': '20261126-034126-mcu', 'policy': 'wiggle', 'fault': 'jump', 'fault_cycle': 2}
- Kết quả: `[main] RUN_DONE 20261126-034126-mcu run_20261126-034126-mcu.json {"status": null, "end_reason": null, "step": null, "hold_reason": null, "code": "STEP_TOO_LARGE"}`
- MCU: {'forwarded_setpoints': 60, 'error': None, 'episode_ended_mid_chunk': None, 'final_state': 'HOLD', 'hold_reason': 'ABORT', 'forward': {'n': 60, 'median_ms': 7.59, 'p95_ms': 13.36, 'max_ms': 23.03, 'max_queue': 1}}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
| 0 | None | None | None | None | 38 | 128.17 | 1532 | 30 | RUNNING |
| 1 | None | None | None | None | 65 | 145.3 | 1542 | 60 | RUNNING |
