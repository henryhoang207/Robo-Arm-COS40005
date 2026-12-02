# Robo Arm App — Multi-Arm Robot Monitor (SO-101 & Franka Panda)

Ứng dụng web song ngữ Việt/Anh (React 19 + TypeScript + Three.js + FastAPI backend) để theo dõi và điều khiển hai mô phỏng robot chạy AI trên NPU của bo **Arduino VENTUNO Q**:
- **SO-101 (6 khớp):** chọn vật, gắp và bỏ vào hộp trong `so101sim` (MuJoCo), điều khiển bởi **SmolVLA W8A16 All-NPU** (`so101_board/smolvla_server.py`, `:8767`) hoặc controller tham chiếu.
- **Franka Panda (7 khớp, LIBERO):** nhập câu lệnh tự do (free-text) trong `demo_bridge` (`:8002`), điều khiển bởi **X-VLA LIBERO W8A16 All-NPU** (`user:xvla-libero-npu`).

Khi chạy backend ở chế độ thống nhất (`SO101_MULTI_ARM=true`, dùng `backend/multi-arm.env.example`), thanh đầu trang có nút **SO-101 | Franka Panda** cho phép chuyển đổi trực tiếp giữa hai tay robot ngay trong một trang web (không cần tải lại trang hay sửa `.env`, tự khóa khi robot đang chạy).

## Mô hình 3D và dữ liệu khớp

- **SO-101:** hiển thị URDF 6 khớp (`shoulder_pan`, `shoulder_lift`, `elbow_flex`, `wrist_flex`, `wrist_roll`, `gripper`), bóng lệnh (Command ghost), bảng khớp (đo / lệnh / sai số), biểu đồ quỹ đạo, và 2 camera (`overhead`, `wrist`).
- **Franka Panda:** hiển thị mô hình 3D 7 khớp từ visual STL (`public/robot/panda/panda.urdf`), quỹ đạo đầu kẹp dự kiến nét đứt (`planned_eef_pos_m`) và vị trí đầu kẹp đo được, bảng 7 khớp, biểu đồ đầu kẹp, và 2 camera (`agentview`, `wrist`).

## Chế độ vận hành

- **Chế độ kết nối backend thật (`WebSocketTransport`, mặc định khi phục vụ từ `:8001`):** kết nối tới FastAPI backend (`backend/`), hỗ trợ đầy đủ 5 cấu hình: toàn giả lập, SO-101 local reference, SO-101 SmolVLA All-NPU trên VENTUNO Q, Franka Panda LIBERO X-VLA NPU, và **chế độ 2 tay thống nhất (`multi-arm.env.example`)**. Xem chi tiết ở [`backend/README.md`](./backend/README.md).
- **Chế độ giả lập trong trình duyệt (`MockTransport`):** dùng khi chạy `npm start` độc lập hoặc thêm `?scenario=<tên>` vào URL để kiểm thử các tình huống lỗi mà không cần backend. Không dùng giao diện này thay cho nút dừng khẩn cấp vật lý.

## Cài đặt và chạy

Cần Node.js 20 trở lên.

```bash
npm install
npm start
```

Vite sẽ mở ứng dụng tại `http://localhost:5173`. Nếu không tự mở, nhập địa chỉ này vào trình duyệt Chrome hoặc Edge.

Một số lệnh hữu ích:

```bash
npm run build      # Kiểm tra TypeScript và tạo bản build trong dist/
npm run preview    # Chạy thử bản build
npm run lint       # Kiểm tra ESLint
npm run typecheck  # Kiểm tra kiểu TypeScript
npm test           # Chạy kiểm thử
```

## Cách sử dụng

1. Mở trang **Monitoring** để xem trạng thái robot, dữ liệu khớp và mô hình 3D. Kéo mô hình để đổi góc nhìn; dùng các nút trên thẻ mô hình để đổi chế độ xem và lớp hiển thị.
2. Trong thẻ lệnh, chọn mẫu lệnh và vật thể. Xem trước câu lệnh, sau đó nhấn **Gửi** để bắt đầu tác vụ giả lập. Các nút điều khiển có thể bị khóa khi robot chưa sẵn sàng hoặc dữ liệu không ở trạng thái phù hợp.
3. Nhấn **STOP** để dừng tác vụ giả lập ngay, không cần xác nhận. Chỉ trạng thái đã nhận xác nhận mới được hiển thị là đã dừng; sau khi dừng, nhấn **Sẵn sàng** trước khi gửi lệnh khác.
4. Dùng bảng khớp và biểu đồ để theo dõi vị trí, vận tốc và sai lệch giữa lệnh với trạng thái. Có thể tải log phiên làm việc từ giao diện.
5. Người chỉ cần xem robot: bấm nút **Ẩn bảng khớp và biểu đồ** ở cuối thanh trạng thái (màn hình hẹp hơn 1600 px ghi gọn là **Ẩn chi tiết**). Cột phải được ẩn, cột lệnh rộng hơn một chút, phần còn lại dành cho mô hình 3D và hai camera (camera lớn hơn). Bấm **Hiện bảng khớp và biểu đồ** (hoặc **Hiện chi tiết**) để trở lại bố cục đầy đủ. Lựa chọn được nhớ trong trình duyệt. Trên iPad, khi ẩn thì hai tab Trạng thái khớp và Biểu đồ cũng ẩn.
6. **Lịch sử task** hiện 4 task mới nhất (task đang chạy luôn ở trên cùng). Bấm **Xem thêm** để hiện thêm 4 task trước, **Thu gọn** để quay lại 4 task. Khi mở trang, backend gửi tối đa 50 task gần nhất (`SO101_HISTORY_LIMIT`); toàn bộ lịch sử có ở `GET /api/v1/runs`.
7. Mở **Tutorial** để xem giải thích chi tiết về các trạng thái và thao tác an toàn.

Dải **Chuỗi xử lý** (Camera → AI → Gateway → Robot → Kết quả) tạm bỏ khỏi giao diện, vì hiện chỉ đo được chặng AI. Component `src/components/PipelineStrip.tsx` vẫn giữ để dùng lại ở Project B. Backend không cần sửa: vẫn gửi tin `pipeline` như cũ, web vẫn nhận và lưu nhưng không vẽ.

### Thử các tình huống giả lập

Trong môi trường phát triển, nhấn **Ctrl+Shift+D** để mở bảng chọn kịch bản. Có thể thử các tình huống như robot lỗi, mất USB, dữ liệu cũ, camera đứng hình hoặc STOP không nhận xác nhận. Cũng có thể mở trực tiếp một kịch bản bằng URL, ví dụ:

```text
http://localhost:5173/?scenario=robot-error
```

## Tài liệu dự án

- [`docs/requirements.md`](./docs/requirements.md) — yêu cầu và phạm vi sản phẩm.
- [`docs/sketch.png`](./docs/sketch.png) — phác thảo bố cục giao diện.
- [`design-system/`](./design-system/) — token, kiểu chữ và các thành phần giao diện.
- [`docs/tutorial/`](./docs/tutorial/00-bat-dau.md) — hướng dẫn tự xây lại dự án từ đầu, từng bước (10 chương).
- [`docs/backend-spec.md`](./docs/backend-spec.md) — đặc tả backend (Spec v2).
- [`docs/run-on-one-machine.md`](./docs/run-on-one-machine.md) — chạy simulator và web trên một máy bằng một lệnh (`scripts/demo.sh`), mở từ iPad.
- [`backend/`](./backend/README.md) — backend FastAPI: chạy với MuJoCo giả, SO-101 local reference, SO-101 SmolVLA All-NPU (`so101-board.env.example`), Franka Panda LIBERO X-VLA (`libero.env.example`), hoặc chế độ 2 tay thống nhất (`multi-arm.env.example`), test (`183` BE, trong đó 1 test cần MuJoCo thật / `89` FE).
