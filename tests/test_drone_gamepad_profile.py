import pytest

from bci_control_signal.joystick.regression import DroneRegression
from bci_control_signal.sm_bridge.bridge import BridgeConfig
from bci_control_signal.sm_bridge.control_profiles import apply_profile


def test_drone_sticks_combine_translation_and_yaw():
    fields = DroneRegression().sample(dict(left_stick_up=.4, left_stick_right=.3,
                                           right_stick_up=.2, right_stick_left=.5), None, .1)
    assert fields == {'dx': .4, 'dy': -.3, 'dz': .2, 'yaw_left': 1.}


@pytest.mark.parametrize('raw,key', [({}, 'idle'), ({'y': 1}, 'takeoff'),
                                     ({'y': 1, 'a': 1}, 'land'), ({'right_stick_right': 1}, 'yaw_right')])
def test_drone_classes(raw, key):
    assert DroneRegression().sample(raw, None, .1) == {'dx': 0., 'dy': 0., 'dz': 0., key: 1.}


def test_drone_graph_excludes_continuous_axes():
    cfg = BridgeConfig()
    apply_profile(cfg, 'drone_regression')
    policy = cfg.policy_config
    discrete = {'takeoff','land','yaw_left','yaw_right'}
    assert set(policy['state_inputs']) == discrete | {'idle'}
    assert policy['regression_fields'] == ['dx','dy','dz']
    assert {(e['source'], e['target']) for e in policy['transitions']} == {
        edge for key in discrete for edge in [('idle', key), (key, 'idle')]}


def test_drone_legacy_axis_rows_bind_and_reload(tmp_path):
    from PySide6.QtWidgets import QApplication
    from bci_control_signal.sm_bridge.bridge import sync_outputs
    from bci_control_signal.sm_bridge.qt_gui import BridgeGUI
    from bci_control_signal.sm_bridge.tls_runtime import default_tls_config

    app = QApplication.instance() or QApplication([])
    cfg = default_tls_config()
    apply_profile(cfg, 'drone_regression')
    cfg.outputs = [r for r in cfg.outputs if not r.component]
    window = BridgeGUI(cfg)
    try:
        tree = window.lists[1]
        i = next(i for i,r in enumerate(cfg.outputs) if r.component == 'dx')
        binding = tree.itemWidget(tree.topLevelItem(i), 4)
        binding.setCurrentIndex(binding.findData('dy'))
        assert 'dy → drone_xyz (dx)' in tree.topLevelItem(i).text(3)
        path = tmp_path/'bridge.json'
        cfg.save(path)
        saved = BridgeConfig.load(path)
        sync_outputs(saved, {'drone_xyz': ('drone_xyz', 1.)})
        assert {r.component:r.value_input for r in saved.outputs if r.component} == dict(dx='dy',dy='dy',dz='dz')
        assert 'dx' not in saved.policy_config['state_inputs']
    finally:
        window.close()
