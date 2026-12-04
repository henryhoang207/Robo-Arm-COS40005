# Đo VENTUNO Q — board-bench-20261126-023543

| Hạng mục | Kết quả | Giả định trong contract v1.1 | Đánh giá |
|---|---|---|---|
| Gói Bridge lớn nhất (int32, 5 byte/số) | 41 số | ≥ 34 số (PART 4 điểm) | OK |
| Điểm tối đa mỗi PART theo số đo | 5 | 4 | có thể tăng |
| Độ trễ RPC 3 số (giống PULL) | median 3.7 ms, p95 5.276, max 5.708 | ≪ 50 ms | OK |
| Độ trễ RPC 34 số (gói PART) | median 9.331 ms, p95 10.758 | — |  |
| Số lần gọi RPC mỗi giây | 229.5 | ≥ 40/s (20 điểm + poll) | OK |
| Lệch đồng hồ MCU − IQ8 | -1716464.873 ms (±0.645) | — | dùng để đổi mcu_ms sang giờ IQ8 |
| Firmware: PROBE / OPEN | firmware 10100, OPEN code 0 | 10100, 0 | OK |
| Firmware: chặn chunk nhảy 30 cm | code 13 | 13 STEP_TOO_LARGE | OK |
| Firmware: gửi chunk 30 điểm | code 0, 10 lần gọi, 72.047 ms | 10 lần gọi | OK |
| Firmware: điểm nhận được | 30/30, đúng thứ tự: True | 30, đúng thứ tự | OK |
| Firmware: khoảng cách lịch phát (mcu_ms) | median 50.0, min 50.0, max 50.0 ms | 50 ms | OK |
| Gateway nhận điểm (khoảng cách) | median 50.337, max 53.269 ms | ≈ 50 ms |  |
| Trễ từ lúc đến hạn tới lúc IQ8 nhận | median 6.389, p95 8.837, max 8.926 ms | < 300 ms (outbox 6 điểm) | OK |
| Firmware: IQ8 ngừng kéo 0,8 s | state 0, hold_reason 4 | HOLD (0), OUTBOX_OVERFLOW (4) | OK |
| USB-C RTT | median 6.426 ms | — |  |
| Lệch đồng hồ laptop − board | -670.139 ms (±1.515) | ~1000 ms (Sprint 1) |  |
| Tải 250 KB qua USB-C (≈ 1 obs PNG) | 16.397 ms (122.0 Mbit/s) | — | OK |
| /api/observation (png) thật | RemoteDisconnected: Remote end closed connection without response | — |  |
| /api/observation (jpeg) thật | RemoteDisconnected: Remote end closed connection without response | — |  |

## Model tìm thấy trên board

- `871  /home/arduino/ArduinoApps/xvla-libero-npu/models/xvla_libero_w8a16_fin3_ctx.onnx`
- `873  /home/arduino/ArduinoApps/xvla-libero-npu/models/xvla_libero_bart_w8a16_fin3_ctx.onnx`
- `879  /home/arduino/ArduinoApps/xvla-libero-npu/models/xvla_libero_vision_w8a16_fin3_ctx.onnx`
- `12738902  /home/arduino/ArduinoApps/phantomvaulttzm/python/emotion_model.pt`
- `304898048  /home/arduino/onnx-qnn-experiment/xvla-w8a16-v4/xvla_denoise_core_w8a16_htp_v4.onnx.data`
- `1696647  /home/arduino/onnx-qnn-experiment/xvla-w8a16-v4/xvla_denoise_core_w8a16_htp_v4.onnx`
- `871  /home/arduino/onnx-qnn-experiment/xvla-libero-w8a16/xvla_libero_w8a16_fin3_ctx.onnx`
- `873  /home/arduino/onnx-qnn-experiment/xvla-libero-w8a16/xvla_libero_bart_w8a16_fin3_ctx.onnx`
- `2250075  /home/arduino/onnx-qnn-experiment/xvla-libero-w8a16/xvla_libero_vision_encoder_w8a16_htp.onnx`
- `1698576  /home/arduino/onnx-qnn-experiment/xvla-libero-w8a16/xvla_libero_denoise_core_w8a16_htp.onnx`
- `366038784  /home/arduino/onnx-qnn-experiment/xvla-libero-w8a16/xvla_libero_vision_encoder_w8a16_htp.onnx.data`
- `837092  /home/arduino/onnx-qnn-experiment/xvla-libero-w8a16/xvla_libero_bart_encoder_w8a16_htp.onnx`
- `304898048  /home/arduino/onnx-qnn-experiment/xvla-libero-w8a16/xvla_libero_denoise_core_w8a16_htp.onnx.data`
- `152371200  /home/arduino/onnx-qnn-experiment/xvla-libero-w8a16/xvla_libero_bart_encoder_w8a16_htp.onnx.data`
- `879  /home/arduino/onnx-qnn-experiment/xvla-libero-w8a16/xvla_libero_vision_w8a16_fin3_ctx.onnx`
- `969852  /home/arduino/onnx-qnn-experiment/smolvla-fp16/denoise_core_fp16_htp_v2.onnx`
- `193222500  /home/arduino/onnx-qnn-experiment/smolvla-fp16/denoise_core_fp16_htp_v2.onnx.data`
- `94  /home/arduino/onnx-qnn-experiment/results/smolvla-fp16-expand-isnan-probes-20261102T090331Z/isnan_direct.onnx`
- `106  /home/arduino/onnx-qnn-experiment/results/smolvla-fp16-expand-isnan-probes-20261102T090331Z/isnan_equal_not.onnx`
- `135  /home/arduino/onnx-qnn-experiment/results/smolvla-fp16-expand-isnan-probes-20261102T090331Z/expand_direct.onnx`
- `131  /home/arduino/onnx-qnn-experiment/results/smolvla-fp16-expand-isnan-probes-20261102T090331Z/expand_tile.onnx`
- `161  /home/arduino/onnx-qnn-experiment/results/smolvla-fp16-failure-probes-20261102T090203Z/reshape_allowzero0.onnx`
- `161  /home/arduino/onnx-qnn-experiment/results/smolvla-fp16-failure-probes-20261102T090203Z/reshape_allowzero1.onnx`
- `107  /home/arduino/onnx-qnn-experiment/results/smolvla-fp16-failure-probes-20261102T090203Z/reciprocal_fp16.onnx`
- `106  /home/arduino/onnx-qnn-experiment/results/smolvla-fp16-failure-probes-20261102T090203Z/div_fp16.onnx`
- `127  /home/arduino/onnx-qnn-experiment/results/smolvla-fp16-failure-probes-20261102T090203Z/cumsum_axis_int64.onnx`
- `168  /home/arduino/onnx-qnn-experiment/results/smolvla-fp16-failure-probes-20261102T090203Z/pad_default_zero.onnx`
- `123  /home/arduino/onnx-qnn-experiment/results/smolvla-fp16-failure-probes-20261102T090203Z/cumsum_axis_int32.onnx`
- `194  /home/arduino/onnx-qnn-experiment/results/smolvla-fp16-failure-probes-20261102T090203Z/pad_explicit_fp16_zero.onnx`
- `96691460  /home/arduino/onnx-qnn-experiment/smolvla-w4a16/denoise_core_w8a16_htp_v2.onnx.data`
- `768985  /home/arduino/onnx-qnn-experiment/smolvla-w4a16/denoise_core_w8a16_htp_v2.onnx`
- `714055  /home/arduino/onnx-qnn-experiment/smolvla-w4a16/denoise_core_w4a16_htp.onnx`
- `48399620  /home/arduino/onnx-qnn-experiment/smolvla-w4a16/denoise_core_w4a16_htp.onnx.data`

Toàn bộ kiểm kê: `inventory.txt`.

Tạo lúc 2026-11-26 02:39:34. Dữ liệu gốc: `usb.json`, `bridge.json`, `inventory.txt`.
