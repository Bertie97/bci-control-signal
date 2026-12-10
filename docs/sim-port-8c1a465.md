# Split integration through 8c1a465

| Upstream sim commit (topological order) | Destination and disposition |
| --- | --- |
| `9b2349b` | sim: task input contract. signal: arm controls, coordinated actions, fence models, draft/sketch editing, recovery requests and telemetry; the UI uses Qt, not the upstream Tk windows. |
| `b0816b7` | signal: EMG probability bridge and the merged telemetry behavior. Simulator telemetry is display data, not execution authority. |
| `3a450b4` | Merge of the already-shared `a77a7a2` branch; no independent conflict resolution to replay. |
| `265db63` | signal: full, reduced and dual-mode controls, including the short-R position/orientation switch. |
| `8c1a465` | signal: framed Protobuf TCP/TLS publisher, schema and CLI. LSL remains the default. This upstream commit does not add a socket listener to sim. |

Run `ctrlsignal-keyboard --task arm_reach --communication tcp --protocol-host 127.0.0.1 --protocol-port 18765` against a compatible receiver. SDK/RS485 is a separate receiver setting.

In SM Bridge, open **TLS certificates** to generate an encrypted `terminal.key` and `terminal.csr` in a new device folder. Send only the CSR to the issuer, then place the issued `terminal.crt` and trusted `rootCA.crt` beside the key. Example: `ctrlsignal-keyboard --task arm_reach --communication tls --protocol-host 192.0.2.10 --protocol-server-name hub.example --protocol-certs PATH_TO_DEVICE_FOLDER --protocol-device-name arm-01`. This opens the DataHub robot-arm observer (port 15215); it prompts for the key password. The supplied protocol defines no joint actuation command. Use LSL or legacy TCP for keyboard jogs.

Only offline tests were run. Recovery authorization, real hardware and Linux keyboard handling require deployment acceptance. Never treat a rendered scene as evidence that the executor has accepted it.
