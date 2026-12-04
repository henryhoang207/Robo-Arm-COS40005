# Runner IQ8 trên VENTUNO Q — iq8_app_killed

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init None
- Task: {'suite': 'libero_object', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 12, 'path': 'mcu', 'encoding': 'png', 'run_tag': '20261126-034241-mcu', 'policy': 'wiggle', 'fault': '', 'fault_cycle': 2}
- Kết quả: `[main] RUN_DONE 20261126-034241-mcu run_20261126-034241-mcu.json {"status": "ABORTED", "end_reason": "ABORT", "step": 54, "hold_reason": "ABORT", "code": null}`
- MCU: {'forwarded_setpoints': 55, 'error': "RpcError: Request 'franka_mcu_v1' failed: failed to send request: sending request: no such device (3)", 'episode_ended_mid_chunk': None, 'final_state': 'EXECUTING', 'hold_reason': '', 'forward': {'n': 55, 'median_ms': 6.61, 'p95_ms': 9.9, 'max_ms': 15.2, 'max_queue': 1}}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
| 0 | None | None | None | None | 30 | 122.94 | 1515 | 30 | RUNNING |
