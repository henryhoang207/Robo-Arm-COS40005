# Runner IQ8 trên VENTUNO Q — relay_killed

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init None
- Task: {'suite': 'libero_object', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 12, 'path': 'mcu', 'encoding': 'png', 'run_tag': '20261126-034306-mcu', 'policy': 'wiggle', 'fault': '', 'fault_cycle': 2}
- Kết quả: `[main] RUN_FAILED 20261126-034306-mcu BrokenPipeError: [Errno 32] Broken pipe`
- MCU: {'forwarded_setpoints': 50, 'error': 'ConnectionResetError: [Errno 104] Connection reset by peer', 'episode_ended_mid_chunk': None, 'final_state': 'HOLD', 'hold_reason': 'ABORT', 'forward': {'n': 50, 'median_ms': 6.39, 'p95_ms': 9.52, 'max_ms': 10.1, 'max_queue': 1}}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
| 0 | None | None | None | None | 34 | 90.82 | 1537 | 30 | RUNNING |
