# Hợp đồng giao tiếp `franka_ee_v1`

> Phiên bản 1.1 — 25/11/2026 (v1 chốt 23/11; v1.1 thêm đường lệnh qua STM32, mục 8).
> Áp dụng cho board mode LIBERO/Franka trong `C:\RobotArm\libero_board\`.
> Code tham chiếu: `contract.py` (quy tắc kiểm tra), `sim_core.py` (trạng thái), `server.py` (đường truyền),
> `fw/sketch/franka_mcu.{h,cpp}` (firmware STM32), `mcu_link.py` (gateway IQ8 + MCU giả).

## 1. Phạm vi

```
VENTUNO Q                                              USB-C (adb reverse)          LAPTOP (WSL)
┌──────────────────────────────────────────┐                                     ┌──────────────────────────────┐
│ IQ8: runner + model xvla-libero          │  TCP 5050  (điều khiển, JSON) ─────►│ server.py                    │
│   └─(Phase 2) STM32H5F5 qua Bridge/RPC   │  HTTP 18000→8000 (quan sát)  ◄──────│  LIBERO (Franka, robosuite)  │
└──────────────────────────────────────────┘                                     │  chấm điểm, HOLD, log, video │
                                                                                 └──────────────────────────────┘
```

- Chỉ có simulation chạy trên laptop. Model và STM32 nằm trên VENTUNO Q.
- Có hai đường lệnh, chọn khi mở phiên (`HELLO.path`):
  - `direct` (v1): runner gửi `ACTION_CHUNK` thẳng tới server.
  - `mcu` (v1.1): runner → gateway trên IQ8 → STM32 kiểm tra theo mục 6 và tự phát từng điểm 20 Hz → gateway
    chuyển từng điểm tới server bằng `SETPOINT` (mục 8).
- **Server luôn kiểm tra lại**, kể cả khi lệnh đã qua STM32 (hai lớp chặn).
- `mcu_execution_verified` trong `/api/state` luôn là `false`. Trường `mcu` chỉ là thông tin gateway tự khai
  (`emulated` = MCU giả chạy lõi firmware trên laptop, `stm32` = board thật); nó không phải bằng chứng.

## 2. Đơn vị và hệ toạ độ

| Đại lượng | Quy ước |
|---|---|
| Độ dài | mét |
| Góc | radian |
| Thời gian | giây; nhịp điều khiển **20 Hz** (mỗi điểm = 0,05 s) |
| Hệ toạ độ lệnh | **world frame của LIBERO**, giống `robot_state.eef_pos` |
| Hướng | axis-angle (rx, ry, rz), độ dài vector ≤ π, **trong hệ của `robot_state.eef_mat`** |
| Gripper | số trong [-1, 1]; **-1 = mở, +1 = đóng** |

Một điểm lệnh có 7 số: `[x, y, z, rx, ry, rz, gripper]`. Đây là **tư thế tuyệt đối** của đầu tay
(robosuite OSC với `control_delta=False`), đúng thứ X-VLA xuất ra sau bộ hậu xử lý `ee6d → axis-angle`.

**Cảnh báo đã kiểm chứng ngày 23/11:**

1. `eef_quat` trong observation lệch 90° quanh trục z so với hệ của bộ điều khiển. Muốn giữ nguyên tư thế, lấy hướng
   từ `eef_mat` (giữ 40 bước: trôi 0,0 mm) chứ không từ `eef_quat`.
2. Gốc robot khác nhau giữa các scene: `libero_object` (-0,6; 0; 0), `libero_spatial`/`goal` (-0,66; 0; 0,912),
   `libero_10` (-0,51; 0; 0,42). Vì vậy **vùng làm việc được kiểm tra theo hệ gốc robot** (`eef_pos - base_pos`).
   Tư thế ban đầu theo hệ gốc gần như giống nhau ở cả 4 bộ bài: (0,45; -0,01; 0,25–0,28).

## 3. Kết nối

| Kênh | Laptop | Board (sau `adb reverse`) | Nội dung |
|---|---|---|---|
| Điều khiển | TCP `127.0.0.1:5050` | `127.0.0.1:5050` | JSON, một object mỗi dòng (`\n`), tối đa 64 KiB/dòng |
| Quan sát | HTTP `127.0.0.1:8000` | `127.0.0.1:18000` | `/api/observation`, `/api/state`, dashboard |

```bash
adb reverse tcp:5050 tcp:5050
adb reverse tcp:18000 tcp:8000
```

- Server chỉ nghe `127.0.0.1`. Không có đường LAN.
- Xác thực bằng token trong `runtime/.board-token` (tự tạo lần đầu, ≥ 16 ký tự). Khi lên board, đẩy file này qua `adb push`.
- Chỉ một phiên điều khiển tại một thời điểm; phiên thứ hai nhận `BUSY`.
- HTTP chỉ đọc, **trừ API người vận hành** `POST /api/operator/{reset,stop,resume,heartbeat}` dành cho Backend Web
  Console (token riêng `runtime/.operator-token`, chỉ localhost). API này không gửi được chuyển động; chunk chỉ đi
  qua TCP. Chi tiết: `docs/BACKEND_API_VI.md`.

## 4. Các message

Mọi lệnh thay đổi trạng thái mang `"contract": "franka_ee_v1"` và `session_id`; lệnh trong một lượt chạy mang thêm `run_id`.

### HELLO → WELCOME

```json
{"type": "HELLO", "contract": "franka_ee_v1", "token": "<token>", "client": "runner-xvla"}
```
```json
{"type": "WELCOME", "session_id": "…", "run_id": "…", "contract": "franka_ee_v1", "action_dim": 7,
 "control_hz": 20, "max_points": 64, "heartbeat_timeout_s": 2.0, "limits": {…},
 "status": "READY", "task": {…}, "base_pos": [-0.6, 0, 0], "hold_latched": false,
 "accepted_sequence": -1, "mode": "lockstep"}
```

### PING → PONG (heartbeat)

Gửi ít nhất mỗi **0,5 s** (runner mẫu gửi mỗi 0,3 s). Quá **2 s** không có message nào trong khi robot đang có lệnh
→ HOLD (`HEARTBEAT_TIMEOUT`). Heartbeat đến muộn **không** tự bỏ HOLD.

### GET_STATE → STATE

Trả toàn bộ `/api/state` (xem mục 7).

### RESET → RESET_OK

```json
{"type": "RESET", "contract": "franka_ee_v1", "session_id": "…",
 "suite": "libero_object", "task_id": 0, "init_state": 0, "seed": 1000}
```
Dựng lại scene (mất 3–15 s), tạo `run_id` mới, xoá HOLD, đưa `sequence_id` về -1. Trả về `task.description`
(câu lệnh cho model), `base_pos`, `max_steps`. `suite`: `libero_spatial | libero_object | libero_goal | libero_10 | libero_90`.

### ACTION_CHUNK → ACK hoặc REJECTED

```json
{"type": "ACTION_CHUNK", "contract": "franka_ee_v1", "run_id": "…", "session_id": "…",
 "sequence_id": 0, "obs_id": 31,
 "points": [[-0.1479, -0.0041, 0.2415, -2.1869, -2.2022, 0.0623, -1.0], "… tối đa 64 điểm"],
 "source": "runner", "label": "xvla#0"}
```

- `sequence_id`: uint32, tăng nghiêm ngặt trong một lượt chạy.
- `obs_id`: observation mà model đã dùng để tính chunk này.
- **Cả chunk hợp lệ mới được nhận** (all-or-nothing). Một điểm sai là từ chối cả chunk, không chạy nửa chunk.
- ACK nghĩa là "đã vào hàng đợi", **không** phải "đã chạy xong". Theo dõi `completed_sequence` để biết chunk xong.

### ABORT / RESUME

- `ABORT`: dừng ngay, xoá hàng đợi, HOLD; lượt đang chạy thành `ABORTED`.
- `RESUME`: bỏ HOLD nếu phiên đang khoẻ. Không biến lượt `ABORTED` thành chạy tiếp; muốn chạy lại thì `RESET`.

## 5. Observation — `GET /api/observation?encoding=png|jpeg`

Ảnh và trạng thái lấy từ **cùng một bước vật lý**.

```json
{"contract": "franka_ee_v1", "run_id": "…", "obs_id": 31, "step": 30, "sim_time": 1.5, "status": "RUNNING",
 "task": {"suite": "libero_object", "task_id": 0, "description": "pick up the alphabet soup and place it in the basket"},
 "robot_state": {"eef_pos": [3], "eef_mat": [[3],[3],[3]], "eef_quat": [4], "gripper_qpos": [2], "gripper_qvel": [2],
                 "joint_pos": [7], "joint_vel": [7], "base_pos": [3]},
 "images": {"agentview": "<base64>", "wrist": "<base64>"}, "encoding": "png", "image_shape": [256, 256, 3]}
```

- Ảnh là ảnh **RAW** của LIBERO (`agentview_image`, `robot0_eye_in_hand_image`), 256×256, **chưa lật**. Đúng thứ
  lerobot `LiberoEnv` đưa cho policy; X-VLA tự lật ảnh agentview trong bộ tiền xử lý.
- `png` là ảnh không mất mát (≈ 100–150 KB/ảnh); nên dùng khi chạy model. `jpeg` (q=95) nhỏ hơn, dùng cho xem.
- State cho X-VLA: `eef_pos` + 6D rotation lấy từ `eef_mat` (bộ tiền xử lý của lerobot tự làm việc này).

## 6. Quy tắc kiểm tra (thứ tự áp dụng)

| # | Kiểm tra | Mã | Số |
|---|---|---|---|
| 1 | JSON object, đủ trường, đúng kiểu | `BAD_MESSAGE` | 1 |
| 2 | `contract` = `franka_ee_v1` | `BAD_CONTRACT` | 2 |
| 3 | `session_id` là phiên hiện tại | `STALE_SESSION` | 4 |
| 4 | `run_id` là lượt hiện tại | `STALE_RUN` | 3 |
| 5 | Không HOLD | `HOLD_LATCHED` | 15 |
| 6 | Lượt đang READY/RUNNING | `EPISODE_ENDED` | 16 |
| 7 | `sequence_id` > lần nhận trước | `STALE_SEQUENCE` | 5 |
| 8 | 1–64 điểm, mỗi điểm đủ 7 số | `BAD_LENGTH` | 7 |
| 9 | Không NaN/Inf | `NOT_FINITE` | 8 |
| 10 | ‖axis-angle‖ ≤ π | `BAD_ROTATION` | 10 |
| 11 | gripper trong [-1, 1] | `BAD_GRIPPER` | 11 |
| 12 | `obs_id` thuộc lượt này và không cũ quá `max_obs_age_s` (thời gian sim) | `STALE_OBSERVATION` | 6 |
| 13 | Hàng đợi còn chỗ (đang chạy + đang chờ < 2) | `QUEUE_FULL` | 14 |
| 14 | Mọi điểm trong hộp vùng làm việc và trong tầm với (hệ gốc robot) | `OUT_OF_WORKSPACE` | 9 |
| 15 | Điểm đầu gần tư thế bắt đầu* | `FIRST_JUMP_TOO_LARGE` | 12 |
| 16 | Hai điểm liên tiếp không cách quá xa | `STEP_TOO_LARGE` | 13 |
| — | Token sai / phiên khác đang giữ | `NOT_AUTHENTICATED` / `BUSY` | 17 / 18 |
| — | (v1.1) thiếu gói / gói lệch thứ tự ở MCU | `CHUNK_INCOMPLETE` | 19 |
| — | (v1.1) CRC chunk sai ở MCU | `CRC_MISMATCH` | 20 |
| — | (v1.1) lệnh không đúng đường của phiên | `WRONG_PATH` | 21 |

\* Tư thế bắt đầu = điểm cuối của chunk đang chờ trước nó, hoặc tư thế đo hiện tại nếu hàng đợi trống.
Khoảng cách hướng tính bằng góc giữa hai ma trận quay, nên vector axis-angle đổi dấu ở ±π không bị coi là nhảy.

Giá trị mặc định (`contract.DEFAULT_LIMITS`):

| Thông số | Giá trị | Ghi chú |
|---|---|---|
| `workspace_min_m` / `workspace_max_m` | (0,05; -0,60; -0,15) / (0,90; 0,60; 0,95) | hệ gốc robot |
| `max_reach_m` | 0,95 | Franka với tới ~0,855 m |
| `max_step_pos_m` / `max_step_rot_rad` | 0,05 / 0,35 | mỗi nhịp 0,05 s → 1 m/s, 7 rad/s |
| `max_first_pos_m` / `max_first_rot_rad` | 0,15 / 0,80 | X-VLA đo được ≤ 0,04 m |
| `max_obs_age_s` | 15 | thời gian sim; ở lockstep luôn là 0 |
| heartbeat timeout | 2,0 s | |
| hàng đợi | 2 chunk | bộ đệm đôi, giống firmware |
| `max_steps` | 800 | 40 s sim, giống demo E5 |

Đây là giới hạn vận hành của simulation, **chưa phải thông số an toàn của robot thật**. X-VLA chưa từng bị từ chối
trên 4 bộ bài (mục 9); có thể siết lại sau khi có thêm log.

## 7. Trạng thái

**Lượt chạy (`status`)**: `READY` → (nhận chunk đầu) `RUNNING` → `SUCCESS` (bộ chấm của LIBERO `check_success`)
| `TIMEOUT` (hết `max_steps`) | `ABORTED` (ABORT, mất kết nối, mất heartbeat). Kết thúc thì xoá hàng đợi.

**HOLD**: chốt lại khi ABORT, mất kết nối TCP (`CONNECTION_LOST`) hoặc mất heartbeat (`HEARTBEAT_TIMEOUT`) trong lúc
robot còn lệnh; hoặc khi Backend bấm Stop (`OPERATOR_STOP`), hay Backend đang giám sát mà mất heartbeat quá 5 s
trong lúc lượt đang chạy (`OPERATOR_LOST`). Khi HOLD, vật lý không bước thêm và mọi chunk bị từ chối. Thoát bằng RESUME hoặc RESET.

**Chế độ thời gian** (`server.py --mode`):

- `lockstep` (mặc định): sim chỉ bước khi có điểm lệnh; lúc board suy luận, thời gian sim đứng yên. Kết quả không phụ
  thuộc model chạy nhanh hay chậm.
- `realtime`: sim chạy liên tục 20 Hz, giữ tư thế cuối trong lúc chờ chunk mới. Dùng để đo ảnh hưởng của độ trễ.

`/api/state` có: `status`, `end_reason`, `hold_latched`, `hold_reason`, `step`, `sim_time`, `max_steps`,
`accepted/started/completed_sequence`, `queue`, `pose` (gồm `eef_base_frame`), `task`, `base_pos`, `limits`,
`metrics` (số bước, chunk nhận/xong, số lần từ chối theo mã), `mcu_execution_verified`.

## 8. Đường lệnh qua STM32 (v1.1)

```
runner (IQ8) ─submit─► McuGateway ──BEGIN / PART×k / COMMIT──► STM32H5F5 (franka_mcu)
                           ▲                                     │ kiểm tra mục 6, hàng đợi 2 chunk,
                           └──────────── PULL mỗi ~5 ms ◄────────┘ tự phát điểm đến hạn mỗi 50 ms vào outbox
                           └──SETPOINT (từng điểm)──► server simulation trên laptop (qua USB-C)
```

**Vì sao MCU phát điểm vào "hộp thư" mà không đẩy thẳng ra:** RouterBridge cho phép cả hai chiều (MCU cũng có
`Bridge.call`/`Bridge.notify`), nhưng chính thư viện cảnh báo gọi Bridge từ trong callback RPC có thể gây deadlock
MCU–CPU. Prototype 05/11 cũng chỉ dùng chiều IQ8 gọi MCU. Vì vậy MCU giữ lịch 20 Hz bằng đồng hồ của chính nó và đặt
từng điểm đến hạn vào outbox (tối đa 6 điểm = 0,3 s). MCU không tự gọi lên IQ8. Gateway kéo outbox ra liên tục. Nếu IQ8 treo hoặc kéo không kịp, outbox đầy và **MCU tự HOLD**: không
bao giờ phát dồn một loạt lệnh trễ.

### 8.1 RPC `franka_mcu_v1` (IQ8 → STM32)

Tham số và kết quả đều là mảng int32. Mọi request bắt đầu bằng `[1, op, epoch, …]`, trong đó `epoch` là số ngẫu nhiên do
gateway chọn khi OPEN.

Đơn vị trên dây: vị trí **µm**, góc **µrad**, gripper **phần nghìn** (-1000..1000). Sai số lượng tử hoá ≤ 0,5 µm.

| op | Request | Ý nghĩa |
|---|---|---|
| 0 PROBE | `[1,0,0]` | đọc trạng thái; trả thêm firmware, uptime_ms, số điểm đã phát, số lần từ chối |
| 1 OPEN | `[1,1,epoch, base(3), pose(6)]` | phiên mới: gốc robot + tư thế đo → READY; cấm dùng lại epoch cũ |
| 2 HEARTBEAT | `[1,2,epoch]` | gia hạn watchdog; **không** bỏ HOLD |
| 3 BEGIN | `[1,3,epoch, seq, obs_id, n_points, crc32]` | bắt đầu nhận chunk |
| 4 PART | `[1,4,epoch, seq, offset, count, count×7 số]` | tối đa **4 điểm** mỗi gói (≤ 34 số), phải đúng thứ tự offset |
| 5 COMMIT | `[1,5,epoch, seq]` | đủ gói + CRC đúng + mục 6 đạt → xếp hàng; sai một điểm là bỏ cả chunk |
| 6 PULL | `[1,6,epoch]` | lấy 1 điểm từ outbox: trả `has, seq, index, last, mcu_ms, 7 số` |
| 7 FEEDBACK | `[1,7,epoch, pose(6)]` | tư thế đo từ simulation (dùng cho kiểm tra điểm đầu khi hàng đợi trống) |
| 8 ABORT | `[1,8,epoch]` | HOLD ngay, xoá hàng đợi và outbox |
| 9 RESUME | `[1,9,epoch]` | HOLD → READY (hàng đợi rỗng) |

Response luôn có header 9 số: `[1, code, state, epoch, hold_reason, accepted_seq, completed_seq, pending_chunks, outbox]`.
`state`: 0 HOLD, 1 READY, 2 EXECUTING. `hold_reason`: 0 không, 1 BOOT, 2 ABORT, 3 HEARTBEAT_TIMEOUT, 4 OUTBOX_OVERFLOW.
`code` dùng **cùng số** với bảng mục 6, thêm `CHUNK_INCOMPLETE` (19) và `CRC_MISMATCH` (20).
CRC là CRC-32 IEEE (giống `zlib.crc32`) trên các số int32 little-endian của toàn bộ điểm.

Một chunk 30 điểm = 1 BEGIN + 8 PART + 1 COMMIT = **10 lần gọi RPC**. Gói lớn nhất (PART 4 điểm) là 34 số int32:
khoảng 170 byte số liệu + ~25 byte vỏ RPC (tên method, msgid) ≈ 195 byte, dưới bộ đệm request **256 byte** của RPClite
(`DECODER_BUFFER_SIZE 1024 / 4`, đọc từ mã nguồn thư viện 25/11). **Cần đo lại trên board thật**:
`board_bench/board_bench.py` (xem `docs/BOARD_BENCH_VI.md`).

Watchdog của MCU: quá **2 s** không nhận request hợp lệ nào (PULL cũng tính) → HOLD. Boot ở HOLD; chỉ OPEN hoặc RESUME
mới đưa về READY.

### 8.2 `SETPOINT` (gateway → server, TCP)

Phiên phải mở bằng `HELLO {"path": "mcu", "mcu": "emulated"|"stm32"}`. Trên phiên này `ACTION_CHUNK` bị từ chối
`WRONG_PATH` (21), và ngược lại.

```json
{"type": "SETPOINT", "contract": "franka_ee_v1", "run_id": "…", "session_id": "…",
 "sequence_id": 3, "index": 0, "last": false, "obs_id": 412, "mcu_ms": 18250,
 "point": [-0.1479, -0.0041, 0.2415, -2.1869, -2.2022, 0.0623, -1.0]}
```

- Thứ tự: cùng `sequence_id` thì `index` tăng đúng 1; `sequence_id` mới phải bắt đầu từ `index` 0. Sai → `STALE_SEQUENCE`.
- `obs_id` bắt buộc ở `index` 0 (kiểm tra observation cũ như mục 6).
- Server kiểm tra lại từng điểm: vùng làm việc; điểm `index` 0 so với điểm trước bằng giới hạn `first`; các điểm sau
  bằng giới hạn `step`.
- Hàng chờ phía server tối đa **10 điểm** (0,5 s) → `QUEUE_FULL`. Chạy xong điểm có `last: true` thì
  `completed_sequence` tăng.

### 8.3 Xử lý sự cố trên đường MCU

| Sự cố | Ai phát hiện | Kết quả |
|---|---|---|
| Chunk sai (nhảy, ngoài vùng, CRC, thiếu gói) | STM32 khi COMMIT | từ chối cả chunk, **không điểm nào tới sim** |
| STM32 treo / không trả lời RPC | gateway (timeout 1 s) | gateway gửi ABORT cho sim → HOLD `ABORT`, lượt `ABORTED` |
| IQ8 ngừng kéo outbox | STM32 | outbox đầy → HOLD `OUTBOX_OVERFLOW` sau ≤ 0,3 s |
| IQ8 im lặng hoàn toàn | STM32 + server | STM32 HOLD sau 2 s; server HOLD `HEARTBEAT_TIMEOUT` / `CONNECTION_LOST` |
| Sim từ chối một điểm | gateway | gateway ABORT STM32 rồi dừng |
| Task SUCCESS giữa chunk | sim trả `EPISODE_ENDED` | gateway ABORT STM32 (không phải lỗi) |

## 9. Kết quả kiểm chứng ngày 23/11/2026 (laptop, RTX 4060 8 GB, WSL2)

| Lần chạy | Kết quả |
|---|---|
| 26 test tự động (`bash run_wsl.sh test`) | 26/26 OK: contract, lõi sim, server qua socket thật, rút cáp, mất heartbeat, token sai, phiên thứ hai |
| Runner `wiggle`, LIBERO thật | 4 chunk × 30 điểm, mỗi chunk chạy 1,45–1,49 s (đúng 20 Hz) |
| Runner `xvla` (GPU laptop đứng thay board) qua server | libero_object:0 SUCCESS ở bước 141 · libero_spatial:0 SUCCESS bước 75 · libero_goal:1 SUCCESS bước 88 · libero_10:0 SUCCESS bước 257. Không chunk nào bị từ chối |
| Thời gian X-VLA FP32 trên GPU laptop | lần đầu 1,4 s, sau đó ~0,44 s/chunk (30 điểm) |
| Tắt runner giữa chunk (LIBERO thật) | HOLD `CONNECTION_LOST`, lượt `ABORTED` ở bước 3 của chunk, sim đứng yên |

Lỗi tìm ra và đã sửa trong lúc kiểm chứng: renderer EGL của LIBERO gắn với luồng đã tạo scene. Khi RESET chạy ở luồng
TCP còn step ở luồng điều khiển, trạng thái robot vẫn đúng nhưng ảnh sai (lệch trung bình 32/255), nên X-VLA ra lệnh
nhảy 0,3 m và bị chặn bởi `FIRST_JUMP_TOO_LARGE`. Giờ mọi lệnh gọi LIBERO chạy trên một luồng riêng
(`ThreadBoundBackend`); có test hồi quy.

### 9.1 Đường MCU (v1.1), ngày 25/11/2026 — MCU giả = lõi firmware C++ thật biên dịch cho laptop

| Lần chạy | Kết quả |
|---|---|
| Test C++ lõi firmware (`bash fw/host/build.sh`) | 54/54 kiểm tra: phát đúng 20 Hz (khoảng cách điểm đúng 50 ms), bộ đệm đôi nối liền, all-or-nothing, CRC khớp zlib, gói lệch thứ tự, watchdog, outbox đầy → HOLD, ABORT/RESUME, uptime quay vòng |
| Test Python (`bash run_wsl.sh test`) | 43/43 OK, chạy 3 lần liên tiếp ổn định; gồm 11 test đường MCU qua socket thật (hằng số/giới hạn/mã lỗi firmware khớp `contract.py`, MCU treo, IQ8 ngừng kéo, sim từ chối, chunk sai bị chặn ở MCU) |
| X-VLA → gateway → firmware (MCU giả) → LIBERO | libero_object:0 SUCCESS bước 140 · libero_spatial:0 SUCCESS bước 75 · libero_goal:1 SUCCESS bước 88 · libero_10:0 SUCCESS bước 250. Không chunk nào bị từ chối |
| Nhịp phát của firmware | chunk 30 điểm chạy 1,48–1,65 s (lý thuyết 1,5 s) |
| Gửi một chunk vào MCU | 10 lần gọi RPC; trên laptop < 1,5 ms. **Không đại diện cho Bridge thật**; phải đo trên board |

### 9.2 Đo trên VENTUNO Q thật, ngày 26/11/2026

Evidence: `docs/evidence/board-bench-20261126-023543/` (`SUMMARY.md`, `bridge.json`, `usb.json`, `inventory.txt`).
Sketch đo (`board_bench/bench_app`) được App Lab biên dịch và nạp lên STM32, chứa **chính lõi `franka_mcu.cpp`**.

| Hạng mục | Số đo | Kết luận |
|---|---|---|
| Gói Bridge lớn nhất | **41 số int32** OK; 48 số bị từ chối (`RpcError: message size exceeds the limit`) | khớp bộ đệm 256 byte. Giữ **4 điểm/PART** (34 số, còn dư 7); 5 điểm (41 số) là sát giới hạn, không dùng |
| Độ trễ một lần gọi RPC | 3 số: median **3,7 ms**, p95 5,3 ms · 34 số: median 9,3 ms, p95 10,8 ms | dư nhiều so với nhịp 50 ms |
| Số lần gọi mỗi giây | **230** | gấp ~5 lần mức cần (≥ 40) |
| Gửi một chunk 30 điểm vào MCU | **72 ms** (10 lần gọi) | nhỏ so với 1,5 s chạy chunk |
| Firmware: OPEN / chặn chunk nhảy 30 cm | OPEN code 0 · chunk sai → **13 `STEP_TOO_LARGE`** | đúng như test trên laptop |
| Firmware: phát điểm | **30/30 điểm đúng thứ tự**, lịch trong firmware cách 50 ms | `mcu_ms` là giờ hẹn phát nên luôn cách 50 ms theo thiết kế, không phải số đo nhịp; nhịp đo được ở dòng dưới |
| Gateway nhận điểm | khoảng cách median 50,3 ms (45,0–53,3) · trễ sau hạn median **6,4 ms**, max 8,9 ms | outbox 6 điểm (300 ms) dư rất nhiều |
| IQ8 ngừng kéo 0,8 s | MCU **HOLD, `OUTBOX_OVERFLOW`** | watchdog phía MCU hoạt động trên phần cứng |
| USB-C (adb reverse) | RTT median 6,4 ms · 250 KB trong **16 ms** (~120 Mbit/s) · 500 KB trong 27 ms | giữ ảnh PNG, không cần JPEG |
| Lệch đồng hồ laptop − board | **−670 ms** (±1,5 ms) | phải trừ khi so thời gian hai máy |
| Môi trường | host Ubuntu 24.04, 8 nhân, 14 GB RAM · container App Lab Python 3.13.18 · venv `onnx-qnn-experiment`: onnxruntime 1.23.0 + QNN | |

**Model trên board (nhóm AI, 19/11):** X-VLA LIBERO W8A16 chạy **hoàn toàn trên NPU Hexagon**: vision 2 view
~91 ms + BART ~7 ms + lõi denoise 10 bước ~234 ms ≈ **360–396 ms/chunk 30 điểm**, không rơi về CPU, sai lệch so với
FP32 ~0,3 mm / 0,2°. Model ở `~/onnx-qnn-experiment/xvla-libero-w8a16/` (có `DEPLOY_INSTRUCTIONS.md`) và app
`~/ArduinoApps/xvla-libero-npu`.

### 9.3 Chuỗi hoàn chỉnh trên board: NPU → STM32 → LIBERO, ngày 26/11/2026

Runner IQ8 (`board_runner/`, app App Lab `libero-runner`) dùng engine NPU của nhóm AI + `BoardLink` + `McuGateway` với
`Bridge.call("franka_mcu_v1")` thật. Chi tiết từng lượt: `docs/evidence/BOARD_RUNNER_RUNS_2026-11-26.md`.

| Lượt | Kết quả | Số đo |
|---|---|---|
| spatial 0, qua STM32 | **SUCCESS bước 75** | NPU 332–508 ms/chunk · gửi chunk vào STM32 98–113 ms · kéo điểm → sim ACK median 7,1 ms |
| object 0, qua STM32 | **SUCCESS bước 140** | NPU 345–505 ms · gửi chunk 109–118 ms · median 7,9 ms, max 25 ms |
| spatial 0, gửi thẳng | **SUCCESS bước 75** | trùng kết quả đi qua STM32 |

Hai lỗi tìm ra trên board và đã sửa (có test hồi quy):
1. Server giữ khoá trong lúc LIBERO bước → SETPOINT chỉ ~11 điểm/s → STM32 HOLD `OUTBOX_OVERFLOW`. Sửa: không giữ khoá
   khi bước; gateway tách luồng kéo điểm (MCU) và luồng chuyển điểm (sim), hàng chờ gateway giới hạn 20 điểm.
2. LIBERO chậm hơn thời gian thực (spatial ~63 ms/bước) → hàng chờ SETPOINT 10 điểm đầy. Sửa: `STREAM_CAPACITY` =
   2 chunk (128 điểm). Ở lockstep, sim chạy theo nhịp của nó; STM32 vẫn phát đúng 20 Hz.

### 9.4 Test lỗi trên board, đường qua STM32 (26/11/2026)

`docs/evidence/fault-tests-20261126-034112/RESULTS.md` — 6/6 PASS, khớp bảng 8.3: chunk sai (nhảy, CRC) bị STM32 chặn
và không điểm nào tới sim; IQ8 treo → STM32 tự HOLD `OUTBOX_OVERFLOW`; mất app / relay / sim → phía còn lại HOLD, tay
đứng yên (tối đa 1 bước đang chạy dở hoàn tất). Hệ thống khôi phục: X-VLA spatial 0 SUCCESS bước 75 ngay sau đó.
Ghi nhận: App Lab reset STM32 mỗi lần `app start` (PROBE luôn thấy `BOOT`).
Rút cáp USB-C bằng tay giữa chunk (`docs/evidence/unplug-test-20261126-041549/`): **PASS** — sim HOLD `CONNECTION_LOST`
ở bước 533, 0 bước thêm, không tự chạy lại khi cắm cáp; gateway trên board ABORT STM32.

## 10. Còn mở

1. ~~Model trên board~~ → **đã rõ 26/11** (mục 9.2): X-VLA W8A16 trên NPU, ~360–396 ms/chunk.
2. ~~Runner trên IQ8~~ → **xong 26/11** (mục 9.3): app App Lab `libero-runner` + relay Unix socket trên host.
3. ~~Đo Bridge trên board~~ → **đã đo 26/11**: giữ 4 điểm/PART.
4. ~~Biên dịch sketch~~ → **App Lab đã biên dịch và chạy lõi `franka_mcu` trên STM32 ngày 26/11** (trong sketch đo).
   Sketch chính `fw/sketch` dùng đúng lõi đó; trên laptop vẫn không biên dịch được vì Windows Application Control.
5. Giới hạn vùng làm việc: siết lại theo log thực tế khi có thêm lượt chạy.
6. Đo `/api/observation` thật qua USB-C khi server simulation đang chạy (lần đo 26/11 server chưa bật).
