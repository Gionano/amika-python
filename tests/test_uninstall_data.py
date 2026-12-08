import os
import stat
import subprocess
import sys

import pytest

from amika.__main__ import main
from amika.core.paths import AppPaths, PROTOTYPE_DATA_DIRECTORY
from amika.desktop import uninstall_data


def test_removal_command_is_frozen_only_and_accepts_no_path(monkeypatch):
    requests = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(uninstall_data, "remove_current_user_data", lambda: requests.append(True))
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    with pytest.raises(SystemExit) as source:
        main(["--remove-prototype-data"])
    assert source.value.code == 2
    monkeypatch.setattr(sys, "frozen", True)
    with pytest.raises(SystemExit) as unrelated:
        main(["--remove-prototype-data", "--data-dir", "elsewhere"])
    assert unrelated.value.code == 2
    assert requests == []
    assert main(["--remove-prototype-data"]) == 0
    assert requests == [True]


@pytest.mark.skipif(os.name != "nt", reason="Windows handle-based deletion")
def test_removes_only_prototype_tree_including_links_and_read_only_files(tmp_path):
    data = tmp_path / PROTOTYPE_DATA_DIRECTORY
    data.mkdir()
    external = tmp_path / "Amika"
    external.mkdir()
    reference = external / "settings.json"
    reference.write_bytes(b"outside the prototype")
    os.link(reference, data / "hard-link.json")
    reference.chmod(stat.S_IREAD)
    readonly = data / "read-only.json"
    readonly.write_bytes(b"prototype")
    readonly.chmod(stat.S_IREAD)
    subtree = data / "outputs"
    subtree.mkdir()
    for number in range(32):
        (subtree / str(number)).write_bytes(b"generated")
    subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(data / "junction"), str(external)],
                   check=True, capture_output=True)
    uninstall_data._remove_prototype_data(tmp_path)
    assert not data.exists()
    assert reference.read_bytes() == b"outside the prototype"
    assert reference.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
    uninstall_data._remove_prototype_data(tmp_path)


@pytest.mark.skipif(os.name != "nt", reason="Windows known folders")
def test_cleanup_uses_windows_known_folder_instead_of_environment(tmp_path, monkeypatch):
    known = uninstall_data._local_appdata()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert known != tmp_path
    assert uninstall_data._local_appdata() == known


@pytest.mark.skipif(os.name != "nt", reason="Windows reparse points")
def test_redirected_product_data_does_not_move_the_prototype_directory(tmp_path, monkeypatch):
    target = tmp_path / "elsewhere" / "data"
    target.mkdir(parents=True)
    product = tmp_path / "Amika"
    subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(product), str(target)],
                   check=True, capture_output=True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    try:
        assert AppPaths.for_current_user().root == target
        assert AppPaths.for_current_user(prototype=True).root == tmp_path / PROTOTYPE_DATA_DIRECTORY
    finally:
        product.rmdir()


@pytest.mark.skipif(os.name != "nt", reason="Windows reparse points")
@pytest.mark.parametrize("redirected", ["root", "ancestor"])
def test_refuses_to_follow_a_redirected_data_root_or_ancestor(tmp_path, redirected):
    external = tmp_path / "elsewhere"
    target = external / PROTOTYPE_DATA_DIRECTORY
    target.mkdir(parents=True)
    marker = target / "settings.json"
    marker.write_bytes(b"keep")
    if redirected == "root":
        local = tmp_path / "Local"
        local.mkdir()
        source = local / PROTOTYPE_DATA_DIRECTORY
    else:
        local = source = tmp_path / "Local"
        target = external
    subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(source), str(target)],
                   check=True, capture_output=True)
    try:
        with pytest.raises(OSError, match="redirected"):
            uninstall_data._remove_prototype_data(local)
        assert marker.read_bytes() == b"keep"
        assert source.exists()
    finally:
        source.rmdir()


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_locked_file_preserves_remaining_data_for_retry(tmp_path):
    data = tmp_path / PROTOTYPE_DATA_DIRECTORY
    data.mkdir()
    settings = data / "settings.json"
    settings.write_bytes(b"keep")
    with settings.open("rb"):
        with pytest.raises(OSError):
            uninstall_data._remove_prototype_data(tmp_path)
        assert settings.read_bytes() == b"keep"
    uninstall_data._remove_prototype_data(tmp_path)
    assert not data.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows process markers")
def test_active_launcher_blocks_data_removal(tmp_path, monkeypatch):
    gate_name = "Local\\Amika.UninstallTest." + tmp_path.name
    monkeypatch.setattr(uninstall_data, "_RUNNING", gate_name)
    monkeypatch.setattr(uninstall_data, "_UNINSTALL_LOCK", gate_name + ".Lock")
    monkeypatch.setattr(uninstall_data, "_local_appdata", lambda: tmp_path)
    data = tmp_path / PROTOTYPE_DATA_DIRECTORY
    data.mkdir()
    program = (
        "import sys; from amika.desktop import uninstall_data as u; "
        "u._RUNNING = sys.argv[1]; u._UNINSTALL_LOCK = u._RUNNING + '.Lock'; "
        "u.hold_launcher_marker(); print('ready', flush=True); sys.stdin.read()"
    )
    with subprocess.Popen([sys.executable, "-B", "-c", program, gate_name], text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            assert child.stdout.readline() == "ready\n"
            with pytest.raises(OSError, match="Close Amika"):
                uninstall_data.remove_current_user_data()
            assert data.is_dir()
        finally:
            child.stdin.close()
            child.wait(timeout=10)
    uninstall_data.remove_current_user_data()
    assert not data.exists()
