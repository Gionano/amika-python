"""The installer carries preferences, never download authorization."""

import json

import pytest

from amika.setup.installer_handoff import (
    HANDOFF_FILENAME, InstallerHandoff, clear_installer_handoff, read_installer_handoff,
    write_installer_handoff,
)


def test_handoff_roundtrip_and_clear_only_matching_request(tmp_path):
    assert read_installer_handoff(tmp_path) is None
    handoff = InstallerHandoff(('sdcpp', 'bge'), 'cuda12', str(tmp_path / '模型 📦'))
    path = write_installer_handoff(tmp_path, handoff)
    assert path == tmp_path / HANDOFF_FILENAME
    assert read_installer_handoff(tmp_path) == handoff
    assert json.loads(path.read_text(encoding='utf-8')) == {
        'schemaVersion': 1, 'engines': ['sdcpp', 'bge'], 'sdcppVariant': 'cuda12',
        'storageDir': handoff.storage_dir,
    }
    replacement = InstallerHandoff(('bge',), 'auto', None)
    write_installer_handoff(tmp_path, replacement)
    clear_installer_handoff(tmp_path, expected=handoff)
    assert read_installer_handoff(tmp_path) == replacement
    clear_installer_handoff(tmp_path)
    clear_installer_handoff(tmp_path)
    assert read_installer_handoff(tmp_path) is None


def test_utf8_bom_and_ordered_deduplication(tmp_path):
    payload = {'schemaVersion': 1, 'engines': ['bge', 'sdcpp', 'bge']}
    (tmp_path / HANDOFF_FILENAME).write_text(json.dumps(payload) + '\r\n', encoding='utf-8-sig')
    assert read_installer_handoff(tmp_path) == InstallerHandoff(('bge', 'sdcpp'), 'auto', None)


@pytest.mark.parametrize('change', [
    {'schemaVersion': True}, {'schemaVersion': 1.0}, {'schemaVersion': 2}, {'engines': []},
    {'engines': 'sdcpp'}, {'engines': ['bge', 'unknown']}, {'engines': [{}]},
    {'sdcppVariant': 'cpu'}, {'sdcppVariant': None}, {'storageDir': r'\\host\share'},
    {'storageDir': 'relative'}, {'storageDir': 123}, {'storageDir': ''},
    {'downloadConsent': True}, {'licenseKeys': []}, {'source': 'https://example.invalid'},
])
def test_handoff_ignores_invalid_values_and_unknown_fields(tmp_path, change):
    data = {'schemaVersion': 1, 'engines': ['sdcpp'], **change}
    (tmp_path / HANDOFF_FILENAME).write_text(json.dumps(data), encoding='utf-8')
    assert read_installer_handoff(tmp_path) is None


@pytest.mark.parametrize('raw', [
    b'\xff', b'{', b'null', b'[]', b'[' * 2000 + b']' * 2000,
    b'{"schemaVersion":1,"engines":["bge"],"engines":["sdcpp"]}',
    b'{"schemaVersion":1,"engines":["sdcpp"]}'.ljust(8193),
])
def test_corrupt_duplicate_or_oversized_payload_never_blocks_startup(tmp_path, raw):
    path = tmp_path / HANDOFF_FILENAME
    path.write_bytes(raw)
    assert read_installer_handoff(tmp_path) is None
    assert path.read_bytes() == raw


def test_bad_write_does_not_replace_an_earlier_selection(tmp_path):
    good = InstallerHandoff(('sdcpp',), 'vulkan', None)
    write_installer_handoff(tmp_path, good)
    for invalid in (InstallerHandoff((), 'auto', None), InstallerHandoff(('sdcpp',), 'cpu', None),
                    InstallerHandoff(('bge',), 'auto', 'relative')):
        with pytest.raises(ValueError):
            write_installer_handoff(tmp_path, invalid)
        assert read_installer_handoff(tmp_path) == good
