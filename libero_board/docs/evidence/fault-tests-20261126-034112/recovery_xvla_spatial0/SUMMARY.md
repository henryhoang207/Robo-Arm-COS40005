# Runner IQ8 trên VENTUNO Q — recovery_xvla_spatial0

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init {'vision': 772.7256239995768, 'bart': 244.63592000029166, 'core': 465.9830640002838}
- Task: {'suite': 'libero_spatial', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 30, 'path': 'mcu', 'encoding': 'png', 'run_tag': '20261126-034406-mcu', 'policy': 'xvla', 'fault': '', 'fault_cycle': 2}
- Kết quả: `[main] RUN_DONE 20261126-034406-mcu run_20261126-034406-mcu.json {"status": "SUCCESS", "end_reason": "TASK_SUCCESS", "step": 75, "hold_reason": "", "code": null}`
- MCU: {'forwarded_setpoints': 83, 'error': None, 'episode_ended_mid_chunk': None, 'final_state': 'HOLD', 'hold_reason': 'ABORT', 'forward': {'n': 83, 'median_ms': 6.95, 'p95_ms': 12.98, 'max_ms': 22.96, 'max_queue': 1}}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 347.65 | 83.37 | 6.3 | 225.27 | 32 | 126.05 | 2103 | 30 | RUNNING |
| 1 | 459.56 | 85.08 | 6.91 | 225.58 | 58 | 113.08 | 2333 | 60 | RUNNING |
| 2 | 468.63 | 85.03 | 7.15 | 223.2 | 57 | 97.45 | 1140 | 75 | SUCCESS |
