# bci-control-signal

Reusable BCI control-signal sources and bridges extracted from `bci-control-sim`.

The package provides keyboard-to-LSL control, telemetry and safety protocol helpers,
and the `sm-bridge` state-machine bridge used by the Bertie control projects.

## Development

```bash
uv sync --extra dev
uv run pytest
```
