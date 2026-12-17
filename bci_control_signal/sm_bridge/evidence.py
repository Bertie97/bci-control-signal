"""Per-condition, time-weighted probability evidence."""
import math
import operator
from collections import deque

OPS = {'>': operator.gt, '<': operator.lt, '≥': operator.ge, '≤': operator.le,
       '>=': operator.ge, '<=': operator.le, '=': operator.eq, '≠': operator.ne, '≈': math.isclose}


def condition(variable='P_target', op='>', threshold=.6, window=.1, coverage_op='≥', coverage=1., **extra):
    return dict(variable=variable, operator=op, threshold=threshold, time_window_s=window,
                coverage_operator=coverage_op, coverage=coverage, join='and', **extra)


def conditions(rule):
    trigger = rule.get('trigger', {})
    kind = trigger.get('kind')
    if kind and kind != 'after_output':
        def level(window, op, fraction):
            return condition('P_X', window=window, coverage_op=op, coverage=fraction, state=trigger.get('input', 'click'))
        seconds = trigger.get('seconds', .3)
        return {'press': [level(.1, '<', .6), level(.05, '>', .6)],
                'release': [level(0, '≤', 0.)], 'held': [level(seconds, '≥', 1.)],
                'short_release': [level(0, '≤', 0.), level(seconds, '<', 1.)]}[kind]
    return [dict(condition(window=rule.get('time_window_s', .1)), **r) for r in rule.get('conditions', [])]


def describe(rows):
    return ' '.join(((' OR ' if r.get('join') == 'or' else ' AND ') if i else '') +
                    f"{r['variable']}{'('+r['state']+')' if r['variable'].endswith('_X') else ''} {r['operator']} {r['threshold']:g} · "
                    f"{r['time_window_s']:g}s {r['coverage_operator']} {100*r['coverage']:g}%" for i, r in enumerate(rows))


class Evidence:
    def __init__(self, rule, source, target):
        self.rule = rule
        self.label = {'source': source, 'target': target}.get(rule['variable'][2:], rule.get('state'))
        self.history = deque()

    def sample(self, scores, now):
        r, h = self.rule, self.history
        if self.label not in scores:
            h.clear()
            return False
        passed = OPS[r['operator']](scores[self.label], r['threshold'])
        if not h or h[-1][1] != passed:
            h.append((now, passed))
        span = r['time_window_s']
        start = now - span
        while len(h) > 1 and h[1][0] <= start:
            h.popleft()
        if span and h[0][0] > start + 1e-6:
            return False
        end, length = now, 0.
        for stamp, active in reversed(h):
            if active:
                length += end - max(start, stamp)
            end = stamp
        ratio = (1. if abs(length-span) <= 1e-6 else round(min(1., max(0., length / span)), 9)) if span else float(passed)
        return OPS[r['coverage_operator']](ratio, r['coverage'])


FIVE_INPUTS = {'idle', 'up', 'down', 'left', 'right', 'click'}
ARM_MODES = (
    ('tool_forward', 'tool_backward', 'j6_swing_left', 'j6_swing_right'),
    ('tool_ascend', 'tool_descend', 'j7_sweep', 'flange_sweep'),
)


def install_five_way(cfg):
    p = cfg.policy_config
    migrate_sweeps(cfg)
    if (cfg.task != 'arm_five' or {m.signal for m in cfg.mappings} != FIVE_INPUTS
            or p.get('graph_edited') or 'state_inputs' in p or p.get('transitions')):
        return
    edges, pairs, actions = [], {}, {}

    def edge(a, b, *rules):
        edges.append(dict(source=a, target=b, condition_config={'conditions':list(rules)}, condition=describe(rules)))

    for i, commands in enumerate(ARM_MODES, 1):
        idle, click, grip = f'idle_{i}', f'click_{i}', f'grip_{i}'
        pairs.update({idle:'idle', click:'click', grip:''})
        actions.update({idle:'IDLE', click:'IDLE', grip:'control:gripper_cycle'})
        for key, cmd in zip(('up','down','left','right'), commands, strict=True):
            pairs[cmd] = key
            actions[cmd] = ('action:' if cmd in ('j7_sweep','flange_sweep') else 'control:') + cmd
            edge(idle, cmd, condition('P_target','≥',p.get('enter_threshold',.6),p.get('window_s',.1),'≥',p.get('required_ratio',.8)))
            edge(cmd, idle, condition('P_source','≤',p.get('exit_threshold',.4),p.get('window_s',.1),'≥',p.get('required_ratio',.8)))
        edge(idle, click, condition(window=.1,coverage_op='<',coverage=.6), condition(window=.05,coverage_op='>',coverage=.6))
        edge(click, grip, condition('P_source',window=.3))
        edge(click, f'idle_{3-i}', condition('P_source',window=0.,coverage_op='≤',coverage=0.),
             condition('P_source',window=.3,coverage_op='<',coverage=1.))
        edge(grip, idle, condition('P_X',state=click,window=0.,coverage_op='≤',coverage=0.))
    p.update(graph_edited=True, five_way=True, profile='five', safe_class='idle_1', state_inputs=pairs,
             transitions=edges, mode_actions=actions, mode_idles=['idle_1','idle_2'])


def migrate_sweeps(cfg):
    p = cfg.policy_config
    if p.get('profile') == 'five':
        actions = p.get('mode_actions', {})
        for cmd in ('j7_sweep','flange_sweep'):
            if actions.get(cmd) == 'control:' + cmd:
                actions[cmd] = 'action:' + cmd
