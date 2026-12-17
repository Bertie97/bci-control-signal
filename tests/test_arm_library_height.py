from bci_control_arm.actions import catalog
from bci_control_signal.keyboard.qt_arm import Library
from bci_control_signal.qt_ui import application


def test_shared_editor_saves_arm_height(tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM','offscreen')
    app = application()
    path = tmp_path/'library.json'
    data = catalog.load()
    ids = [a['id'] for a in data['actions']]
    assert 'claw_height' not in ids
    assert '200 mm' in catalog.paired_descriptions(data)['action:claw_idle_z']['preview']
    catalog.save(data,path)
    from bci_control_signal.sm_bridge.tls_runtime import LiveSources
    import json,time,pytest
    sources = LiveSources()
    panel = Library(None,source=sources,path=path)
    panel.choices.setCurrentRow(ids.index('claw_idle_z'))
    panel.tree.setCurrentItem(panel.tree.topLevelItem(0))
    sources.observe_feedback(json.dumps(dict(timestamp=time.time(),task='arm_reach',control_source='arm',position=[.1,.2,.2375])))
    panel.capture_button.click()
    assert panel.values[0].value() == 237.5
    panel.store(True)
    panel.action_field.setText('start_height')
    panel.save_action()
    panel.save_bridge_field('action:lift','action:pickup')
    panel.save_bridge_field('control:left','control:move_left')
    with pytest.raises(ValueError):
        panel.save_bridge_field('action:put','action:pickup')
    panel.close()
    data = catalog.load(path)
    assert '237.5 mm' in catalog.paired_descriptions(data)['action:start_height']['preview']
    names = catalog.paired_fields(catalog.load(path))
    assert 'action:claw_idle_z' not in names
