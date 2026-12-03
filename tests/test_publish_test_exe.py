import pytest

from scripts import publish_test_exe as publish


def test_release_rejects_missing_new_application_module(tmp_path):
    source = tmp_path / "app" / "new_feature.py"
    source.parent.mkdir()
    source.write_text("RESULT = 42\n", encoding="utf-8")

    with pytest.raises(ValueError, match="app/new_feature.py"):
        publish.check_module_coverage({}, tmp_path)


def test_release_carries_current_user_overrides_without_changing_original(tmp_path):
    old, new = [tmp_path / name / "ScientificFigureExtractor.exe" for name in ("installed", "release")]
    for exe in (old, new):
        (exe.parent / "config").mkdir(parents=True)
        exe.touch()
    original = b"llm:\r\n  api_key: local-override\r\n"
    previous = old.parent / "config/user.yaml"
    previous.write_bytes(original)

    publish.carry_preferences(old, new)
    assert (new.parent / "config/user.yaml").read_bytes() == previous.read_bytes() == original
    publish.carry_preferences(new, new)
    assert (new.parent / "config/user.yaml").read_bytes() == original
