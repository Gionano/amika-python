from pathlib import Path, PurePosixPath
import sys

import pytest


pytest.importorskip("pefile")

from scripts.inspect_comfyui_portable import _python_identity, _selected_members  # noqa: E402


@pytest.mark.skipif(sys.platform != "win32", reason="The development interpreter must be a PE.")
def test_python_version_uses_pe_product_version_string():
    exe = PurePosixPath("Portable/python_embeded/python.exe")
    abi = f"{sys.version_info.major}{sys.version_info.minor}"
    members = {exe.with_name(f"python{abi}.dll"), exe.with_name(f"python{abi}._pth")}

    result = _python_identity(Path(sys._base_executable), exe, members)

    assert result["version"] == ".".join(map(str, sys.version_info[:3]))
    assert result["architecture"] == "x64" and result["abi"] == f"cp{abi}"


def test_inventory_selects_package_metadata_and_leaves_runtime_payload_in_archive():
    package = "Portable/python_embeded/Lib/site-packages/demo-1.2.dist-info"
    wanted = ("Portable/python_embeded/python.exe", "Portable/ComfyUI/main.py",
              "Portable/ComfyUI/requirements.txt", "Portable/ComfyUI/LICENSE",
              f"{package}/METADATA", f"{package}/WHEEL", f"{package}/RECORD")
    other = "Portable/python_embeded/Lib/site-packages/torch/lib/torch_cuda.dll"
    members = [(name, False, 1) for name in (*wanted, other)]

    _, _, metadata, selected, files = _selected_members(members)

    assert set(selected) == set(wanted)
    assert metadata == (PurePosixPath(f"{package}/METADATA"),)
    assert PurePosixPath(other) in files
