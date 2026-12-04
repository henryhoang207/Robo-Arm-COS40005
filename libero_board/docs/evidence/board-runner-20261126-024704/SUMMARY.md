# Runner IQ8 trên VENTUNO Q — board-runner-20261126-024704

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init {'vision': 2073.7702030000946, 'bart': 882.7286349996939, 'core': 1547.3429550002038}
- Task: {'suite': 'libero_spatial', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 30, 'path': 'mcu', 'encoding': 'png'}
- Kết quả: `[main] RUN_DONE run_20261126-024844.json {"status": "ABORTED", "end_reason": "ABORT", "step": 10, "hold_reason": "ABORT", "code": null}`
- MCU: {'forwarded_setpoints': 10, 'error': 'MCU HOLD (OUTBOX_OVERFLOW)', 'episode_ended_mid_chunk': None, 'final_state': 'HOLD', 'hold_reason': 'OUTBOX_OVERFLOW'}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
