# Technical documentation

Keep working requirements, architecture, interface specifications and approach decisions here.

## Suggested records

- Requirements: ID, source, required/conditional status, owner, acceptance check and evidence.
- Architecture: components, responsibilities, input/output flow and deployment environment.
- Shared interface: formats, units/ranges, transport, status/errors, timing/timeouts, manual/AI priority, stop/reset and access rules.
- Approach decision: question, options, evidence, selected approach, tradeoff and remaining gap.

For model integration, document camera/state fields, preprocessing, action scaling and control mapping.

**[TBD TEAM shared interface and architecture]**

**[TBD TEAM required conditional and deferred features per semester]**

## Filed records

### Architecture, interfaces and benchmarks

- [SmolVLA Stage 1 Prefix on VENTUNO Q HTP v75 Report](benchmarks/SmolVLA_Prefix_VentunoQ_HTP_Report.md) — split SigLIP + 16-layer SmolLM W8A16 NPU compilation, FP16-safe RMSNorm fix, parity and latency benchmarks
- [X-VLA SO-101 Checkpoint & Export Bundle Guide](benchmarks/XVLA_VentunoQ_HTP_Benchmark_Report.md) — X-VLA denoising core export, host projector, and MuJoCo path
- [SO-101 Board Server, HTP Compiler & USB-C Tunnel](../../so101_board/README.md) — persistent `:8767` SmolVLA server and pure USB-C multi-port relay (`:8767`, `:8080`, `:8766`)
- [LIBERO Demo Bridge Integration Guide](../../demo_bridge/README.md) — `:8002` HTTP/WebSocket bridge, free-prompt goal parser, and X-VLA NPU client
- [Web Console Backend Spec (v2)](../../robo-arm-app-main/docs/backend-spec.md) and [Backend Implementation Guide](../../robo-arm-app-main/backend/README.md)

### Decisions, requirements and earlier records

- [0001 — Simulation benchmark and reference](decisions/0001-simulation-benchmark-and-reference.md)
- [0002 — Project A scope and model matrix](decisions/0002-project-a-scope-and-model-matrix.md)
- [0002 — Runtime, precision and resource-test decision](decisions/0002-ventuno-q-runtime-precision-and-test-plan.md)
- [0003 — Scope, acceptance and minimum-console decision](decisions/0003-scope-acceptance-and-minimum-console.md)
- [0003 — Sprint 1 baseline freeze and validation protocol](decisions/0003-sprint-1-baseline-freeze-and-validation-protocol.md)
- [0004 — Conversion and quantization matrix](decisions/0004-conversion-and-quantization-matrix.md)
- [0004 — Project A simulation/board scope and IoT ownership](decisions/0004-project-a-simulation-board-scope-and-iot-ownership.md)
- [0005 — Console bounded chat interface](decisions/0005-console-bounded-chat-interface.md)
- [0005 — VENTUNO Q deployment architecture](decisions/0005-ventuno-q-deployment-architecture.md)
- [0006 — Model roster baseline and profile allocation](decisions/0006-model-roster-baseline-and-profile-allocation.md)
- [0007 — Epic timeline and handoff refinement](decisions/0007-epic-timeline-and-handoff-refinement.md)
- [0008 — Final plan choices and report dates](decisions/0008-final-plan-choices-and-report-dates.md)
- [Assumption register](assumptions.md)
- [Initial simulator selection](initial-simulator-selection.md)
- [SoftDev acceptance criteria, scope and constraints](requirements/AC%2C%20Scope%2C%20Constraints%20-%20SoftDev.docx)
- [Condensed technical reports](reports/README.md)
- [Original team document archives](source-archives/README.md)
- [Supporting parameter calculation](../../research/methodology/calcs/so101-34_param_split.py)
