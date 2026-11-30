# Runner IQ8 trên VENTUNO Q — mcu_reject_crc

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init None
- Task: {'suite': 'libero_object', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 12, 'path': 'mcu', 'encoding': 'png', 'run_tag': '20261126-034154-mcu', 'policy': 'wiggle', 'fault': 'crc', 'fault_cycle': 2}
- Kết quả: `[main] RUN_DONE 20261126-034154-mcu run_20261126-034154-mcu.json {"status": null, "end_reason": null, "step": null, "hold_reason": null, "code": "CRC_MISMATCH"}`
- MCU: {'forwarded_setpoints': 60, 'error': None, 'episode_ended_mid_chunk': None, 'final_state': 'HOLD', 'hold_reason': 'ABORT', 'forward': {'n': 60, 'median_ms': 6.79, 'p95_ms': 11.68, 'max_ms': 11.89, 'max_queue': 1}}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
| 0 | None | None | None | None | 32 | 122.0 | 1540 | 30 | RUNNING |
| 1 | None | None | None | None | 45 | 137.36 | 1528 | 60 | RUNNING |
