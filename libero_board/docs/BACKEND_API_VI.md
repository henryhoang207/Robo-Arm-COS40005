# API cho Backend (Web Console) — simulation LIBERO/Franka

> Áp dụng cho server `libero_board/server.py` (contract `franka_ee_v1`), cập nhật 25/11/2026.
> Simulation hiện là **LIBERO** (tay Franka, chạy trên MuJoCo bên dưới), không còn là sim SO-101 cũ.

## Tóm tắt

| Việc | Endpoint (HTTP `127.0.0.1:8000`) | Xác thực |
|---|---|---|
| Đọc trạng thái | `GET /api/state` | không |
| Đọc ảnh camera | `GET /api/camera/agentview`, `GET /api/camera/wrist` (JPEG) | không |
| Reset lượt mới | `POST /api/operator/reset` | `Authorization: Bearer <operator-token>` |
| Stop (dừng khẩn) | `POST /api/operator/stop` | như trên |
| Start (cho Board chạy lượt này) | `POST /api/operator/start` | như trên |
| Ready (bỏ HOLD) | `POST /api/operator/resume` | như trên |
| Báo Backend còn sống | `POST /api/operator/heartbeat` | như trên |

- Token nằm trong file `libero_board/runtime/.operator-token` (tự tạo khi server chạy lần đầu). Token này **khác** token
  của board.
- Chỉ nhận request từ `127.0.0.1`. Request có header `Origin` (gọi từ trình duyệt) bị từ chối. Backend gọi từ server
  của mình, không gọi thẳng từ frontend.
- **Không có** `/api/evaluation`, `/api/reset`, `/api/stop` như sim cũ. Backend không gửi được lệnh chuyển động;
  chuyển động chỉ do model trên VENTUNO Q gửi qua kênh TCP 5050 riêng.

## Luồng điều khiển một lượt (Board ở chế độ chờ lệnh)

Runner trên Board chạy ở **chế độ chờ lệnh**: nối vào simulation ngay khi app khởi động
(`session_active = true`) rồi đứng chờ. Board chỉ chạy model khi Backend bấm Start.

```
reset (chọn task) ──► status RESETTING (3–15 s) ──► READY, armed=false
start             ──► armed=true ──► Board bắt đầu ──► RUNNING ──► SUCCESS / TIMEOUT
stop (bất cứ lúc nào) ──► HOLD OPERATOR_STOP, lượt ABORTED, armed=false ──► Board quay về chờ
```

- Mỗi lượt (`run_id`) Board chỉ chạy **một lần**. Muốn chạy lại: `reset` rồi `start`.
- `reset` xoá Start cũ (`armed = false`).
- Phía IoT khởi động Board ở chế độ này bằng:
  `python board_runner/deploy_runner.py --wait` (Board thật, model trên NPU), hoặc
  `bash run_wsl.sh runner --wait --policy xvla` (thử trên laptop, model trên GPU).

### Start

```http
POST /api/operator/start
Authorization: Bearer <operator-token>
```

Trả `ok: true, armed: true` nếu lượt đang `READY` (hoặc `RUNNING`) và không HOLD. Bị từ chối (HTTP 409) với
`HOLD_LATCHED` (đang HOLD: gọi `resume` hoặc `reset`), `EPISODE_ENDED` (lượt đã xong: gọi `reset`),
`RESETTING` (đang dựng scene: đợi `status = READY`).

## Request và response

Body là JSON (có thể để trống `{}`). Response luôn là JSON:

- **Thành công**: HTTP `200`, `"ok": true`.
- **Bị từ chối**: HTTP `409`, `"ok": false`, kèm `code`, `code_num`, `reason`.
- Sai token: HTTP `401`. Sai đường dẫn hoặc gọi từ trình duyệt: HTTP `403`.

### Reset

```http
POST /api/operator/reset
Authorization: Bearer <operator-token>
Content-Type: application/json

{"suite": "libero_object", "task_id": 0, "init_state": 0, "seed": 1000}
```

Mọi trường đều tuỳ chọn; trường nào bỏ trống thì giữ giá trị của lượt trước.
`suite`: `libero_spatial | libero_object | libero_goal | libero_10 | libero_90`. `task_id` 0–9 (libero_90: 0–89).
Dựng lại scene mất **3–15 giây**; request trả về khi dựng xong, nên đặt timeout phía Backend ≥ 30 s.
Trong lúc dựng, `GET /api/state` trả `status = "RESETTING"`, và:
- `stop` trả lời **ngay**; scene dựng xong sẽ ở `READY` kèm HOLD `OPERATOR_STOP` (robot không chạy).
- `start`, `resume` và `reset` thứ hai bị từ chối với `code = "RESETTING"`.
Nếu lượt cũ đang chạy, `reset` dừng nó ngay (lượt cũ ghi `ABORTED`, lý do `OPERATOR_RESET`).

```json
{"ok": true, "command": "reset", "run_id": "235dda8398655f02", "status": "READY",
 "hold_latched": false, "hold_reason": "", "step": 0, "end_reason": "",
 "task": {"suite": "libero_goal", "task_id": 2, "init_state": 0, "seed": 1000,
          "description": "put the bowl on the stove"},
 "accepted_sequence": -1, "completed_sequence": -1, "obs_id": 1, "contract": "franka_ee_v1",
 "operator_watch": false}
```

**Cách biết đã thành công**: `ok = true`, `run_id` khác lượt trước, `status = "READY"`, `hold_latched = false`.

### Stop

```http
POST /api/operator/stop
Authorization: Bearer <operator-token>
```

Dừng ngay: xoá mọi lệnh đang chờ, robot đứng yên (HOLD). Nếu lượt đang chạy thì lượt chuyển `ABORTED`.

```json
{"ok": true, "command": "stop", "status": "ABORTED", "hold_latched": true, "hold_reason": "OPERATOR_STOP", "end_reason": "OPERATOR_STOP", "...": "..."}
```

**Cách biết đã thành công**: `ok = true`, `hold_latched = true`, `hold_reason = "OPERATOR_STOP"`. Gọi Stop nhiều lần
vẫn an toàn.

### Ready (bỏ HOLD)

```http
POST /api/operator/resume
Authorization: Bearer <operator-token>
```

- Nếu lượt đang `READY` hoặc `RUNNING`: bỏ HOLD, trả `ok = true`, `hold_latched = false`.
- Nếu lượt đã kết thúc (`SUCCESS`, `TIMEOUT`, `ABORTED`): **không** bỏ HOLD được, trả HTTP `409`,
  `code = "EPISODE_ENDED"`. Khi đó Backend phải gọi **Reset**; Reset tự bỏ HOLD.

Gợi ý cho nút "Ready" trên giao diện: nếu `status` là `READY` hoặc `RUNNING` thì gọi `resume`, còn lại thì gọi `reset`.

### Heartbeat (giám sát Backend)

```http
POST /api/operator/heartbeat
Authorization: Bearer <operator-token>

{"watch": true}
```

- `{"watch": true}`: bật chế độ giám sát. Từ lúc này Backend phải gọi heartbeat **ít nhất mỗi 2 s** (khuyên 1 s).
  Nếu quá **5 s** không có heartbeat trong lúc lượt đang `RUNNING`, sim tự HOLD với lý do `OPERATOR_LOST`, lượt
  chuyển `ABORTED`.
- `{"watch": false}`: tắt giám sát (ví dụ khi Backend tắt có chủ đích).
- Không bật `watch` thì Backend mất kết nối cũng không ảnh hưởng tới simulation.

## `GET /api/state` — các trường Backend cần

| Trường | Ý nghĩa |
|---|---|
| `run_id` | mã lượt chạy; đổi sau mỗi Reset |
| `status` | `RESETTING` (đang dựng scene), `READY` (chờ Start), `RUNNING`, `SUCCESS`, `TIMEOUT`, `ABORTED` |
| `armed` | `true` sau khi Backend bấm Start cho lượt này |
| `end_reason` | lý do kết thúc: `TASK_SUCCESS`, `800 steps`, `OPERATOR_STOP`, `CONNECTION_LOST`, `HEARTBEAT_TIMEOUT`, `OPERATOR_LOST`, `ABORT` |
| `hold_latched` | `true` nếu robot đang bị giữ đứng yên |
| `hold_reason` | `OPERATOR_STOP` (Backend bấm Stop), `OPERATOR_LOST` (Backend mất heartbeat), `CONNECTION_LOST` (board mất kết nối / rút cáp), `HEARTBEAT_TIMEOUT` (board im lặng > 2 s), `ABORT` (board tự dừng) |
| `session_active`, `session_peer` | board (VENTUNO Q) có đang nối không |
| `step`, `sim_time`, `max_steps` | tiến độ lượt chạy (20 bước = 1 giây sim; tối đa 800 bước) |
| `task` | `suite`, `task_id`, `init_state`, `seed`, `description` (câu lệnh của task) |
| `accepted_sequence`, `completed_sequence`, `queue` | số chunk lệnh đã nhận / đã chạy xong / đang chờ |
| `pose` | `eef_pos` (vị trí đầu tay, m, world), `eef_axis_angle`, `eef_base_frame`, `gripper_qpos` (2 ngón, m), `joint_pos` (7 khớp Franka, rad, thứ tự joint1..joint7) — dùng `joint_pos` + `base_pos` để vẽ tay 3D |
| `metrics` | số bước, số chunk, số lần lệnh bị từ chối theo mã |
| `operator` | `watch`, `timeout_s`, `last_heartbeat_age_s` |
| `mcu_execution_verified` | luôn `false` cho tới khi có STM32 trong đường lệnh |

## Xác định success / failed

Không cần `/api/evaluation`; đọc `status` trong `/api/state`:

| `status` | Kết quả |
|---|---|
| `SUCCESS` | Thành công: bộ chấm chuẩn của LIBERO xác nhận đã làm xong task (`end_reason = TASK_SUCCESS`) |
| `TIMEOUT` | Thất bại: hết 800 bước (40 s sim) mà chưa xong |
| `ABORTED` | Bị dừng giữa chừng; xem `end_reason` để biết ai/cái gì dừng |
| `READY` / `RUNNING` | Chưa có kết quả |

## Khi mất kết nối

| Tình huống | Simulation xử lý |
|---|---|
| Backend mất kết nối, **có** bật `watch` | Sau 5 s: HOLD `OPERATOR_LOST`, lượt `ABORTED`, robot đứng yên |
| Backend mất kết nối, **không** bật `watch` | Không ảnh hưởng, lượt chạy tiếp |
| Board (VENTUNO Q) mất kết nối / rút cáp USB-C | Ngay lập tức: HOLD `CONNECTION_LOST`, lượt `ABORTED` |
| Board không gửi heartbeat > 2 s | HOLD `HEARTBEAT_TIMEOUT`, lượt `ABORTED` |

Sau HOLD, robot không tự chạy lại kể cả khi kết nối trở lại. Muốn chạy lượt mới thì gọi Reset.

## Thử nhanh bằng curl (trên máy chạy simulation)

```bash
T=$(cat /mnt/c/RobotArm/libero_board/runtime/.operator-token)
curl -s http://127.0.0.1:8000/api/state
curl -s -X POST -H "Authorization: Bearer $T" -d '{"suite":"libero_goal","task_id":2}' http://127.0.0.1:8000/api/operator/reset
curl -s -X POST -H "Authorization: Bearer $T" http://127.0.0.1:8000/api/operator/stop
curl -s -X POST -H "Authorization: Bearer $T" http://127.0.0.1:8000/api/operator/resume
```
