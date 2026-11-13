"""Snapshot reference code without running it or modifying its Git state."""

import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import subprocess

REPOSITORY = Path(__file__).resolve().parents[1]
CODE_ROOTS = ("src", "server", "setup", "scripts", "desktop-companion/src",
              "desktop-companion/scripts", "vision-monitor/src", "vision-monitor/server", "docker")
RETIRED = {"server/index.js", "src/bootstrap.js", "src/main.js", "src/settings/apiClient.js",
           "desktop-companion/src/main/staticServer.js", "vision-monitor/server/server.js",
           "vision-monitor/server/companionWsClient.js", "docker/healthcheck.js"}


def destination(relative):
    name = re.sub(r"(?<!^)(?=[A-Z])", "_", Path(relative).stem).lower()
    if relative in RETIRED or "/preload/" in relative or "legacy-vrm/" in relative:
        return "retired platform infrastructure", "native commands/events and Qt UI", "retired by plan"
    if "/tests/" in relative or relative.endswith("_test.py"):
        return "regression reference", f"tests/test_{name.replace('.test', '')}.py", "pending scenario port"
    if relative.endswith(".py"):
        return "existing Python reference", f"src/amika/memory/embedding/{Path(relative).name}", "pending audit/reuse"
    if "providers/" in relative:
        feature = "providers"
    elif "settings/" in relative:
        feature = "settings" if relative.startswith("server/") else "ui"
    elif relative.startswith(("setup/", "scripts/")):
        feature = "setup" if relative.startswith("setup/") else "diagnostics"
    elif "selfie/" in relative:
        feature = "pap"
    elif relative.startswith("desktop-companion/"):
        feature = "desktop"
    elif "memory" in relative.lower() or "embedding" in relative.lower():
        feature = "memory"
    elif "vision" in relative.lower():
        feature = "vision"
    elif relative.startswith("src/") and any(s in name for s in
            ("motion", "tracking", "live2d", "emotion", "expression", "comic", "tuning", "model")):
        feature = "avatar"
    elif any(s in name for s in ("audio", "speech", "tts", "stt", "voice")):
        feature = "audio"
    else:
        feature = "conversation"
    return "Python port", f"src/amika/{feature}/{name}.py", "pending"


def snapshot(reference):
    files = []
    for directory in CODE_ROOTS:
        for path in (reference / directory).rglob("*"):
            if path.suffix not in {".js", ".cjs", ".py"} or not path.is_file():
                continue
            relative = path.relative_to(reference).as_posix()
            files.append({"source": relative, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    for directory in ("config", "workflows", "public/animationBanks", "src/i18n"):
        for path in (reference / directory).rglob("*"):
            if path.suffix not in {".json", ".svg"} or not path.is_file():
                continue
            files.append({"source": path.relative_to(reference).as_posix(),
                          "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "data": True})
    command = ["git", "--no-optional-locks", "-C", str(reference)]
    head = subprocess.run(command + ["rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    status = subprocess.run(command + ["status", "--porcelain=v1"], capture_output=True,
                            text=True, check=True)
    return {"head": head.stdout.strip(), "git_status": status.stdout,
            "files": sorted(files, key=lambda item: item["source"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", required=True, type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    reference = args.reference.resolve()
    if reference == REPOSITORY or reference.is_relative_to(REPOSITORY):
        parser.error("Select the separate read-only reference repository.")
    current = snapshot(reference)
    baseline = REPOSITORY / ".local/reference-baseline.json"
    if args.verify:
        matched = current == json.loads(baseline.read_text(encoding="utf-8"))
        print(json.dumps({"reference_unchanged": matched, "files": len(current["files"])}))
        return 0 if matched else 1
    if baseline.exists():
        parser.error("Baseline already exists. Use --verify; do not overwrite evidence.")
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    with (REPOSITORY / "docs/parity.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("reference_module", "disposition", "planned_python_destination", "state", "reference_sha256"))
        for item in current["files"]:
            if item.get("data"):
                values = ("reusable data; distribution audit required", "assets/manifest.json", "not imported")
            else:
                values = destination(item["source"])
            writer.writerow((item["source"], *values, item["sha256"]))
    print(json.dumps({"files": len(current["files"]), "head": current["head"],
                      "manifest": "docs/parity.csv", "all_destinations": "planned; not claims of parity"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
