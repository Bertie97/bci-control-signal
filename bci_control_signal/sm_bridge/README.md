# EMG to flight-control bridge

The GUI connects configurable `BCIClassificationResult` LSL or keyboard inputs to
the standard `BCIControlSignal` output protocol. The default inputs are `idle`,
`forward`, `yaw_left`, and `yaw_right`; the default enabled outputs are `forward`,
`yaw_left`, and `yaw_right`. Output signal names are selected from the current input
signal list. Their protocol actions and default values come from the protocol JSON
selected at the top-right of the output panel.

Start in Chinese:

```bash
uv run sm-bridge --lang ch
```

Start in English:

```bash
uv run sm-bridge --lang en
```

The GUI is enabled by default. Use `--no-gui` for the headless bridge and `--config`
to load a saved JSON configuration.

The input and output panels independently re-read LSL values and draw live curves.
The output plot therefore reflects samples received back from the
`BCIControlSignal` stream rather than internal bridge state. Each configured signal
has a selectable curve color. The central panel scrolls when the window is short,
while Start, Import config, Save config, and Close stay fixed at the bottom.

Configuration interactions:

- Double-click an input signal name to edit it inline. Double-click an output action name to select one of the current input signals. Adding either kind inserts a new row and immediately opens the matching editor.
- Click the colored solid/hollow status dot to enable or disable an item independently of its configuration.
- Input configuration has separate LSL and Keyboard tabs. LSL configuration lists currently visible outlets, supports resolving by `name`, `type`, or `source_id`, and stores a recognition field/value pair (the default field is `class`). Keyboard configuration captures the next key pressed in its key field.
- The default output protocol is the package resource `bci_control_signal/keyboard/tasks/quadrotor_hover.json`. A protocol file must contain non-empty `stream_name`, `stream_type`, and `mappings`; each mapping supplies a `signal`, `action`, and numeric `value`. Selecting another valid protocol changes the available protocol-action menu and refreshes defaults for matching output signals.
- Click anywhere in the Input panel to arm keyboard focus. Active configured keyboard commands share total probability `1.0` equally. Press and release use a configurable S-curve transition; during a transition, LSL probabilities are multiplied by the keyboard probability left over, so the combined probability is `keyboard + (1 - sum(keyboard)) * LSL`.
- Input and output frequencies are independently configurable in Hz inside their respective panels. Selecting a regular-rate LSL outlet initializes both frequencies from its advertised `nominal_srate`. While a keyboard key is held, the runtime log repeats the received keyboard signal at the configured input frequency and the bridge publishes at the configured output frequency. The input plot shows the bridge's final combined LSL/keyboard probabilities.
- The runtime log has its own scrollbar. New lines follow automatically only while the view is already at the bottom, so scrolling upward keeps the inspected history in place.
