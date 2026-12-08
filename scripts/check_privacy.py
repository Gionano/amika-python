"""Scan committable repository files for accidental personal paths, identities, or credentials."""

import argparse
import getpass
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile


REPO_ROOT = Path(__file__).resolve().parents[1]
_GENERIC_FOLDERS = frozenset({"desktop", "documents", "downloads", "projects", "repos", "workspace"})
_SYSTEM_PATHS = (
    (re.compile(r'c:[\\/]+windows(?=[\\/\s"\'`<>]|$)', re.I), "<windows-root>"),
)
_PLACEHOLDERS = (
    (re.compile(r'c:[\\/]+users[\\/]+(?:example user|private owner)(?=[\\/\s"\'`<>]|$)', re.I), "<placeholder>"),
    (re.compile(r"c:[\\/]+path[\\/]+to[\\/]+", re.I), "<placeholder>/"),
    (re.compile(r"x:[\\/]+path[\\/]+to[\\/]+", re.I), "<placeholder>/"),
    (re.compile(r'c:[\\/]+msys64(?=[\\/\s"\'`<>]|$)', re.I), "<msys64>"),
)
_TEST_DUMMY_EMAIL = re.compile(
    r"\b[a-z0-9._%+-]+@(?:[a-z0-9.-]+\.(?:invalid|test)|example\.(?:com|org|net)|test\.local|upstream\.org)\b",
    re.I,
)
_TEST_FIXTURE_CREDENTIAL = re.compile(
    r'(["\'])(?:[a-z]+-)+(?:fixture|fixture-secret|provider-key|explicit-origin)\1'
)
_PATTERNS = {
    "windowsAbsolute": re.compile(r"(?<![a-z0-9_-])[a-z]:[\\/]", re.I),
    "userProfile": re.compile(r"[\\/]users[\\/]", re.I),
    "email": re.compile(r"\b[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}\b", re.I),
    "apiKey": re.compile(
        r"\b(?:sk-(?:proj-|svcacct-)?[a-z0-9_-]{16,}|gsk_[a-z0-9]{16,}|AIza[a-z0-9_-]{20,}"
        r"|gh[pousr]_[a-z0-9]{20,}|github_pat_[a-z0-9_]{20,}|(?:AKIA|ASIA)[a-z0-9]{16}"
        r"|hf_[a-z0-9]{20,}|xox[baprs]-[a-z0-9-]{20,})\b",
        re.I,
    ),
    "credentialLiteral": re.compile(
        r'\b(?:api[_-]?key|access[_-]?token|client[_-]?secret|authorization)["\']?\s*[:=]\s*["\']'
        r'(?:bearer\s+)?[a-z0-9_+./=-]{20,}["\']',
        re.I,
    ),
}


def runtime_identities(repo_root: Path = REPO_ROOT) -> list[str]:
    home = Path.home()
    try:
        rel_parts = Path(repo_root).resolve().relative_to(home.resolve()).parts
    except ValueError:
        rel_parts = ()
    profile_folders = [
        part for part in rel_parts
        if " " in part and part.casefold() not in _GENERIC_FOLDERS
    ]
    package_name = ""
    pyproject = Path(repo_root) / "pyproject.toml"
    if pyproject.is_file():
        match = re.search(r'(?m)^name\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8", errors="ignore"))
        if match:
            package_name = match.group(1)
    candidates = [getpass.getuser(), socket.gethostname(), home.name, *profile_folders]
    seen = set()
    result = []
    for value in candidates:
        if value and value != package_name and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def redact_doc_placeholders(source: str, filename: str) -> str:
    if not re.search(r"\.(?:md|rst|txt)$", filename, re.I):
        return source
    for pattern, replacement in _PLACEHOLDERS:
        source = pattern.sub(replacement, source)
    return source


def scan_privacy_text(source: str, *, filename: str = "", identities: list[str] | None = None) -> dict[str, int]:
    """Return counts only: matched values must never reach diagnostics."""
    norm = filename.replace("\\", "/")
    for pattern, replacement in _SYSTEM_PATHS:
        source = pattern.sub(replacement, source)
    source = redact_doc_placeholders(source, norm)
    patterns = dict(_PATTERNS)
    if norm.startswith("packaging/notices/"):
        patterns.pop("email", None)
        patterns.pop("windowsAbsolute", None)
    elif norm.startswith("tests/"):
        source = _TEST_DUMMY_EMAIL.sub("<test-email>", source)
        source = _TEST_FIXTURE_CREDENTIAL.sub('"<fixture>"', source)
        patterns.pop("windowsAbsolute", None)
        patterns.pop("userProfile", None)
    if identities is None:
        identities = runtime_identities()
    if identities:
        patterns["machineIdentity"] = re.compile("|".join(re.escape(item) for item in identities), re.I)
    counts = {}
    for name, pattern in patterns.items():
        found = sum(1 for _ in pattern.finditer(source))
        if found:
            counts[name] = found
    return counts


def decode_text(raw: bytes) -> str | None:
    if raw.startswith(b"\xff\xfe"):
        try:
            return raw[2:].decode("utf-16-le")
        except UnicodeDecodeError:
            return None
    if raw.startswith(b"\xfe\xff"):
        if (len(raw) - 2) % 2 != 0:
            return None
        try:
            return raw[2:].decode("utf-16-be")
        except UnicodeDecodeError:
            return None
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def committable_files(repo_root: Path = REPO_ROOT) -> list[str]:
    repo_root = Path(repo_root).resolve()
    metadata_root = None
    try:
        git_args = []
        if not (repo_root / ".git").exists():
            metadata_root = Path(tempfile.mkdtemp(prefix="amika-file-index-"))
            subprocess.run(["git", "init", "--quiet", "--template=", str(metadata_root)],
                           check=True, capture_output=True)
            git_args = [f"--git-dir={metadata_root / '.git'}", f"--work-tree={repo_root}"]
        completed = subprocess.run(
            ["git", *git_args, "ls-files", "-c", "-o", "--exclude-standard", "-z"],
            cwd=repo_root, check=True, capture_output=True,
        )
        listed = [item for item in completed.stdout.decode("utf-8").split("\x00") if item]
        return sorted(set(listed))
    finally:
        if metadata_root is not None:
            shutil.rmtree(metadata_root, ignore_errors=True)


def check_privacy(repo_root: Path = REPO_ROOT, *, identities: list[str] | None = None) -> dict:
    repo_root = Path(repo_root).resolve()
    files = committable_files(repo_root)
    if identities is None:
        identities = runtime_identities(repo_root)
    findings = []
    text_files = 0
    binary_files = 0
    for rel in files:
        path = repo_root / rel
        if not path.is_file():
            continue
        source = decode_text(path.read_bytes())
        if source is None:
            binary_files += 1
            continue
        text_files += 1
        counts = scan_privacy_text(source, filename=rel, identities=identities)
        if counts:
            findings.append({"file": rel, "counts": counts})
    return {"files": len(files), "text_files": text_files,
            "binary_files": binary_files, "findings": findings}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository or archive root to scan")
    args = parser.parse_args(argv)
    try:
        result = check_privacy(args.root)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        print("Privacy scan failed to enumerate or read committable files.", file=os.sys.stderr)
        return 1
    for finding in result["findings"]:
        print(json.dumps(finding))
    print(json.dumps({
        "files": result["files"], "text_files": result["text_files"],
        "binary_files": result["binary_files"], "failing_files": len(result["findings"]),
    }))
    return 1 if result["findings"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
