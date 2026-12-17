import pytest

from bci_control_signal.sm_bridge.bridge import BridgeConfig
from bci_control_signal.sm_bridge.control_profiles import apply_profile
from bci_control_signal.sm_bridge.regression import ScalarFilter, split_fields


def test_gamepad_preset_separates_buttons_even_when_all_flags_are_raw(tmp_path):
    cfg = BridgeConfig()
    apply_profile(cfg, 'gamepad_regression')
    path = tmp_path/'preset.json'
    cfg.save(path)
    p = BridgeConfig.load(path).policy_config
    buttons, axes = split_fields({'dx': -.8, 'dz': .2, 'r1': 1}, (True,)*3, p)
    assert buttons == {'r1': 1} and axes == {'dx': -.8, 'dz': .2}
    assert set(p['regression_fields']) == {'dx','dy','dz','dtheta','dphi','droll'}
    assert not set(axes).intersection(p['state_inputs'])


@pytest.mark.parametrize('mode', ['pass','window','kalman'])
def test_filters_signed_axes_and_resets_after_gap(mode):
    filt = ScalarFilter()
    p = {'regression_filter': mode, 'regression_window_s': .1}
    assert filt.update({'dx': -1., 'dy': 0.}, 0., p, .15)['dx'] == -1.
    out = filt.update({'dx': 0., 'dy': 0.}, .05, p, .15)
    assert out['dy'] == 0.
    if mode == 'pass': assert out['dx'] == 0.
    elif mode == 'window': assert out['dx'] == -.5
    else: assert -1. < out['dx'] < 0.
    if mode == 'window':
        assert filt.update({'dx': 1., 'dy': 0.}, .14, p, .15)['dx'] == .5
    assert filt.update({'dx': 1., 'dy': 0.}, 1., p, .15)['dx'] == 1.


def test_wire_defaults_and_invalid_classification_override():
    assert split_fields({'x': 1., 'a': -3.}, [False, True], {}) == ({'x': 1.}, {'a': -3.})
    with pytest.raises(ValueError):
        split_fields({'a': -.3}, [True], {'classification_fields':['a']})
    with pytest.raises(ValueError):
        BridgeConfig(policy_config={'measurement_noise': 0}).validate()
