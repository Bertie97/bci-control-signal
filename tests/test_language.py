from bci_control_signal.keyboard.language import LanguageState


def test_language_state_defaults_to_chinese_and_toggles() -> None:
    state = LanguageState()
    seen = []
    state.add_listener(seen.append)

    assert state.translate("中文", "English") == "中文"
    assert state.toggle() == "en"
    assert state.translate("中文", "English") == "English"
    assert state.toggle() == "zh"
    assert seen == ["zh", "en", "zh"]


def test_language_state_rejects_unknown_language() -> None:
    try:
        LanguageState("ja")
    except ValueError:
        pass
    else:
        raise AssertionError("unknown language should be rejected")
