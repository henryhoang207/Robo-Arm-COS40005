# STM32 firmware in the VLA NPU app

IoT part of Project A. Every 30-point chunk that X-VLA (Franka) computes on the NPU is sent to the **STM32H5F5** for a
check before it goes back to the laptop.

| File | Purpose |
|---|---|
| `../../sketch/` | `franka_mcu` firmware: chunk check, queue, 20 Hz pace, HOLD. App Lab compiles and flashes it when the app starts |
| `gate.py` | connects X-VLA to the STM32 (attached from `../main.py`, function `_attach_stm32`) |
| `mcu_link.py`, `contract.py` | the `franka_mcu_v1` Bridge/RPC protocol and the safety limits |
| `config.json` | settings |

`config.json`:
- `enabled`: `false` turns this part off; the app runs as before.
- `if_rejected`: `block` = if the STM32 rejects a chunk, return an error and keep it from the simulation; `warn` = only log it.
- `if_unavailable`: `pass` = X-VLA keeps running if the STM32 cannot be reached (logged); `block` = block the chunk.
- `base_pos_m`: robot base position. `[-0.66, 0, 0.912]` for the table scenes (libero_goal, libero_spatial);
  libero_object uses `[-0.6, 0, 0]`.

Where to see it: App Lab log lines that start with `[stm32]`, and the `"stm32"` section of `http://<board>:8080/api/status`.

Current limits:
- The STM32 **checks** each chunk, then replays it at 20 Hz for comparison. The laptop simulation keeps its own pace and uses
  the chunk from the NPU, not the points replayed by the STM32.
- Franka (X-VLA) only. SO-101 (SmolVLA) does not go through the STM32.
