"""Unit tests for scripts/check_privacy.py."""

import importlib.util
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_check_privacy():
    spec = importlib.util.spec_from_file_location("check_privacy", REPO_ROOT / "scripts/check_privacy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_scan_privacy_text_counts_only_and_respects_doc_placeholders():
    mod = _load_check_privacy()
    doc = (
        "Example path: C:\\Users\\Example User\\AppData\\Local\\Amika\n"
        "Template: C:\\path\\to\\model.json and X:\\path\\to\\out.png\n"
        "Toolchain: C:/msys64/ucrt64/bin and C:\\Windows\\System32\n"
    )
    assert mod.scan_privacy_text(doc, filename="docs/guide.md", identities=["AliceDev"]) == {}
    assert mod.scan_privacy_text("root = r'C:\\Windows'", filename="src/app.py", identities=["AliceDev"]) == {}

    leak = (
        "user=C:\\Users\\AliceDev\\secret.txt\n"
        "mail=alice@example.org\n"
        "token=" + "sk-proj-" + "1234567890abcdef123456\n"
        'api_key = "' + "123456789012345678901234" + '"\n'
    )
    counts = mod.scan_privacy_text(leak, filename="src/app.py", identities=["AliceDev"])
    assert counts["windowsAbsolute"] == 1
    assert counts["userProfile"] == 1
    assert counts["email"] == 1
    assert counts["apiKey"] == 1
    assert counts["credentialLiteral"] == 1
    assert counts["machineIdentity"] == 1


def test_scan_privacy_scoping_for_notices_and_tests_still_catches_real_leaks():
    mod = _load_check_privacy()
    notice = "Upstream author <author@upstream.org>\n-LIBPATH:C:/zlib-1.3.1/lib\n"
    assert mod.scan_privacy_text(notice, filename="packaging/notices/zlib.txt", identities=["AliceDev"]) == {}
    notice_leak = notice + "C:\\Users\\AliceDev\\private.txt\n"
    assert mod.scan_privacy_text(notice_leak, filename="packaging/notices/zlib.txt", identities=["AliceDev"]) == {
        "userProfile": 1,
        "machineIdentity": 1,
    }

    test_src = 'p = "C:\\\\Users\\\\Bob\\\\file.txt"\ne = "bob@example.com"\ns = {"apiKey": "fake-private-fixture"}\n'
    assert mod.scan_privacy_text(test_src, filename="tests/test_sample.py", identities=["AliceDev"]) == {}
    test_leak = (
        test_src
        + 'host = "AliceDev"\ntoken = "' + "ghp_" + '1234567890abcdefghij1234"\n'
        + 'api_key = "' + "RealSecretValue1234567890" + '"\n'
    )
    assert mod.scan_privacy_text(test_leak, filename="tests/test_sample.py", identities=["AliceDev"]) == {
        "machineIdentity": 1,
        "apiKey": 1,
        "credentialLiteral": 1,
    }


def test_decode_text_handles_utf8_utf16_and_binary():
    mod = _load_check_privacy()
    assert mod.decode_text("hello".encode("utf-8")) == "hello"
    assert mod.decode_text(b"\xff\xfe" + "hello".encode("utf-16-le")) == "hello"
    assert mod.decode_text(b"\xfe\xff" + "hello".encode("utf-16-be")) == "hello"
    assert mod.decode_text(b"\x00\x01\x02\x03") is None
    assert mod.decode_text(b"\xff\xfe\xff") is None


def test_check_privacy_on_archive_directory_without_git(tmp_path):
    mod = _load_check_privacy()
    (tmp_path / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    (tmp_path / "clean.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "binary.bin").write_bytes(b"\x00\x01\x02")
    (tmp_path / "ignored.txt").write_text("C:\\Users\\RealName\\leak.txt\n", encoding="utf-8")
    (tmp_path / "leak.txt").write_text("contact bob@example.com\n", encoding="utf-8")

    result = mod.check_privacy(tmp_path, identities=["RealName"])
    assert result["binary_files"] == 1
    assert [f["file"] for f in result["findings"]] == ["leak.txt"]
    assert result["findings"][0]["counts"] == {"email": 1}
