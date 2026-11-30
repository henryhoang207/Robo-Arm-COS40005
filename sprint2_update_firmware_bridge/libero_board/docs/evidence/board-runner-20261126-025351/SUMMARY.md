# Runner IQ8 trên VENTUNO Q — board-runner-20261126-025351

- Đường lệnh: **mcu** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init {'vision': 763.9099860002716, 'bart': 235.4652460003308, 'core': 447.0254660000137}
- Task: {'suite': 'libero_spatial', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 30, 'path': 'mcu', 'encoding': 'png', 'run_tag': '20261126-025351-mcu'}
- Kết quả: `[main] RUN_DONE 20261126-025351-mcu run_20261126-025351-mcu.json {"status": "RUNNING", "end_reason": "", "step": 15, "hold_reason": "", "code": null}`
- MCU: {'forwarded_setpoints': 26, 'error': 'simulation rejected setpoint (0,26): QUEUE_FULL 10 setpoints already waiting', 'episode_ended_mid_chunk': None, 'final_state': 'HOLD', 'hold_reason': 'ABORT', 'forward': {'n': 27, 'median_ms': 6.64, 'p95_ms': 12.51, 'max_ms': 14.75, 'max_queue': 1}}

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
