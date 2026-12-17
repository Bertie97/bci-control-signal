"""Proto3 wire bindings matching ``peripheral_v1.proto``.

Built programmatically from ``FileDescriptorProto`` into a module-local
``DescriptorPool`` so wire serialization stays byte-compatible across protobuf
4/5/6/7 runtimes and never collides when sibling packages import their own copy
in the same process.
"""

from __future__ import annotations

from google.protobuf import descriptor_pb2 as _descriptor_pb2
from google.protobuf import descriptor_pool as _descriptor_pool
from google.protobuf import message_factory as _message_factory
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper

_FILE_NAME = "bci_control_signal/sm_bridge/peripheral_v1.proto"
_PACKAGE = "ait.peripheral.v1"
_FDP = _descriptor_pb2.FieldDescriptorProto


def _add_field(
    msg_proto: _descriptor_pb2.DescriptorProto,
    name: str,
    number: int,
    field_type: int,
    *,
    repeated: bool = False,
    type_name: str | None = None,
) -> _descriptor_pb2.FieldDescriptorProto:
    field = msg_proto.field.add()
    field.name = name
    field.number = number
    field.label = _FDP.LABEL_REPEATED if repeated else _FDP.LABEL_OPTIONAL
    field.type = field_type
    if type_name is not None:
        field.type_name = type_name
    return field


def _add_enum(
    parent,
    name: str,
    values: list[tuple[str, int]],
) -> _descriptor_pb2.EnumDescriptorProto:
    enum_proto = parent.enum_type.add()
    enum_proto.name = name
    for value_name, value_number in values:
        value = enum_proto.value.add()
        value.name = value_name
        value.number = value_number
    return enum_proto


def _build_file_descriptor():
    pool = _descriptor_pool.DescriptorPool()

    fdp = _descriptor_pb2.FileDescriptorProto()
    fdp.name = _FILE_NAME
    fdp.package = _PACKAGE
    fdp.syntax = "proto3"

    # DecMsgType (extends Kit decoder.proto 0..7 with DEC_CONTROL_CLASSIFICATION = 8)
    _add_enum(
        fdp,
        "DecMsgType",
        [
            ("DEC_UNSET", 0),
            ("DEC_EFFECTOR_STATUS", 1),
            ("DEC_SCENE_SELECTION", 2),
            ("DEC_SCENE_SWITCH_FAIL", 3),
            ("DEC_LIVE_STATUS", 4),
            ("DEC_INPUT_LEASE", 5),
            ("DEC_INITIAL_TRAINING", 6),
            ("DEC_CONTROL_CONTEXT", 7),
            ("DEC_CONTROL_CLASSIFICATION", 8),
            ("DEC_CONTROL_REGRESSION", 9),
        ],
    )

    # Classification
    classification = fdp.message_type.add()
    classification.name = "Classification"
    _add_enum(classification, "Scale", [("PROBABILITY", 0), ("WEIGHT", 1)])

    score = classification.nested_type.add()
    score.name = "Score"
    _add_field(score, "label", 1, _FDP.TYPE_STRING)
    _add_field(score, "value", 2, _FDP.TYPE_DOUBLE)
    _add_field(classification, "continuous_values", 9, _FDP.TYPE_DOUBLE, repeated=True)

    stream_info = classification.nested_type.add()
    stream_info.name = "StreamInfo"
    extra_entry = stream_info.nested_type.add()
    extra_entry.name = "ExtraEntry"
    extra_entry.options.map_entry = True
    _add_field(extra_entry, "key", 1, _FDP.TYPE_STRING)
    _add_field(extra_entry, "value", 2, _FDP.TYPE_STRING)

    _add_field(stream_info, "name", 1, _FDP.TYPE_STRING)
    _add_field(stream_info, "type", 2, _FDP.TYPE_STRING)
    _add_field(stream_info, "source_id", 3, _FDP.TYPE_STRING)
    _add_field(stream_info, "classes", 4, _FDP.TYPE_STRING, repeated=True)
    _add_field(stream_info, "nominal_srate", 5, _FDP.TYPE_DOUBLE)
    _add_field(stream_info, "content_type", 6, _FDP.TYPE_STRING)
    _add_field(stream_info, "channel_format", 7, _FDP.TYPE_STRING)
    _add_field(stream_info, "window_ms", 8, _FDP.TYPE_DOUBLE)
    _add_field(stream_info, "window_hop_ms", 9, _FDP.TYPE_DOUBLE)
    _add_field(stream_info, "run_id", 10, _FDP.TYPE_STRING)
    _add_field(stream_info, "model_type", 11, _FDP.TYPE_STRING)
    _add_field(stream_info, "model_version", 12, _FDP.TYPE_STRING)
    _add_field(
        stream_info,
        "extra",
        13,
        _FDP.TYPE_MESSAGE,
        repeated=True,
        type_name=f".{_PACKAGE}.Classification.StreamInfo.ExtraEntry",
    )

    _add_field(classification, "stream_session", 1, _FDP.TYPE_BYTES)
    _add_field(classification, "sequence", 2, _FDP.TYPE_UINT64)
    _add_field(classification, "is_value", 10, _FDP.TYPE_BOOL, repeated=True)
    _add_field(
        classification,
        "scale",
        3,
        _FDP.TYPE_ENUM,
        type_name=f".{_PACKAGE}.Classification.Scale",
    )
    _add_field(
        classification,
        "scores",
        4,
        _FDP.TYPE_MESSAGE,
        repeated=True,
        type_name=f".{_PACKAGE}.Classification.Score",
    )
    _add_field(
        classification,
        "stream",
        5,
        _FDP.TYPE_MESSAGE,
        type_name=f".{_PACKAGE}.Classification.StreamInfo",
    )
    _add_field(classification, "action_names", 6, _FDP.TYPE_STRING, repeated=True)
    _add_field(classification, "manual_rates", 7, _FDP.TYPE_DOUBLE, repeated=True)
    _add_field(classification, "values", 8, _FDP.TYPE_FLOAT, repeated=True)

    # Decoder
    decoder = fdp.message_type.add()
    decoder.name = "Decoder"
    _add_field(decoder, "type", 1, _FDP.TYPE_ENUM, type_name=f".{_PACKAGE}.DecMsgType")
    _add_field(
        decoder,
        "classification",
        8,
        _FDP.TYPE_MESSAGE,
        type_name=f".{_PACKAGE}.Classification",
    )

    # Envelope
    envelope = fdp.message_type.add()
    envelope.name = "Envelope"
    _add_field(envelope, "timestamp", 1, _FDP.TYPE_INT64)
    _add_field(envelope, "send_from", 2, _FDP.TYPE_INT32)
    _add_field(envelope, "send_to", 3, _FDP.TYPE_INT32, repeated=True)
    _add_field(envelope, "type", 4, _FDP.TYPE_INT32)
    _add_field(envelope, "decoder", 12, _FDP.TYPE_MESSAGE, type_name=f".{_PACKAGE}.Decoder")
    _add_field(envelope, "source_clock_epoch", 18, _FDP.TYPE_BYTES)

    return pool.AddSerializedFile(fdp.SerializeToString())


DESCRIPTOR = _build_file_descriptor()

DecMsgType = _enum_type_wrapper.EnumTypeWrapper(DESCRIPTOR.enum_types_by_name["DecMsgType"])
DEC_UNSET = 0
DEC_EFFECTOR_STATUS = 1
DEC_SCENE_SELECTION = 2
DEC_SCENE_SWITCH_FAIL = 3
DEC_LIVE_STATUS = 4
DEC_INPUT_LEASE = 5
DEC_INITIAL_TRAINING = 6
DEC_CONTROL_CONTEXT = 7
DEC_CONTROL_CLASSIFICATION = 8
DEC_CONTROL_REGRESSION = 9

Envelope = _message_factory.GetMessageClass(DESCRIPTOR.message_types_by_name["Envelope"])
Decoder = _message_factory.GetMessageClass(DESCRIPTOR.message_types_by_name["Decoder"])
Classification = _message_factory.GetMessageClass(
    DESCRIPTOR.message_types_by_name["Classification"]
)

__all__ = [
    "Classification",
    "DEC_CONTROL_CLASSIFICATION",
    "DEC_CONTROL_REGRESSION",
    "DEC_CONTROL_CONTEXT",
    "DEC_EFFECTOR_STATUS",
    "DEC_INITIAL_TRAINING",
    "DEC_INPUT_LEASE",
    "DEC_LIVE_STATUS",
    "DEC_SCENE_SELECTION",
    "DEC_SCENE_SWITCH_FAIL",
    "DEC_UNSET",
    "DESCRIPTOR",
    "DecMsgType",
    "Decoder",
    "Envelope",
]
