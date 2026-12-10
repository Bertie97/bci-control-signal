import json
import time

import pytest

from bci_control_signal.keyboard.protobuf_transport import payload_to_message


@pytest.mark.parametrize(("signal", "branch", "fields"), [
    ("tool_forward", "motion", {"value": 1}),
    ("idle", "motion", {}),
    ("gripper_open", "gripper", {"value": 0}),
    ("control_session", "control_session", {"safe_gap": 0, "fence_scene": {"zones": []}}),
    ("joint_hidden_jog", "joint_hidden_jog", {"joint": "J7", "value": -1}),
    ("atomic", "atomic", {"request_id": "id", "protocol_version": 1, "command": "start",
                          "primitive": {"kind": "coordinated", "steps": [
                              {"kind": "pose", "pose_mm_deg": [0] * 6, "wrist_deg": 0}]}}),
    ("ik_recovery", "ik_recovery", {"command": "start", "stage": 1, "token": 0}),
    ("fence_return", "fence_return", {"command": "cancel", "stage": 1, "token": 0}),
])
def test_typed_publish(signal, branch, fields):
    message = payload_to_message(dict(task="arm_reach", source_id="kbd", sequence=0, phase="update",
                                      active=[], signal=signal, timestamp=10.125, **fields))
    assert message.IsInitialized()
    assert message.timestamp == 10125
    assert message.send_to == "NODE_ROBOT_ARM" and message.type == "decoder"
    assert message.decoder.type == message.decoder.WhichOneof("payload") == branch
    if branch == "atomic":
        assert message.decoder.atomic.primitive.steps[0].HasField("wrist_deg")
    if branch == "control_session":
        assert json.loads(message.decoder.control_session.fence_scene_json) == fields["fence_scene"]


def test_omitted_timestamp_uses_epoch_milliseconds():
    start = time.time_ns() // 1_000_000
    message = payload_to_message(dict(task="arm_reach", source_id="kbd", sequence=0, phase="stop",
                                      signal="idle", active=[]))
    assert start <= message.timestamp <= time.time_ns() // 1_000_000


def test_drone_authorization_round_trip_preserves_signed_numbers():
    signed = {"issued_at": 1.0, "sequence": 17, "signature": "test"}
    message = payload_to_message(dict(task="quadrotor_uwb", signal="takeoff", phase="start",
                                      sequence=18, source_id="kbd", authorization=signed))
    assert message.IsInitialized() and message.send_to == "NODE_DRONE"
    assert message.decoder.WhichOneof("payload") == "drone_command"
    assert json.dumps(json.loads(message.decoder.drone_command.authorization_json)) == json.dumps(signed)
