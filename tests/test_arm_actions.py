import copy
import math

import pytest

from bci_control_signal.actions.catalog import load, save, validate_catalog, validate_step
from bci_control_signal.actions.editor import current_values
from bci_control_signal.actions.runner import ActionRunner

STEP = {"kind": "joint_angle", "target": "J2", "mode": "increase", "value_deg": 5}
ACTION = {"id": "test", "name": "抬升", "key": "1", "steps": [STEP, STEP]}


def test_catalog_roundtrip_and_bad_save_preserves_previous(tmp_path):
    path = tmp_path / "actions.json"
    data = {"schema_version": 1, "actions": [ACTION]}
    save(data, path)
    assert load(path) == data
    invalid = copy.deepcopy(data)
    invalid["actions"][0]["steps"][0]["value_deg"] = float("nan")
    with pytest.raises(ValueError):
        save(invalid, path)
    assert load(path) == data
    with pytest.raises(ValueError, match="重复"):
        validate_catalog({"schema_version": 1, "actions": [ACTION, ACTION]})


@pytest.mark.parametrize(
    "step",
    [
        STEP | {"value_deg": float("inf")},
        STEP | {"target": "end"},
        STEP | {"value_deg": -5},
        {"kind": "pose", "target": "end", "mode": "absolute", "pose_mm_deg": [1, 2]},
    ],
)
def test_invalid_steps(step):
    with pytest.raises(ValueError):
        validate_step(step)


def test_current_capture_converts_units_and_uses_selected_frame():
    sample = {
        "joint_deg": [1, 2, 3, 4, 5, 6, 7],
        "pose": [0.3, 0.2, 0.1, 0, 0, math.pi],
        "joint_poses": [[0.01, 0.02, 0.03, 0, math.pi / 2, 0]] * 7,
    }
    assert current_values(sample, "joint_angle", "J2") == [2]
    assert current_values(sample, "pose", "end") == pytest.approx([300, 200, 100, 0, 0, 180, 7])
    assert current_values(sample, "pose", "J3") == pytest.approx([10, 20, 30, 0, 90, 0])


class Telemetry:
    def __init__(self):
        self.results, self.stale = {}, False

    def current_state(self):
        if self.stale:
            raise ValueError("stale")
        return {"pose": [0] * 6, "joint_poses": [[0] * 6] * 7}

    def atomic_snapshot(self, rid):
        return self.results.get(rid)


def test_runner_serializes_and_never_replays_after_cancel():
    telemetry, packets, clock = Telemetry(), [], [0]
    runner = ActionRunner(packets.append, telemetry, lambda: clock[0])
    runner.start(ACTION)
    rid = runner.request_id
    assert packets[-1]["command"] == "start"
    telemetry.results[rid] = {"status": "running"}
    clock[0] += 0.1
    runner.tick()
    assert packets[-1]["command"] == "keepalive" and runner.index == 0
    telemetry.results[rid] = {"status": "succeeded"}
    runner.tick()
    assert runner.index == 1 and runner.request_id != rid
    assert packets[-1]["primitive"] == STEP
    runner.cancel()
    count = len(packets)
    telemetry.results[packets[-1]["request_id"]] = {"status": "succeeded"}
    runner.tick()
    assert not runner.active and len(packets) == count


def test_stale_state_cancels_and_cannot_start():
    telemetry, packets = Telemetry(), []
    runner = ActionRunner(packets.append, telemetry)
    runner.start(ACTION)
    telemetry.stale = True
    runner.tick()
    assert packets[-1]["command"] == "cancel" and not runner.active
    with pytest.raises(ValueError):
        runner.start(ACTION)


def test_step_failure_does_not_start_next_step():
    telemetry, packets = Telemetry(), []
    runner = ActionRunner(packets.append, telemetry)
    runner.start(ACTION)
    telemetry.results[runner.request_id] = {"status": "failed", "message": "unreachable"}
    runner.tick()
    assert not runner.active and runner.index == 0
    assert len([p for p in packets if p["command"] == "start"]) == 1


def test_oscillation_keeps_one_request_until_cancel_or_lost_state():
    telemetry, packets, clock = Telemetry(), [], [0]
    runner = ActionRunner(packets.append, telemetry, lambda: clock[0])
    runner.start_oscillation()
    rid = runner.request_id
    assert runner.oscillating
    assert packets[-1]["primitive"]["kind"] == "joint_oscillation"
    telemetry.results[rid] = {"status": "running"}
    clock[0] = 1000
    runner.tick()
    assert runner.request_id == rid and packets[-1]["command"] == "keepalive"
    telemetry.stale = True
    runner.tick()
    assert not runner.oscillating and packets[-1]["command"] == "cancel"
    count = len(packets)
    runner.tick()
    assert len(packets) == count


def test_oscillation_rejection_and_no_ack_turn_off():
    telemetry, packets, clock = Telemetry(), [], [0]
    runner = ActionRunner(packets.append, telemetry, lambda: clock[0])
    runner.start_oscillation()
    telemetry.results[runner.request_id] = {"status": "rejected", "message": "singularity"}
    runner.tick()
    assert not runner.oscillating and runner.status == "singularity"
    runner.start_oscillation()
    clock[0] = 3
    runner.tick()
    assert not runner.oscillating


def test_consecutive_together_groups_and_timeout_progression():
    telemetry, packets, clock = Telemetry(), [], [0]
    runner = ActionRunner(packets.append, telemetry, lambda: clock[0])
    together = STEP | {"execution": "with_previous"}
    runner.start(ACTION | {"steps": [STEP, together | {"target": "J3"},
                                     together | {"target": "J7"}, STEP]})
    primitive = packets[-1]["primitive"]
    assert primitive["kind"] == "coordinated"
    assert len(primitive["steps"]) == 3
    rid = runner.request_id
    telemetry.results[rid] = {"status": "timeout_stopping"}
    runner.tick()
    assert runner.request_id == rid and runner.index == 0
    telemetry.results[rid] = {"status": "timed_out"}
    runner.tick()
    assert runner.index == 1 and runner.request_id != rid
    assert packets[-1]["primitive"] == STEP


def test_conflicting_group_rejected_before_publishing():
    telemetry, packets = Telemetry(), []
    runner = ActionRunner(packets.append, telemetry)
    with pytest.raises(ValueError, match="矛盾"):
        runner.start(ACTION | {"steps": [STEP, STEP | {"execution": "with_previous",
                                                       "mode": "decrease"}]})
    assert not packets


def test_legacy_missing_fields_and_first_together():
    from bci_control_signal.actions.catalog import execution_groups
    assert execution_groups([STEP, STEP]) == [[STEP], [STEP]]
    with pytest.raises(ValueError, match="第一条"):
        execution_groups([STEP | {"execution": "with_previous"}])


def test_wrist_is_wrapped_for_old_receiver_rejection():
    packets = []
    runner = ActionRunner(packets.append, Telemetry())
    wrist = {"kind": "pose", "mode": "relative", "target": "end",
             "pose_mm_deg": [0] * 6, "wrist_deg": 5}
    runner.start(ACTION | {"steps": [wrist]})
    assert packets[-1]["primitive"] == {"kind": "coordinated", "steps": [wrist], "timeout_s": 60}
    for value in (float("nan"), True, 721):
        with pytest.raises(ValueError):
            validate_step(wrist | {"wrist_deg": value})
