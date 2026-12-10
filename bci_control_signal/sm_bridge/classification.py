"""Validate an authenticated decoder frame before handing scores to the SM."""
import json
import math

from ..terminal_bindings import node_pb2 as node
from . import peripheral_v1_pb2 as wire


def decode_distribution(data, destination):
    msg = wire.Envelope.FromString(data)
    d = msg.decoder
    if (msg.type != 6 or msg.send_from != node.NODE_DECODER or destination not in msg.send_to
            or msg.timestamp <= 0 or d.type != wire.DEC_CONTROL_CLASSIFICATION
            or not d.HasField('classification')):
        raise ValueError('not a classification frame for this endpoint')
    sample = d.classification
    if len(sample.stream_session) != 16 or not sample.sequence or not 2 <= len(sample.scores) <= 256:
        raise ValueError('invalid session, sequence or class count')
    action_names = tuple(sample.action_names)
    if (not 2 <= len(action_names) <= 256 or len(set(action_names)) != len(action_names)
            or any(not name.strip() or len(name) > 128 for name in action_names)):
        raise ValueError('invalid or missing upstream action_names')
    scores = {}
    for score in sample.scores:
        if (not score.label.strip() or score.label in scores or len(score.label) > 128
                or not math.isfinite(score.value) or score.value < 0):
            raise ValueError('invalid or duplicate class score')
        scores[score.label] = score.value
    maximum = max(scores.values())
    if maximum == 0:
        raise ValueError('zero distribution')
    if tuple(scores) != action_names:
        raise ValueError('sample labels differ from upstream action_names')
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


def pack_vector(values, metadata, *, session, sequence, timestamp_us, destination, weights=False):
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
    msg.decoder.type = wire.DEC_CONTROL_CLASSIFICATION
    sample = msg.decoder.classification
    sample.stream_session = session; sample.sequence = sequence
    sample.scale = wire.Classification.WEIGHT if weights else wire.Classification.PROBABILITY
    sample.action_names.extend(classes)
    info = sample.stream
    info.classes.extend(classes)
    for key in ('name','type','source_id','content_type','channel_format','run_id','model_type','model_version'):
        if key in metadata: setattr(info,key,str(metadata[key]))
    for key in ('nominal_srate','window_ms','window_hop_ms'):
        if key in metadata:
            value=float(metadata[key])
            if not math.isfinite(value) or value < 0: raise ValueError('invalid '+key)
            setattr(info,key,value)
    known = set(info.DESCRIPTOR.fields_by_name) | {'channel_count', 'action_names'}
    info.extra.update({k: v if isinstance(v, str) else json.dumps(v, allow_nan=False)
                       for k, v in metadata.items() if k not in known})
    for label,value in zip(classes,values,strict=True): sample.scores.add(label=label,value=value)
    data=msg.SerializeToString(); decode_distribution(data,destination)
    return data
