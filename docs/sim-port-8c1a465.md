# Split integration through 8c1a465

| Upstream sim commit (topological order) | Destination and disposition |
| --- | --- |
| `9b2349b` | sim: task input contract. signal: arm controls, coordinated actions, fence models, draft/sketch editing, recovery requests and telemetry; the UI uses Qt, not the upstream Tk windows. |
| `b0816b7` | signal: EMG probability bridge and mixed telemetry display. Hardware has priority for control; a lone simulator can supply its own state. |
| `3a450b4` | Merge of the already-shared `a77a7a2` branch; no independent conflict resolution to replay. |
| `265db63` | signal: full, reduced and dual-mode controls, including the short-R position/orientation switch. |
| `8c1a465` | signal: framed Protobuf TCP/TLS publisher, schema and CLI. LSL remains the default. This upstream commit does not add a socket listener to sim. |

Run `ctrlsignal-keyboard --task arm_reach --communication tcp --protocol-host 127.0.0.1 --protocol-port 18765` against a compatible receiver. SDK/RS485 is a separate receiver setting.

In SM Bridge, open **TLS certificates** to generate an encrypted `terminal.key` and `terminal.csr` in a new device folder. Send only the CSR to the issuer, then place the issued `terminal.crt` and trusted `rootCA.crt` beside the key. Example: `ctrlsignal-keyboard --task arm_reach --communication tls --protocol-host 192.0.2.10 --protocol-server-name hub.example --protocol-certs PATH_TO_DEVICE_FOLDER --protocol-device-name arm-01`. This opens the DataHub robot-arm observer (port 15215); it prompts for the key password. The supplied protocol defines no joint actuation command. Use LSL or legacy TCP for keyboard jogs.

Only offline tests were run. Recovery authorization, real hardware and Linux keyboard handling require deployment acceptance. Never treat a rendered scene as evidence that the executor has accepted it.

## Split decisions (2026-12-10)

The DataHub mTLS robot-arm observer intentionally replaces the old keyboard TLS
publisher. It is not an actuator and must not fall back to plain TCP on errors.
The legacy framed TCP publisher and the default LSL route remain separate.

The upstream [arm feature inventory](upstream-8c1a465/IMPLEMENTED_FEATURES.md)
and [fence guide](upstream-8c1a465/FENCE.md) are historical references, not
acceptance claims for the Qt build. The executor lives in `bci-control-arm`.
Qt permits concurrent arm and gripper commands. Hidden jogs remain locked
when a fence zone is enabled. The persisted fence path is
unchanged so existing scenes remain readable after the package split.

### Coverage and remaining decisions

Compared both parents of the two merges, and the 47 net paths between
`a77a7a23` and `8c1a465d` against `sim@e1ded125` and `signal@f8fefd9` plus
this worktree. `3a450b47` has no remerge diff. This is a behavioral port, not
a claim of identical trees, backends or hardware acceptance.

| Upstream area | Current location and verification |
| --- | --- |
| Simulator inputs and merged arm models | `sim/src/bci_control_sim/tasks/arm_reach`; final signal map matches upstream; simulator tests run independently. |
| EMG probability bridge, action catalog/runner | `bci_control_signal/{bci_bridge,actions}`; Qt displays synchronized timing and optional wrist constraint. The runner adds source-change cancellation to the upstream behavior. |
| Task maps, modes, physical key guard | `keyboard/{arm_modes,physical_keys,tasks}`; offline tests cover J7 releases, mode handoff, hidden gripper and direction exclusion. Linux key delivery is not hardware-tested. |
| Telemetry, keyboard traces | `keyboard/{arm_telemetry,key_trace,qt_traces}`; display retains streams by UID. Control chooses the single hardware stream at discovery, even before a valid pose; multiple hardware streams block control. Only a lone simulator is eligible otherwise. Selected-stream status and pose never fall back on rejection or expiry. Running actions cancel when the selected stream changes. |
| Fence geometry, interaction, resources and storage | `fence/`; redraw classifies draft zones using the last enclosure from the selected source: enclosed is green, disjoint is red, partial retains its role. Only Save & apply publishes. Cached geometry is discarded on source change. |
| Return authorization and sketch UI | `tests/test_split_qt_contracts.py` drives the Qt confirmation path; reject/expiry do not start recovery. Switching zones preserves a pending sketch; invalid contours do not overwrite the last confirmed one. |
| Protobuf, bridges and entry points | `keyboard/proto/data_message.proto`, generated bindings, `keyboard/protobuf_transport.py`, package CLI and dependency lock. LSL is default, TCP uses the upstream frame, TLS dispatch is the accepted DataHub replacement. |
| Manuals and regression suites | Upstream manuals are archived above. Current Qt tests replace old Tk widget assertions. Do not treat the historical manuals as current safety certification. |

Manual and trajectory publications permit independent gripper updates. Install
the updated arm receiver before the signal publisher: LSL JSON and legacy TCP
both use the existing repeated `active` field (not `actions`) as the held-signal
snapshot. Releasing one key leaves the other in the list. `atomic` marks a
live trajectory request; only its request envelope can start or renew it.
Each channel renews only its own watchdog. The arm receiver accepts combined
frames offline; physical simultaneous motion still needs deployment acceptance.
Simulation-only commands use the dedicated `BCIArmSimulationControl` LSL type
and endpoint ID, never the hardware outlet. Both updated packages are required.
Legacy TCP is hardware-only; simulation poses do not provide atomic execution ACKs.
An enabled zone continues to block uncertified hidden jogs.
