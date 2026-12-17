import pytest


@pytest.mark.parametrize(('duration','expected'), [(.16,'idle_2'), (.36,'grip_1')])
def test_default_probability_click_and_passthrough(duration, expected):
    from bci_control_signal.sm_bridge.bridge import ActionMapping, BridgeConfig, build_policy, direct_state, sync_outputs
    cfg = BridgeConfig(task='arm_five', mappings=[ActionMapping(k,'left',k) for k in ('idle','up','down','left','right','click')])
    catalog = {k:(k,1.) for k in ('IDLE','left','click','mode_next','control:gripper_cycle','action:j7_sweep','control:j6_swing_left')}
    sync_outputs(cfg,catalog)
    policy = build_policy(cfg)
    visited = []
    for i in range(-50,60):
        t = i / 100
        click = float(0 <= t < duration)
        scores = {'click':click,'idle':1-click}
        policy.observe(scores, 1800000000+t, .12)
        visited.append(policy.update(scores,t,stale=False))
    assert expected in visited and visited[-1] == ('idle_2' if expected=='idle_2' else 'idle_1')
    assert ('grip_1' if expected=='idle_2' else 'idle_2') not in visited
    actions = {r.signal:r.action for r in cfg.outputs}
    assert not set(actions.values()) & {'left','click','mode_next'}
    for i in range(60,81):
        scores = {'left':1.,'idle':0.,'click':0.}
        policy.observe(scores,1800000000+i/100,.12)
    assert actions[policy.current] == ('action:j7_sweep' if expected=='idle_2' else 'control:j6_swing_left')
    policy.update({}, 1., stale=True)
    for i in range(81,110):
        policy.observe(scores,1800000000+i/100,.12)
    assert policy.current == 'idle_1'
    edges = list(cfg.policy_config['transitions'])
    cfg.policy_config['graph_enabled'] = False
    sync_outputs(cfg,catalog)
    assert build_policy(cfg) is None and cfg.policy_config['transitions'] == edges
    assert direct_state(cfg, {'left':1.}) == 'idle_1'


def test_direct_state_blocks_ties_and_conflicts_outside_current_input():
    from bci_control_signal.sm_bridge.bridge import BridgeConfig, ActionMapping, direct_state
    cfg = BridgeConfig(mappings=[ActionMapping(k,'left',k) for k in ('left','up')])
    assert direct_state(cfg, {'left':.5,'up':.5}) == 'idle'
    assert direct_state(cfg, {'left':1.}) == 'left'
    cfg.policy_config['state_inputs'] = {'a':'up','b':'up','left':'left'}
    assert direct_state(cfg, {'left':1.}) == 'idle'

from bci_control_signal.sm_bridge.bridge import GraphStateMachine


def gesture_graph():
    def edge(source, target, kind):
        return dict(source=source, target=target, condition_config=dict(
            trigger=dict(kind=kind, input='click', seconds=.3)))
    return GraphStateMachine(dict(transitions=[edge('idle', 'wait', 'press'),
        edge('wait', 'mode', 'short_release'), edge('wait', 'grip', 'held'),
        edge('grip', 'idle', 'release'), edge('mode', 'idle', 'after_output')]))


@pytest.mark.parametrize(('duration', 'expected'), [(.299, 'mode'), (.300, 'grip'), (.301, 'grip')])
def test_release_boundary(duration, expected):
    policy = gesture_graph()
    for t, down in [(-.01, 0), (0, 1), (.10, 1), (.20, 1), (duration, 0)]:
        policy.observe({'click': down}, 1800000000 + t, .12)
    assert policy.update({'idle': 1}, 99, stale=False) == expected
    assert policy.update({'idle': 1}, 100, stale=False) == 'idle'


def test_silence_disarms_until_release_then_new_press():
    policy = gesture_graph()
    for t, down in [(0, 0), (.01, 1), (.32, 1), (.34, 0)]:
        policy.observe({'click': down}, t, .12)
    assert policy.current == 'idle'
    for t in [.35, .45, .55, .65, .75]:
        policy.observe({'click': 1}, t, .12)
    assert policy.current == 'grip'
    policy.observe({'click': 0}, .76, .12)
    assert policy.current == 'idle'
