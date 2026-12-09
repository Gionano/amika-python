from pathlib import Path

import pytest

from amika.__main__ import main
from amika.ui import scene_trial


def test_trial_requires_a_new_profile_and_owns_its_report(tmp_path, monkeypatch):
    storage = tmp_path / '.local'
    monkeypatch.setattr(scene_trial, '_TRIAL_STORAGE', storage)
    avatar = tmp_path / 'Witch.model3.json'
    avatar.write_text('{}', encoding='utf-8')
    profile = storage / 'trial'
    report = profile / 'timing.json'

    with pytest.raises(ValueError):
        scene_trial.prepare_scene_trial(avatar, profile, storage / 'other.json')
    assert not profile.exists()
    with pytest.raises(ValueError):
        scene_trial.prepare_scene_trial(avatar, tmp_path / 'outside')

    assert scene_trial.prepare_scene_trial(avatar, profile, report) == (avatar, profile, report)
    scene_trial.save_trial_report(report, {'valid': True})
    with pytest.raises(FileExistsError):
        scene_trial.save_trial_report(report, {'valid': False})
    assert 'true' in report.read_text(encoding='utf-8')
    with pytest.raises(ValueError):
        scene_trial.prepare_scene_trial(avatar, profile)


def test_trial_rejects_normal_chat_flags_before_admission(monkeypatch):
    def unexpected_prepare(*_):
        pytest.fail('An invalid invocation reached trial storage.')

    monkeypatch.setattr(scene_trial, 'prepare_scene_trial', unexpected_prepare)
    with pytest.raises(SystemExit, match='2'):
        main(['--scene-trial', 'widgets', '--avatar', str(Path('Witch.model3.json')),
              '--data-dir', '.local/trial', '--chat'])
