import pytest

from bci_control_signal.sm_bridge.bridge import ActionMapping, BridgeConfig, build_policy
from bci_control_signal.sm_bridge.control_profiles import apply_profile, validate_profile
from bci_control_signal.sm_bridge.evidence import FIVE_INPUTS


def test_input_profile_mirrors_classes_and_strict_window_rules():
    from bci_control_signal.sm_bridge.bridge import sync_outputs
    cfg = BridgeConfig(mappings=[ActionMapping(k,'left',k) for k in ('idle','reach','release')])
    apply_profile(cfg,'input')
    sync_outputs(cfg,{})
    assert [o.signal for o in cfg.outputs] == ['idle','reach','release']
    rules = {(e['source'],e['target']):e['condition_config']['conditions'][0] for e in cfg.policy_config['transitions']}
    assert len(rules) == 4
    for label in ('reach','release'):
        for r,expected in [(rules['idle',label],('P_target','>',.6,.1,'>',.6)),
                           (rules[label,'idle'],('P_source','<',.4,.1,'>',.8))]:
            assert tuple(r[k] for k in ('variable','operator','threshold','time_window_s','coverage_operator','coverage')) == expected
    cfg.mappings.pop()
    sync_outputs(cfg,{})
    assert [o.signal for o in cfg.outputs] == ['idle','reach']
    assert len(cfg.policy_config['transitions']) == 2


def test_claw_requires_height_schema_and_completed_action():
    mappings = [ActionMapping(k,'left',k) for k in FIVE_INPUTS]
    cfg = BridgeConfig(mappings=mappings)
    apply_profile(cfg,'claw')
    assert cfg.mappings is mappings
    assert 'initial_z_mm' not in cfg.policy_config
    with pytest.raises(ValueError, match='缺少 click'):
        validate_profile(cfg,FIVE_INPUTS-{'click'})
    validate_profile(cfg,FIVE_INPUTS)
    graph = build_policy(cfg)
    for i,(key,done,expected) in enumerate([
        ('click',0,'standby'),('idle',0,'empty'),('click',0,'empty'),
        ('idle',1,'empty'),('idle',1,'empty'),('click',1,'lift'),('click',0,'lift'),
        ('click',1,'loaded'),('click',0,'loaded'),('idle',0,'loaded'),
        ('click',0,'put'),('idle',1,'empty')]):
        scores = {k:float(k==key) for k in FIVE_INPUTS}
        graph.observe(dict(scores, action_completed=done),i*.05,.12)
        assert graph.update(scores,i*.05,stale=False) == expected


@pytest.mark.parametrize('direction', ['up','down','left','right'])
def test_claw_held_direction_after_completion_without_idle(direction):
    cfg = BridgeConfig(mappings=[ActionMapping(k,'left',k) for k in FIVE_INPUTS])
    apply_profile(cfg,'claw')
    graph = build_policy(cfg)
    for i, (key, done) in enumerate([('idle',0), ('click',1), (direction,0), (direction,1)] + [(direction,0)]*5):
        scores = {k:float(k==key) for k in FIVE_INPUTS}
        graph.observe(dict(scores,action_completed=done), i*.05, .12)
    assert graph.current == direction


@pytest.mark.parametrize('direction', ['up','down','left','right'])
def test_claw_direction_returns_to_original_idle(direction):
    cfg = BridgeConfig(mappings=[ActionMapping(k,'left',k) for k in FIVE_INPUTS])
    apply_profile(cfg,'claw')
    actions = cfg.policy_config['mode_actions']
    assert 'loaded_'+direction not in actions and 'empty_'+direction not in actions
    graph = build_policy(cfg)
    stamp = 0.
    def hold(key,done):
        nonlocal stamp
        for _ in range(5):
            scores = {k:float(k==key) for k in FIVE_INPUTS}
            graph.observe(dict(scores,action_completed=done),stamp,.12)
            state = graph.update(scores,stamp,stale=False)
            stamp += .05
        return state
    assert hold('idle',0) == 'empty'
    assert hold(direction,1) == direction
    assert hold('idle',0) == 'empty'
    assert hold('click',1) == 'loaded'
    assert hold('idle',0) == 'loaded'
    assert hold(direction,0) == direction
    assert hold('idle',0) == 'loaded'
    assert actions['loaded'] == 'IDLE'
    assert hold('click',0) == 'put'
