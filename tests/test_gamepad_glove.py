import pytest

from bci_control_signal.sm_bridge.bridge import BridgeConfig, OutputSignal, map_action
from bci_control_signal.sm_bridge.control_profiles import apply_profile, glove_commands


def test_glove_rules_roundtrip_and_conflicts(tmp_path):
    cfg = BridgeConfig()
    apply_profile(cfg, 'gamepad_glove')
    cfg.save(tmp_path/'glove.json')
    cfg = BridgeConfig.load(tmp_path/'glove.json')
    rows = {r.signal:r for r in cfg.outputs}
    for hand, keys in [('left', ('l3','l1','l2','dpad_up','dpad_left')),
                       ('right', ('r3','r1','r2','y','b'))]:
        bindings = dict(zip(keys, ('thumb','index','middle','ring','little'), strict=True))
        bindings.update({f'{hand}_stick_{d}':'thumb' for d in ('up','down','left','right')})
        for key, finger in bindings.items():
            assert glove_commands(cfg, rows, {key:.1}) == {'left':'IDLE','right':'IDLE',hand:finger+'_bend'}
    assert glove_commands(cfg, rows, dict(l1=1, l3=1, y=1)) == {'left':'IDLE','right':'ring_bend'}
    assert glove_commands(cfg, rows, dict(l3=1, r3=1)) == {'left':'thumb_bend','right':'thumb_bend'}
    rows['l3'].enabled = False
    assert glove_commands(cfg, rows, dict(l3=1))['left'] == 'IDLE'


def test_legacy_arm_rule_defaults_right():
    rule = OutputSignal('up', 'ascend', 1.)
    assert map_action('up', [rule], task='arm_reach', sequence=0, source_id='test')['hand'] == 'right'
    with pytest.raises(ValueError, match='hand'):
        OutputSignal('up', 'ascend', 1., hand='both')
