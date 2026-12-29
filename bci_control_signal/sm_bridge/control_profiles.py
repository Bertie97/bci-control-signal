"""Graph/output-only presets; never replace input mappings or TLS settings."""
from copy import deepcopy
from .evidence import FIVE_INPUTS, condition, describe, install_five_way, migrate_sweeps

NAMES = {'input':'图与输出预设', 'five':'机械臂5路控制', 'claw':'机械臂二维抓娃娃',
         'gamepad_glove':'气动手套（双手手柄）',
         'gamepad_classification':'实体手柄（分类版）', 'gamepad_regression':'实体手柄（回归版）',
         'drone_classification':'无人机（分类版）', 'drone_regression':'无人机（回归版）'}

ALIGN_BINDINGS = {'l3': 'gripper_align:down', 'r3': 'gripper_align:horizontal'}


def alignment_bound(cfg, request):
    from .bridge import state_inputs
    parts = request.split(':')
    if len(parts) != 3:
        return False
    action = 'gripper_align:' + parts[1]
    inputs = state_inputs(cfg)
    return any(r.enabled and r.action == action and ALIGN_BINDINGS.get(inputs.get(r.signal)) == action
               for r in cfg.outputs)

GAMEPAD_COMMANDS = {
    'left_stick_up':'forward', 'left_stick_down':'backward',
    'left_stick_left':'left', 'left_stick_right':'right',
    'right_stick_left':'yaw_left', 'right_stick_right':'yaw_right',
    'right_stick_up':'flange_pitch_down', 'right_stick_down':'flange_pitch_up',
    'y':'ascend', 'a':'descend', 'x':'j7_ccw', 'b':'j7_cw',
    'l1':'gripper_to_8900', 'r1':'gripper_to_0',
    'l2':'gripper_jog_open', 'r2':'gripper_jog_close',
}

DRONE_DIRECTIONS = ('forward','backward','left','right','ascend','descend','yaw_left','yaw_right')

FINGER_ACTIONS = ('thumb_bend', 'index_bend', 'middle_bend', 'ring_bend', 'little_bend')


def glove_commands(cfg, rows, values):
    active = {'left': set(), 'right': set()}
    for state, source in cfg.policy_config['state_inputs'].items():
        row = rows.get(state)
        if row and row.enabled and row.action in FINGER_ACTIONS and values.get(source, 0.) > 0:
            active[row.hand].add(row.action)
    return {hand: next(iter(actions)) if len(actions) == 1 else 'IDLE' for hand, actions in active.items()}


def migrate_drone_directions(cfg):
    policy = cfg.policy_config
    if policy.get('profile') != 'drone_classification' or policy.get('direction_version'):
        return
    inputs = policy.setdefault('state_inputs', {})
    for direction in DRONE_DIRECTIONS:
        inputs.setdefault(direction, direction)
    policy['direction_version'] = 1


def migrate_gamepad_graph(cfg):
    p = cfg.policy_config
    if p.get('profile') != 'gamepad_regression' or p.get('gamepad_graph_version'):
        return
    cfg.policy_type = 'classification_state_machine'
    p.update(gamepad_graph_version=1, graph_edited=True, input_kind='mixed')
    pairs = p.setdefault('state_inputs', {})
    pairs.setdefault('idle', '')
    if not p.get('transitions'):
        edges = []
        for state, key in pairs.items():
            if key not in p.get('classification_fields', ()):
                continue
            for a,b,rule in [('idle',state,condition(window=0.)),
                             (state,'idle',condition('P_source','<',.4,0.))]:
                edges.append(dict(source=a,target=b,condition_config={'conditions':[rule]},condition=describe([rule])))
        p['transitions'] = edges


def sync_input_profile(cfg):
    p = cfg.policy_config
    labels = [m.signal for m in cfg.mappings]
    if p.get('profile') != 'input' or p.get('input_schema') == labels or (not labels and p.get('input_schema')):
        return
    edges = []
    for label in labels:
        if label == 'idle':
            continue
        for a,b,rule in [('idle',label,condition('P_target','>',.6,.1,'>',.6)),
                         (label,'idle',condition('P_source','<',.4,.1,'>',.8))]:
            edges.append(dict(source=a,target=b,condition_config={'conditions':[rule]},condition=describe([rule])))
    p.update(input_schema=labels,state_inputs={k:k for k in labels},transitions=edges)


def apply_profile(cfg, name):
    from .bridge import ActionMapping, BridgeConfig, OutputSignal, regression_outputs
    if name == 'gamepad_glove':
        from .presets import load_preset
        preset = load_preset(name)
        cfg.policy_type, cfg.policy_config, cfg.outputs = preset.policy_type, preset.policy_config, preset.outputs
        return
    if name == 'gamepad_classification':
        from ..joystick.gamepad_widget import GAMEPAD_FIELDS
        cfg.policy_type = 'classification_state_machine'
        cfg.policy_config = dict(BridgeConfig().policy_config, profile=name, graph_enabled=False,
                                 state_inputs={k:k for k in GAMEPAD_FIELDS})
        cfg.outputs = []
        return
    if name == 'gamepad_regression':
        from ..joystick.regression import AXES, BUTTONS
        cfg.policy_type = 'none'
        cfg.policy_config = dict(BridgeConfig().policy_config, profile=name,
                                 classification_fields=list(BUTTONS), regression_fields=list(AXES),
                                 regression_filter='pass', state_inputs={k:k for k in BUTTONS})
        cfg.outputs = []
        migrate_gamepad_graph(cfg)
        cfg.outputs.extend(regression_outputs(cfg))
        return
    if name in ('drone_classification', 'drone_regression'):
        labels = ('idle', *DRONE_DIRECTIONS)
        cfg.outputs = [OutputSignal(k,k,1.,[k],automatic=True) for k in DRONE_DIRECTIONS]
        cfg.policy_config = dict(BridgeConfig().policy_config, profile=name, graph_enabled=False,
                                 state_inputs={label: label for label in labels})
        if name == 'drone_regression':
            labels = ('idle', 'land', 'takeoff', 'yaw_left', 'yaw_right')
            edges = []
            for key in labels[1:]:
                for a,b,rule in [('idle',key,condition(window=0.)),
                                 (key,'idle',condition('P_source','<',.4,0.))]:
                    edges.append(dict(source=a,target=b,condition_config={'conditions':[rule]},condition=describe([rule])))
            cfg.policy_config.update(input_kind='mixed', classification_fields=list(labels),
                                     regression_fields=['dx','dy','dz'], graph_enabled=True,
                                     state_inputs={k:k for k in labels}, transitions=edges,
                                     graph_edited=True, regression_filter='pass')
            cfg.outputs = [OutputSignal(k,k,1.,[k],automatic=True) for k in labels[1:]]
            cfg.outputs.extend(regression_outputs(cfg))
            cfg.policy_type = 'classification_state_machine'
        else:
            cfg.policy_type = 'classification_state_machine'
            migrate_drone_directions(cfg)
        return
    if name == 'input':
        cfg.policy_type = 'classification_state_machine'
        cfg.policy_config = dict(BridgeConfig().policy_config, profile=name, graph_edited=True)
        cfg.outputs = []
        sync_input_profile(cfg)
        return
    temp = BridgeConfig(task='arm_five', mappings=[ActionMapping(k,'left',k) for k in sorted(FIVE_INPUTS)])
    install_five_way(temp)
    p = deepcopy(temp.policy_config)
    p['profile'] = name
    if name == 'claw':
        pairs = {'standby':'idle','empty':'idle','loaded':'idle','lift':'click','put':'click'}
        actions = {'standby':'IDLE','empty':'action:claw_idle_z','loaded':'IDLE','lift':'action:lift','put':'action:put'}
        edges = []
        def edge(a,b,rule):
            edges.append(dict(source=a,target=b,condition_config={'conditions':[rule]},condition=describe([rule])))
        for a,b in [('lift','loaded'),('put','empty')]:
            edge(a,b,condition('P_X',state='action_completed',window=0.))
        edge('standby','empty',condition('P_source',window=0.))
        for idle,click in [('empty','lift'),('loaded','put')]:
            edge(idle,click,condition(window=0.))
            for direction,command in [('up','forward'),('down','backward'),('left','left'),('right','right')]:
                state = idle+'_'+direction
                pairs[state],actions[state] = direction,'control:'+command
                edge(idle,state,condition())
                edge(state,idle,condition('P_source','≤',.4))
        for e in edges:
            if e['source'] == 'empty':
                rules = e['condition_config']['conditions']
                rules.append(condition('P_X',state='action_completed',window=0.))
                e['condition'] = describe(rules)
        p.update(safe_class='standby',state_inputs=pairs, mode_actions=actions,mode_idles=['standby','empty','loaded'],transitions=edges)
    elif name != 'five':
        raise ValueError('未知预设')
    cfg.policy_type = 'classification_state_machine'
    cfg.policy_config = p
    cfg.outputs = []
    migrate_claw(cfg)


class InputMismatch(ValueError):
    def __init__(self, message, fields):
        super().__init__(message)
        self.fields = list(dict.fromkeys(fields))


def validate_profile(cfg, labels=None):
    migrate_gamepad_graph(cfg)
    migrate_sweeps(cfg)
    p = cfg.policy_config
    migrate_claw(cfg)
    if not p.get('profile') or p['profile'] == 'gamepad_regression':
        return
    if p['profile'] == 'gamepad_glove':
        required = set(p['state_inputs'].values()) - {''}
        if labels is not None and not required.issubset(labels):
            raise InputMismatch('气动手套预设需要完整的手柄分类输入', sorted(required))
        return
    if p['profile'] == 'gamepad_classification':
        if labels is not None and ('idle' not in labels or not set(labels).intersection(GAMEPAD_COMMANDS)):
            raise InputMismatch('实体手柄分类版需要 idle 和手柄方向或按键分类', ('idle', *GAMEPAD_COMMANDS))
        return
    if p['profile'] in ('drone_classification', 'drone_regression'):
        if labels is not None and p['profile'] == 'drone_classification':
            pairs = p.get('state_inputs', {k:k for k in ('idle', *DRONE_DIRECTIONS)})
            available = set(labels) - {''}
            idle = pairs.get('idle')
            if idle not in available or not any(pairs.get(k) in available - {idle} for k in DRONE_DIRECTIONS):
                raise InputMismatch('无人机分类预设需要 idle 和至少一个运动方向', [pairs[k] for k in ('idle', *DRONE_DIRECTIONS) if pairs.get(k)])
        return
    if p['profile'] == 'input':
        if labels is not None and 'idle' not in labels:
            raise InputMismatch('图与输出预设需要 idle 输入态', ('idle', *labels))
        return
    if labels is not None and set(labels) != FIVE_INPUTS:
        missing, extra = FIVE_INPUTS-set(labels), set(labels)-FIVE_INPUTS
        raise InputMismatch('预设输入不匹配：缺少 '+(', '.join(sorted(missing)) or '无')+'；多出 '+(', '.join(sorted(extra)) or '无'), sorted(FIVE_INPUTS))
    if p['profile'] == 'claw':
        if cfg.policy_type != 'classification_state_machine' or not p.get('graph_enabled', True) or not p.get('enter_threshold'):
            raise ValueError('抓娃娃预设需要启用概率图，不能透传')


def _merge_claw_directions(cfg):
    p = cfg.policy_config
    actions, inputs = p['mode_actions'], p['state_inputs']
    positions = p.get('transition_positions',{})
    for direction in ('up','down','left','right'):
        empty, loaded = ('empty_'+direction, 'loaded_'+direction)
        if (direction in actions or empty not in actions or actions[empty] != actions.get(loaded)
                or inputs.get(empty) != direction or inputs.get(loaded) != direction):
            continue
        rows = [o for o in cfg.outputs if o.signal in (empty,loaded)]
        def settings(row):
            return {k:v for k,v in vars(row).items() if k not in ('signal','color')}
        if rows and (len(rows)!=2 or settings(rows[0]) != settings(rows[1])):
            continue
        # A custom cross-edge may depend on which copy of the state is active.
        related = [e for e in p['transitions'] if {e['source'],e['target']} & {empty,loaded}]
        if {(e['source'],e['target']) for e in related} != {
                ('empty',empty),(empty,'empty'),('loaded',loaded),(loaded,'loaded')}:
            continue
        exits = [e for e in related if e['source'] in (empty,loaded)]
        if len(exits)!=2 or exits[0]['condition_config'] != exits[1]['condition_config']:
            continue
        for e in related:
            if e['source'] in (empty,loaded):
                e.update(source=direction,return_to_entry=True,condition=e['condition']+'；返回进入前的空闲态')
            else:
                e['target'] = direction
        for mapping in (actions,inputs,positions):
            if empty in mapping:
                mapping[direction] = mapping.pop(empty)
            mapping.pop(loaded,None)
        if rows:
            rows[0].signal = direction
            cfg.outputs.remove(rows[1])


def migrate_claw(cfg):
    p = cfg.policy_config
    if p.get('profile') != 'claw':
        return
    actions = p.get('mode_actions',{})
    if actions.get('loaded') == 'action:claw_idle_z':
        actions['loaded'] = 'IDLE'
        for e in p['transitions']:
            if e['source'] == 'loaded':
                rules = e['condition_config'].get('conditions',[])
                guard = condition('P_X',state='action_completed',window=0.)
                if len(rules)>1 and rules[-1] == guard:
                    rules.pop()
                    e['condition'] = describe(rules)
    if actions.get('initialize') != 'action:claw_height':
        _merge_claw_directions(cfg)
        return
    p['mode_actions'].pop('initialize')
    p['state_inputs'].pop('initialize',None)
    p.get('transition_positions',{}).pop('initialize',None)
    p['transitions'] = [e for e in p['transitions'] if e['source'] != 'initialize']
    for e in p['transitions']:
        if e['target'] == 'initialize':
            e['target'] = 'empty'
        if e['source'] == 'empty':
            rules = e['condition_config']['conditions']
            rules.append(condition('P_X',state='action_completed',window=0.))
            e['condition'] = describe(rules)
    p['mode_actions']['empty'] = 'action:claw_idle_z'
    p.pop('initial_z_mm',None)
    cfg.outputs = [o for o in cfg.outputs if o.signal != 'initialize']
    _merge_claw_directions(cfg)
