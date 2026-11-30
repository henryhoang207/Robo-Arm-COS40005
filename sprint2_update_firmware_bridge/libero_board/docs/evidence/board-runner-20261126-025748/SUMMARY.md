# Runner IQ8 trên VENTUNO Q — board-runner-20261126-025748

- Đường lệnh: **direct** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)
- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init {'vision': 751.0593819997666, 'bart': 231.34275300026275, 'core': 440.6554949996462}
- Task: {'suite': 'libero_spatial', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 30, 'path': 'direct', 'encoding': 'png', 'run_tag': '20261126-025749-direct'}
- Kết quả: `[main] RUN_DONE 20261126-025749-direct run_20261126-025749-direct.json {"status": "SUCCESS", "end_reason": "TASK_SUCCESS", "step": 75, "hold_reason": "", "code": null}`
- MCU: None

| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 340.7 | 83.07 | 6.05 | 221.82 | 156 | 12 | 2322 | 30 | RUNNING |
| 1 | 349.79 | 83.41 | 6.39 | 224.68 | 39 | 8 | 2369 | 60 | RUNNING |
| 2 | 330.75 | 83.21 | 6.08 | 223.74 | 30 | 8 | 1280 | 75 | SUCCESS |
