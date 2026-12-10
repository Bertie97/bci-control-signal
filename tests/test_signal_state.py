from bci_control_signal.keyboard.state import SignalState


def mapping():
    return {
        "q": {
            "signal": "takeoff",
            "action": "flight_takeoff",
            "continuous": False,
        },
        "Up": {"signal": "ascend", "action": "vertical_velocity", "value": 0.4},
        "w": {"signal": "forward", "action": "body_velocity_x", "value": 0.5},
    }


def test_start_update_stop_and_deduplicated_key_repeat():
    state = SignalState(mapping(), clock=lambda: 1.0)
    assert state.key_down("Up", 2.0).phase == "start"
    assert state.key_down("Up", 2.1) is None
    assert state.updates(2.2)[0].phase == "update"
    assert state.key_up("Up", 2.3).phase == "stop"
    assert state.key_up("Up", 2.4) is None


def test_multiple_signals_are_active_at_once():
    state = SignalState(mapping())
    state.key_down("Up", 0.0)
    state.key_down("w", 0.0)
    assert set(state.active) == {"ascend", "forward"}
    assert {event.signal for event in state.updates(0.1)} == {"ascend", "forward"}


def test_unknown_keys_are_ignored_and_release_all_stops_everything():
    state = SignalState(mapping())
    assert state.key_down("x", 0.0) is None
    state.key_down("Up", 0.0)
    state.key_down("w", 0.0)
    assert {event.phase for event in state.release_all(1.0)} == {"stop"}
    assert state.active == ()


def test_instant_command_is_published_once_and_never_held():
    state = SignalState(mapping())

    event = state.key_down("q", 0.0)

    assert event is not None
    assert (event.signal, event.phase) == ("takeoff", "start")
    assert state.active == ()
    assert state.updates(0.1) == ()
    assert state.key_up("q", 0.2) is None
