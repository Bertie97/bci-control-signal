# bci-control-signal

Reusable BCI control-signal sources and bridges extracted from `bci-control-sim`.

The package provides keyboard-to-LSL control, telemetry and safety protocol helpers,
and the `sm-bridge` state-machine bridge used by the Bertie control projects.

The controller edits fence bounds, publishes them as LSL session updates, and
displays feedback. It does not write the endpoint's configuration files or
shape command velocities at the fence. In direct LSL simulation, `bci-control-sim`
enforces the fence. When `bci-control-drone` drives a real or simulated SDK
endpoint, the drone bridge enforces its selected fence policy. For a physical
arm, `bci-control-arm` computes and enforces its own workspace and clearance.

See the [sim split and transport guide](docs/sim-port-8c1a465.md) for the
current TCP/LSL control routes and the DataHub mTLS observer boundary.

## Development

```bash
uv sync --extra dev
uv run pytest
```
