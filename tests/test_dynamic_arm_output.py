from bci_control_signal.actions.catalog import save
from bci_control_signal.sm_bridge.sources import load_output_protocol
from bci_control_signal.sm_bridge.bridge import OutputSignal, map_action


def test_live_arm_protocol_tracks_edits_and_uses_stable_id(tmp_path):
    path = tmp_path/'library.json'
    action = dict(id='MixedCase', name='A', steps=[dict(kind='control_command',command='gripper_open')])
    for label in ['A','B']:
        save(dict(schema_version=1,actions=[action | {'name':label}]), path)
        name, stream_type, choices = load_output_protocol(path)
        assert (name,stream_type) == ('BCI Arm Control','BCIControlSignal')
        assert choices == {label:('action:MixedCase',1.)}
        packet = map_action('class1',[OutputSignal('class1', *choices[label])],task='arm_reach',source_id='test',sequence=1)
        assert packet['active'] == [packet['signal']] == ['action:MixedCase']
    save(dict(schema_version=1,actions=[]), path)
    assert load_output_protocol(path)[2] == {}
