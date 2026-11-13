import json

import pytest

from amika.core.paths import AppPaths
from amika.setup.progress import SetupProgress


def test_setup_resume_without_importing_other_state(tmp_path):
    progress = SetupProgress(AppPaths(tmp_path))
    progress.complete("language", language="en")
    progress.complete("avatar", avatarPath="C:/explicit/model.model3.json")
    restored = SetupProgress(AppPaths(tmp_path)).read()
    assert restored["language"] == "en"
    assert restored["completedSteps"] == ["language", "avatar"]
    assert not (tmp_path / "settings.json").exists()


def test_corrupt_progress_is_preserved(tmp_path):
    path = tmp_path / "setup-progress.json"
    original = json.dumps({"unexpected": "retain this"})
    path.write_text(original)
    progress = SetupProgress(AppPaths(tmp_path))
    with pytest.raises(ValueError):
        progress.complete("chat")
    assert path.read_text() == original


@pytest.mark.parametrize("change", [{"schemaVersion": True}, {"completedSteps": ["chat", "chat"]},
                                    {"avatarPath": "x" * 4097}, {"completedSteps": [["chat"]]}])
def test_invalid_progress_schema_cannot_be_marked_complete(tmp_path, change):
    progress = SetupProgress(AppPaths(tmp_path))
    value = {**progress.read(), **change}
    progress.path.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        progress.complete("chat")
    assert json.loads(progress.path.read_text()) == value
