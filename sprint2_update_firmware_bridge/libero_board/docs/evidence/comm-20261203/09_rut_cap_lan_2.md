# Test rút cáp USB-C lần 2: máy ghi và `usb_keepalive.py` chạy sẵn (03/12/2026, giờ laptop)

| Giờ | Việc xảy ra | Nguồn |
|---|---|---|
| 17:14:40,1 | Web bắt đầu lượt 39 "open the top drawer and put the bowl inside" (Franka) | `09_web_run35_39.jsonl` |
| 17:14:49,1 | STM32 nhận chunk thứ 4 (#446), laptop đã nhận và chạy chunk này | `08_rut_cap.jsonl`, `09_board_log.txt` |
| khoảng 17:14:50,2 | Rút cáp: laptop bắt đầu mất board | `08_rut_cap.jsonl`, `08_keepalive.log` |
| 17:14:52,2 | Simulation chạy hết 4 chunk đã nhận (6,0 giây = 120 bước), xin chunk mới không được; web báo `error` / `board_error` | `09_web_run35_39.jsonl` |
| 17:15:12 | Cắm lại; `usb_keepalive.py` tự tạo lại 3 chuyển cổng | `08_keepalive.log` |
| 17:15:13 – 17:15:14,1 | X-VLA, STM32, SmolVLA rồi `demo_bridge` đều thấy lại board | `08_rut_cap.jsonl` |
| 17:15:29 – 17:15:38 | Franka chạy lại "put the bowl on the plate": success, STM32 nhận 3/3 chunk, sai lệch 0 | `09_chay_lai_franka.jsonl` |
| 17:15:50 | Chạy lại đúng lệnh bị cắt "open the top drawer and put the bowl inside" từ web chính thức (lượt 40): success | `11_web_run40_42.jsonl` |

## Ảnh web

![Web sau lần rút cáp 2](anh_web/09_rut_cap_web_board_error.png)

Ảnh chụp web chính thức **sau khi đã cắm lại cáp**: lượt 39 `Failed · board_error`, 12 giây, simulation dừng ở bước 120 (đúng 4 chunk × 30 điểm),
vận tốc các khớp bằng 0, và `Board OK` vì link đã có lại. Web đợi người dùng bấm Ready rồi mới nhận lệnh mới.

## Kết luận

- Từ lúc mất cáp tới lúc web báo lỗi: khoảng 2 giây. Trong lúc đó simulation chỉ chạy nốt chunk đã nhận và đã được STM32 chấp nhận, rồi dừng.
- Từ lúc cắm lại tới lúc dùng được: khoảng 2 giây, không cần thao tác nào. Lần 1 không có `usb_keepalive.py` thì không tự nối lại (`08_rut_cap.md`).
- Board không khởi động lại (cùng boot_id `fcf62c2e…`), app và STM32 vẫn là lần chạy từ 08:04:59 UTC.
- Giữa hai lần rút, web chính thức chạy bình thường: lượt 35, 36, 38 (Franka) và 37 (SO-101) đều success.

## Giới hạn

- Máy ghi đọc trạng thái mỗi 0,3 giây, `usb_keepalive.py` mỗi 1 giây, nên các mốc giờ lệch được khoảng 1 giây.
- Mới thử rút cáp khi Franka chạy, chưa thử khi SO-101 chạy.
- Cần chạy `usb_keepalive.py` trên Windows cùng lúc với tunnel; nó không tự bật.
