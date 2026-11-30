# Runner IQ8 trên VENTUNO Q — sim_crash

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init None
- Task: {'suite': 'libero_object', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 12, 'path': 'mcu', 'encoding': 'png', 'run_tag': '20261126-034332-mcu', 'policy': 'wiggle', 'fault': '', 'fault_cycle': 2}
- Kết quả: `[main] RUN_FAILED 20261126-034332-mcu LinkError: Connection closed by simulator`
- MCU: {'forwarded_setpoints': 59, 'error': 'BrokenPipeError: [Errno 32] Broken pipe', 'episode_ended_mid_chunk': None, 'final_state': 'HOLD', 'hold_reason': 'ABORT', 'forward': {'n': 59, 'median_ms': 7.44, 'p95_ms': 57.85, 'max_ms': 143.52, 'max_queue': 2}}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
| 0 | None | None | None | None | 36 | 112.04 | 1541 | 30 | RUNNING |
