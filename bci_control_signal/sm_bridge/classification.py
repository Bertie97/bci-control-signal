"""Validate an authenticated decoder frame before handing scores to the SM."""
import json
import math

from ..terminal_bindings import node_pb2 as node
from . import peripheral_v1_pb2 as wire


def decode_distribution(data, destination, *, allow_regression=False):
    msg = wire.Envelope.FromString(data)
    d = msg.decoder
    if (msg.type != 6 or msg.send_from != node.NODE_DECODER or destination not in msg.send_to
            or msg.timestamp <= 0 or not (d.type == wire.DEC_CONTROL_CLASSIFICATION or
                                          allow_regression and d.type == wire.DEC_CONTROL_REGRESSION)
            or not d.HasField('classification')):
        raise ValueError('not a classification frame for this endpoint')
    sample = d.classification
    if len(sample.stream_session) != 16 or not sample.sequence:
        raise ValueError('invalid session or sequence')
    action_names = tuple(sample.action_names)
    regression = d.type == wire.DEC_CONTROL_REGRESSION
    if (not (1 if regression else 2) <= len(action_names) <= 256 or len(set(action_names)) != len(action_names)
            or any(not name.strip() or len(name) > 128 for name in action_names)):
        raise ValueError('invalid or missing upstream action_names')
    if sample.continuous_values and (len(sample.continuous_values) != len(action_names) or not all(math.isfinite(v) for v in sample.continuous_values)):
        raise ValueError('invalid continuous input values')
    if sample.values:
        if sample.scores or len(sample.values) != len(action_names):
            raise ValueError('ambiguous or mismatched classification values')
        scores = dict(zip(action_names, sample.values, strict=True))
    else:
        if (len(sample.scores) != len(action_names) or
                any(s.label != name for s, name in zip(sample.scores, action_names))):
            raise ValueError('sample labels differ from upstream action_names')
        scores = {s.label: s.value for s in sample.scores}
    if sample.stream.classes and tuple(sample.stream.classes) != action_names:
        raise ValueError('stream classes differ from upstream action_names')
    if regression:
        if (len(sample.is_value) != len(action_names) or sample.continuous_values or
                any(not math.isfinite(v) or (not raw and not 0 <= v <= 1)
                    for raw,v in zip(sample.is_value, scores.values()))):
            raise ValueError('invalid typed regression vector')
        return sample.stream_session, sample.sequence, scores
    if sample.is_value or any(not math.isfinite(v) or v < 0 for v in scores.values()):
        raise ValueError('invalid class score')
    maximum = max(scores.values())
    if maximum == 0:
        raise ValueError('zero distribution')
    if sample.HasField('stream') and sample.stream.classes and tuple(sample.stream.classes) != action_names:
        raise ValueError('stream classes differ from upstream action_names')
    if sample.scale == wire.Classification.PROBABILITY:
        if maximum > 1 or not math.isclose(sum(scores.values()), 1, abs_tol=1e-5):
            raise ValueError('probabilities must sum to one')
    elif sample.scale == wire.Classification.WEIGHT:
        scores = {k:v/maximum for k,v in scores.items()}
        total = sum(scores.values()); scores = {k:v/total for k,v in scores.items()}
    else:
        raise ValueError('unknown classification scale')
    return sample.stream_session, sample.sequence, scores


def pack_vector(values, metadata, *, session, sequence, timestamp_us, destination, weights=False, continuous_values=(), manual_rates=(), is_value=None):
    """Adapt a labeled vector (including glove LSL metadata) without guessing channel order."""
    channels = metadata.get('channels')
    classes = metadata.get('action_names', metadata.get('classes'))
    if classes is None:
        if not channels:
            raise ValueError('ordered action_names/classes or labeled channels required')
        classes = [channel['label'] for channel in channels]
    if isinstance(classes, str): classes = classes.split('|')
    classes = list(classes)
    if metadata.get('classes') is not None:
        declared = metadata['classes'].split('|') if isinstance(metadata['classes'], str) else list(metadata['classes'])
        if declared != classes:
            raise ValueError('classes differ from action_names')
    if channels is not None:
        if classes != [channel['label'] for channel in channels]:
            raise ValueError('classes differ from channel labels')
        unit = 'weight' if weights else 'probability'
        if any(channel.get('unit', unit) != unit for channel in channels):
            raise ValueError('channel unit differs from vector scale')
    if metadata.get('channel_count') is not None and int(metadata['channel_count']) != len(classes):
        raise ValueError('channel count differs from classes')
    msg = wire.Envelope(timestamp=timestamp_us, send_from=node.NODE_DECODER, send_to=[destination], type=6)
    msg.decoder.type = wire.DEC_CONTROL_CLASSIFICATION if is_value is None else wire.DEC_CONTROL_REGRESSION
    sample = msg.decoder.classification
    sample.stream_session = session; sample.sequence = sequence
    sample.scale = wire.Classification.WEIGHT if weights else wire.Classification.PROBABILITY
    sample.action_names.extend(classes)
    info = sample.stream
    for key in ('name','type','source_id','content_type','channel_format','run_id','model_type','model_version'):
        if key in metadata: setattr(info,key,str(metadata[key]))
    for key in ('nominal_srate','window_ms','window_hop_ms'):
        if key in metadata:
            value=float(metadata[key])
            if not math.isfinite(value) or value < 0: raise ValueError('invalid '+key)
            setattr(info,key,value)
    known = set(info.DESCRIPTOR.fields_by_name) | {'channel_count', 'action_names'}
    for k, v in metadata.items():
        if k not in known:
            info.extra[k] = v if isinstance(v, str) else json.dumps(v, allow_nan=False)
    sample.values.extend(values)
    sample.manual_rates.extend(manual_rates)
    sample.continuous_values.extend(continuous_values)
    if is_value is not None:
        sample.is_value.extend(is_value)
    data=msg.SerializeToString(); decode_distribution(data,destination,allow_regression=is_value is not None)
    return data
