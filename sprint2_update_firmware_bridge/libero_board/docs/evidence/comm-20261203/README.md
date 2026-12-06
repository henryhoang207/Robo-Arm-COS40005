# Bằng chứng giao tiếp IQ8 ↔ STM32 và model ↔ simulation (03/12/2026)

Board: Arduino VENTUNO Q, app `user:vla-npu-dual`, firmware STM32 `franka_mcu` 10100 (1.1.0). Laptop nối board bằng cáp USB, đầu phía board là USB-C, đầu phía laptop là USB-A (adb forward). "USB-C" trong các file này chỉ đường nối đó.

```
FRANKA   laptop LIBERO --USB-C, TCP 8766--> X-VLA trên NPU (IQ8) --Bridge/RPC--> STM32H5F5 kiểm tra chunk
         laptop LIBERO <------- 30 điểm gốc ------- IQ8 <---- nhận / từ chối ---- STM32 (nhận: phát lại 20 Hz để đối chiếu)
SO-101   laptop MuJoCo --USB-C, HTTP 8767--> SmolVLA trên NPU (IQ8) --> laptop MuJoCo        (không qua STM32)
```

## Kết quả (chi tiết: `07_tong_hop.txt`)

| | Franka (X-VLA) | SO-101 (SmolVLA) |
|---|---|---|
| Lượt thành công | 30/30 (10 lệnh LIBERO Goal × 3) | 11/12 (4 màu × 3 seed) |
| Chunk | 121 | 207, không lỗi HTTP |
| Tổng thời gian một chunk, laptop đo (trung vị) | 583 ms | 574 ms |
| – model trên IQ8 | 362 ms | 531 ms |
| – IQ8 ↔ STM32 | 124 ms | không có |
| – còn lại: USB-C + đóng gói | 43 ms | 44 ms |

Các dòng con là trung vị của từng phần nên cộng lại không khớp hẳn với tổng.

IQ8 ↔ STM32, toàn bộ log từ lúc app khởi động (08:04 UTC):
- STM32 nhận 420 chunk; từ chối 4, cả 4 đều do kiểm thử có chủ đích; không lần nào mất kết nối.
- STM32 phát lại 420 chunk = 12 600 điểm, sai lệch 0; nhịp trung vị 50,0 ms (đặt 50 ms).

Rút cáp USB-C khi Franka đang chạy (2 lần): web dừng lượt và báo `board_error`, board/app/STM32 không khởi động lại. Có
`usb_keepalive.py` chạy sẵn thì link tự nối lại khoảng 2 giây sau khi cắm; không có thì không tự nối lại.

## File

| File | Nội dung |
|---|---|
| `01_board_state.txt` | app đang chạy, phiên bản, SHA-256 của code và firmware trên board |
| `02_app_log.txt` | log app từ lúc khởi động: từng chunk NPU và STM32 |
| `03_*_status_*.json` | `/api/status` của hai model, trước và sau khi đo |
| `04_franka_30_luot.jsonl`, `05_so101_12_luot.jsonl` | số liệu thô từng lượt, từng chunk |
| `06_stm32_tu_choi.txt` | hai yêu cầu sai có chủ đích, STM32 từ chối, laptop nhận lỗi |
| `08_rut_cap.md` | test rút cáp USB-C khi Franka đang chạy: diễn biến, kết luận, giới hạn |
| `09_rut_cap_lan_2.md` | lần 2, có `usb_keepalive.py` chạy sẵn: tự nối lại khoảng 2 giây sau khi cắm |
| `08_*`, `09_*` còn lại | dữ liệu thô của hai lần rút cáp (`08_rut_cap.jsonl`, `08_keepalive.log` chứa cả hai lần) |
| `10_*` | bản chữ tiếng Anh: log trước và sau khi khởi động lại app lúc 17:26, một lượt Franka (success, 3/3 chunk), hai yêu cầu sai bị từ chối, SHA-256 trên board |
| `anh_web/11_app_lab_log_stm32_accepted.png` | ảnh log App Lab của lượt web 42 (Franka "put the bowl on the plate", 17:30:26, success): IQ8 tính 3 chunk, STM32 nhận cả 3, phát đủ 30 điểm mỗi chunk, sai lệch 0. Log gốc: `11_app_log_luot_42.txt`, `11_web_run40_42.jsonl` |
| `anh_web/12_app_lab_log_stm32_rejected.png` | ảnh log App Lab lúc 17:32:37: hai yêu cầu sai **có chủ đích** (`scripts/reject_test.py`), STM32 từ chối cả hai, laptop nhận lỗi thay vì chunk. Log gốc: `12_stm32_tu_choi.txt` |
| `anh_web/13_board_ventuno_q_noi_laptop.jpg` | ảnh chụp thật lúc 17:33 (đồng hồ trên laptop): board VENTUNO Q nối laptop bằng cáp USB màu trắng (USB-C phía board), laptop đang mở web chính thức ở Franka |
| `anh_web/` | ảnh web chính thức khi chạy Franka và SO-101, và sau lần rút cáp 2 |
| `scripts/` | script đo và tổng hợp để chạy lại |

## Giới hạn và điều kiện đo

- STM32 **kiểm tra** chunk và phát lại để đối chiếu. Simulation trên laptop vẫn tự giữ nhịp, không dùng các điểm STM32 phát.
- SO-101 chưa qua STM32.
- Franka đo qua `demo_bridge` (:8002), dịch vụ mà web dùng. SO-101 đo bằng code điều khiển của backend web trên một
  simulation riêng (:9000), vì lúc đó web đang có người dùng: vài lượt trên web chạy cùng lúc nên độ trễ lớn nhất
  của SO-101 (2184 ms) có thể do tranh tài nguyên.
- Lượt SO-101 fail: khối đỏ, seed 11, hết giờ 60 giây; 30 chunk đều nhận bình thường nên không phải lỗi giao tiếp.
- `sketch.yaml` trên board khác bản trong repo: App Lab tự bỏ dòng `Arduino_RouterBridge` khi khởi động app. Code firmware
  (`.cpp`, `.h`, `.ino`) trùng SHA-256 với repo.
- Test rút cáp: link chỉ tự nối lại khi `vla_app/usb_keepalive.py` đang chạy; chưa thử rút cáp khi SO-101 đang chạy.
- Số liệu ở trên và file `02`–`09` đo với bản có dòng log tiếng Việt. 17:26 app khởi động lại với bản chữ tiếng Anh: chỉ đổi comment và câu
  thông báo, logic giữ nguyên; SHA-256 vì vậy khác `01_board_state.txt`, xem `10_sha256_ban_tieng_anh.txt`.
