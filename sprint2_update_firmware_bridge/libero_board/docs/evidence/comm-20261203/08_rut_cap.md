# Test rút cáp USB-C khi Franka đang chạy, lần 1 (03/12/2026, giờ laptop)

| Giờ | Việc xảy ra | Nguồn |
|---|---|---|
| 17:05:03 | Web bắt đầu lượt 34 "put the bowl on the plate" | `08_web_run34.json` |
| trước 17:05:09,8 | Rút cáp (giờ chính xác không ghi được, xem Giới hạn) | |
| 17:05:09,8 | Web dừng lượt 34: `error` / `board_error`, simulation dừng ở 3,0 giây (60 bước = đúng 2 chunk) | `08_web_run34.json` |
| 17:05:27,5 | Cắm lại, adb thấy board | `08_rut_cap.jsonl` |
| 17:05:27 – 17:07:14 | **Link không tự nối lại**: laptop vẫn không tới được hai model | `08_rut_cap.jsonl` |
| 17:07:14 | Chạy `vla_app/usb_keepalive.py`, nó tạo lại 3 chuyển cổng adb | `08_keepalive.log` |
| 17:07:15 – 17:07:20 | X-VLA, SmolVLA, STM32 rồi `demo_bridge` đều thấy lại | `08_rut_cap.jsonl` |
| 17:08:29 | Franka chạy lại cùng lệnh: success, STM32 nhận 3/3 chunk, sai lệch 0 | `08_chay_lai_franka.jsonl` |
| 17:09:33 | SO-101 chạy lại (khối xanh lá, seed 7): success, 16 chunk | `08_chay_lai_so101.jsonl` |

## Kết luận

- Mất cáp thì lượt đang chạy dừng và báo lỗi; simulation chỉ chạy nốt chunk đã nhận rồi dừng.
- Board không bị ảnh hưởng: cùng boot_id (`fcf62c2e…`), app vẫn là lần chạy từ 08:04:59 UTC, không phải khởi động lại app hay STM32.
- Chunk thứ 3 của lượt 34 (#430) đã được NPU tính xong và STM32 nhận, phát đủ 30 điểm, sai lệch 0 (`08_board_log.txt`),
  nhưng laptop không dùng được chunk này vì cáp đã mất.
- Nguyên nhân không tự nối lại: adb xoá các chuyển cổng khi rút cáp, còn `so101_board/usb_tunnel.py` chỉ tạo chúng một lần lúc khởi động.
  `usb_keepalive.py` kiểm tra mỗi giây và tạo lại khi thiếu. Không sửa code của nhóm.

## Giới hạn

- Máy ghi bật lúc 17:05:15, sau khi cáp đã rút, nên không có giờ rút chính xác.
- `usb_keepalive.py` mới được thử bằng cách bật lên **sau khi** đã cắm lại. Trường hợp chạy sẵn khi rút cáp: xem `09_rut_cap_lan_2.md`.
- Lượt chạy lại Franka đi qua `demo_bridge` (dịch vụ web dùng), lượt SO-101 dùng simulation riêng (:9000), không bấm từ web.
