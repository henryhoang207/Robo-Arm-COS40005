# Runner IQ8 trên VENTUNO Q — iq8_freeze

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init None
- Task: {'suite': 'libero_object', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 12, 'path': 'mcu', 'encoding': 'png', 'run_tag': '20261126-034217-mcu', 'policy': 'wiggle', 'fault': '', 'fault_cycle': 2}
- Kết quả: `[main] RUN_FAILED 20261126-034217-mcu BrokenPipeError: [Errno 32] Broken pipe`
- MCU: {'forwarded_setpoints': 50, 'error': None, 'episode_ended_mid_chunk': None, 'final_state': 'HOLD', 'hold_reason': 'OUTBOX_OVERFLOW', 'forward': {'n': 50, 'median_ms': 7.75, 'p95_ms': 11.79, 'max_ms': 49.76, 'max_queue': 1}}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
| 0 | None | None | None | None | 34 | 106.98 | 1549 | 30 | RUNNING |
