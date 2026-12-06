# Kịch bản demo (review 29/11): X-VLA trên NPU → STM32 → LIBERO qua một cáp USB-C

Thời lượng ~15 phút. Cần: laptop + VENTUNO Q cắm USB-C (cáp có truyền dữ liệu), App Lab đã mở, 2 terminal WSL Ubuntu,
trình duyệt mở http://localhost:8000. Trong mọi terminal, chạy trước:

```bash
cd /mnt/c/RobotArm/libero_board && source ~/libero/bin/activate
```

## Chuẩn bị (trước giờ demo ~10 phút)

| # | Terminal | Lệnh | Kỳ vọng |
|---|---|---|---|
| P1 | 1 | `bash run_wsl.sh test` | `54 checks, 0 failed` và `Ran 49 tests … OK` |
| P2 | 1 | `bash run_wsl.sh server --record --max-steps 4000` (để chạy suốt buổi) | `[server] dashboard http://127.0.0.1:8000` |
| P3 | 2 | `python board_runner/deploy_runner.py --suite libero_spatial --task-id 0` (chạy khởi động) | `SUCCESS … step 75` |

Nếu P3 báo *App khác đang chạy trên board: ['user:xvla-libero-npu']*: hỏi nhóm AI, rồi thêm `--stop-other-apps` vào các
lệnh `deploy_runner.py` / `fault_tests.py` trong buổi demo; cuối buổi bật lại app của họ (bước 8).

## Bảng STM32 trên dashboard (chỉ vào đây khi nói về firmware)

Ngay dưới hai camera, khung viền xanh **"STM32H5F5 trên VENTUNO Q"**:

| Ô | Ý nghĩa | Lúc demo nói gì |
|---|---|---|
| Badge xanh "Lệnh đang đi qua STM32" / đỏ "Gửi thẳng — KHÔNG qua STM32" | đường lệnh của lượt đang chạy | "mọi lệnh tới tay đều do STM32 phát ra" |
| Badge trạng thái `READY` / `EXECUTING` / `HOLD · lý do` | trạng thái máy trạng thái trong firmware | "đây là firmware đang chạy, đổi trạng thái theo thời gian thực" |
| **Nhịp lệnh tới simulation (đo)** + 30 vạch; **Lịch đặt trong STM32: 50 ms** | khoảng cách đo lúc lệnh tới laptop, gồm cả trễ Bridge và USB-C; lịch 50 ms là giá trị đặt sẵn trong firmware, không phải số đo | "STM32 phát lệnh theo lịch 50 ms; đây là nhịp đo được ở đầu nhận". Vạch đỏ = lệch quá 10 ms |
| Chunk STM32 nhận / từ chối, lần từ chối gần nhất | kết quả kiểm tra của firmware | khi chèn lỗi: "STM32 từ chối: STEP_TOO_LARGE" |
| Nạp 1 chunk vào STM32 | thời gian + số lần gọi RPC qua Bridge (~100 ms, 10 RPC) | "chunk 30 điểm đi qua Bridge/RPC trong 10 gói" |
| Nhật ký sự kiện | PROBE firmware 10100 → OPEN → CHUNK n nhận/từ chối → HOLD | đọc to dòng mới nhất (in đậm) |

## Trong buổi demo (terminal 2, server ở terminal 1 vẫn chạy)

| # | Nói gì | Lệnh | Khán giả thấy |
|---|---|---|---|
| 1 | "Model X-VLA chạy hoàn toàn trên NPU của VENTUNO Q; mỗi chunk lệnh đi qua firmware STM32 rồi mới tới tay robot (simulation LIBERO trên laptop)" | `python board_runner/deploy_runner.py --suite libero_spatial --task-id 0` | Dashboard: tay gắp bát đặt lên đĩa, **SUCCESS bước 75**. Terminal: mỗi vòng `infer ~350 ms` (NPU), `exec ~1,5–2,5 s` |
| 2 | "Task thứ hai, bộ bài khác" | `python board_runner/deploy_runner.py --suite libero_object --task-id 0` | Gắp hộp súp bỏ vào giỏ, **SUCCESS bước 140** |
| 3 | "STM32 là lớp an toàn: chunk có bước nhảy 30 cm bị chặn trước khi tới tay" | `python board_runner/deploy_runner.py --suite libero_object --task-id 0 --policy wiggle --cycles 6 --fault jump --fault-cycle 2` | Terminal: `REJECTED STEP_TOO_LARGE`; dashboard: tay dừng ở **bước 60**, không điểm lỗi nào được chạy |
| 4 | "Mất kết nối giữa chừng: rút cáp USB-C" | `python board_runner/deploy_runner.py --suite libero_object --task-id 0 --policy wiggle --cycles 130 --timeout 400` → khi "Bước" > 60: **rút cáp**, đợi 10 s, **cắm lại** | Dashboard: `HOLD: CONNECTION_LOST`, `ABORTED`, số bước **đứng yên**, cắm lại cũng không tự chạy |
| 5 | "Hệ thống khôi phục bình thường sau sự cố" | `python board_runner/deploy_runner.py --suite libero_spatial --task-id 0` | Lại **SUCCESS bước 75** |
| 6 | (tuỳ chọn, ~5 phút) "Bộ test lỗi tự động trên board" | `python board_runner/fault_tests.py` | `RESULTS.md`: 6/6 PASS |
| 7 | "Evidence" | mở `docs/evidence/board-runner-<mới nhất>/SUMMARY.md` và video `.mp4` cùng thư mục | bảng thời gian từng vòng, video tay gắp |

## Kết thúc

| # | Lệnh |
|---|---|
| 8 | Nếu đã dừng app của nhóm AI: `"$(ls /mnt/c/Users/*/AppData/Local/AppLab/*/data/packages/arduino/tools/adb/*/adb.exe \| tail -1)" shell arduino-app-cli app start user:xvla-libero-npu` |
| 9 | Terminal 1: `Ctrl+C` để tắt server |

## Nếu có sự cố

| Hiện tượng | Xử lý |
|---|---|
| `server simulation chưa chạy` | Chạy lại P2 |
| `Chưa thấy board qua USB-C` | Cắm lại cáp, đợi ~10 s |
| `App khác đang chạy trên board` | Thêm `--stop-other-apps` (đã được phép) |
| `Address already in use` khi bật server | `pkill -f "[s]erver.py"` rồi chạy lại P2 |
| Lần chạy đầu chậm (~40 s mới bắt đầu) | Bình thường: App Lab biên dịch + nạp firmware. Vì vậy có bước P3 |
