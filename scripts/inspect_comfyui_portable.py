"""Inventory the pinned portable ComfyUI release without launching its runtime."""

import argparse
from contextlib import ExitStack
from email.parser import BytesParser
import json
import os
from pathlib import Path, PurePosixPath

from packaging.utils import canonicalize_name
from packaging.version import Version
import pefile

from amika.setup.engine_archive import MAX_CENTRAL_BYTES, parse_seven_listing
from amika.setup.engine_manifest import load_default_manifest
from amika.setup.engine_process import ProcessCommand, run_owned_command
from amika.setup.engine_store import file_record, pin_mutable, scan_tree


MAX_METADATA_BYTES = 64 * 1024**2
_EXECUTABLE = PurePosixPath("python_embeded/python.exe")


def _pinned_inputs(archive, extractor, pins, components):
    records = {}
    for component_id, path in (("comfyui-portable", archive), ("7zip-extractor", extractor)):
        component, = (item for item in components if item.id == component_id)
        observed = file_record(path, pins=pins)
        if observed != {"size_bytes": component.size_bytes, "sha256": component.sha256}:
            raise ValueError(f"Catalog pin mismatch for {component_id}.")
        records[component_id] = {**observed, "url": component.url, "version": component.version}
    return records


def _selected_members(members):
    files = {PurePosixPath(name): size for name, directory, size in members if not directory}
    executable, = (path for path in files if path.parts[-2:] == _EXECUTABLE.parts)
    portable = executable.parent.parent
    site = executable.parent / "Lib/site-packages"
    app = portable / "ComfyUI"
    required = (executable, app / "main.py", app / "requirements.txt", app / "LICENSE")
    if any(path not in files for path in required):
        raise ValueError("Portable distribution is missing required interpreter or source metadata.")
    metadata = tuple(path for path in files if path.parent.parent == site
                     and path.parent.suffix == ".dist-info" and path.name == "METADATA")
    if not metadata:
        raise ValueError("Portable distribution contains no bundled package metadata.")
    companions = tuple(path.with_name(name) for path in metadata for name in ("WHEEL", "RECORD")
                       if path.with_name(name) in files)
    selected = {path.as_posix(): files[path] for path in (*required, *metadata, *companions)}
    if sum(selected.values()) > MAX_METADATA_BYTES:
        raise ValueError("Selected metadata exceeds the inspection budget.")
    return executable, required[1:], metadata, selected, files


def _python_identity(path, executable, members):
    with pefile.PE(str(path), fast_load=True) as binary:
        binary.parse_data_directories([pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        if binary.FILE_HEADER.Machine != 0x8664 or binary.OPTIONAL_HEADER.Magic != 0x20B:
            raise ValueError("The embedded interpreter is not a PE32+ x64 executable.")
        product_versions = {table.entries[b"ProductVersion"].decode("ascii")
                            for group in binary.FileInfo for info in group
                            if info.Key == b"StringFileInfo" for table in info.StringTable
                            if b"ProductVersion" in table.entries}
    version_text, = product_versions
    version = Version(version_text)
    major, minor, _ = version.release
    abi = f"{major}{minor}"
    dll = executable.with_name(f"python{abi}.dll")
    path_config = executable.with_name(f"python{abi}._pth")
    if major != 3 or dll not in members or path_config not in members:
        raise ValueError("The embedded Python version disagrees with its DLL or path configuration.")
    return {"version": str(version), "abi": f"cp{abi}", "architecture": "x64",
            "executable": executable.as_posix(), "abi_dll": dll.as_posix(),
            "path_configuration": path_config.as_posix()}


def _distributions(root, metadata, records):
    result = {}
    for path in sorted(metadata):
        raw = (root / path).read_bytes()
        message = BytesParser().parsebytes(raw, headersonly=True)
        name, = message.get_all("Name", [])
        version, = message.get_all("Version", [])
        normalized = canonicalize_name(name, validate=True)
        if normalized in result:
            raise ValueError(f"Duplicate embedded distribution {normalized}.")
        wheel_path = path.with_name("WHEEL")
        entry = {"name": name, "version": str(Version(version)),
                 "requires_python": message.get("Requires-Python"),
                 "requires_dist": message.get_all("Requires-Dist", []),
                 "provides_extra": message.get_all("Provides-Extra", []),
                 "metadata": {"path": path.as_posix(), **records[path.as_posix()]}}
        if wheel_path.as_posix() in records:
            wheel = BytesParser().parsebytes((root / wheel_path).read_bytes(), headersonly=True)
            entry["wheel"] = {"path": wheel_path.as_posix(), **records[wheel_path.as_posix()],
                              "tags": wheel.get_all("Tag", [])}
        record_path = path.with_name("RECORD").as_posix()
        if record_path in records:
            entry["record"] = {"path": record_path, **records[record_path]}
        result[normalized] = entry
    return result


def inspect(archive, extractor, work, components):
    work.mkdir()
    selected_root = work / "selected"
    selected_root.mkdir()
    windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    environment = {"SystemRoot": str(windows), "WINDIR": str(windows),
                   "PATH": str(windows / "System32"), "TEMP": str(work), "TMP": str(work)}

    def run(arguments, *, timeout, output_limit):
        command = ProcessCommand(extractor, arguments, work, environment)
        result = run_owned_command(command, timeout_seconds=timeout, max_output_bytes=output_limit)
        if result.exit_code:
            raise RuntimeError(f"7-Zip {arguments[0]} failed with exit code {result.exit_code}.")
        return result.stdout

    with ExitStack() as pins:
        pins.enter_context(pin_mutable(archive.parent))
        if extractor.parent != archive.parent:
            pins.enter_context(pin_mutable(extractor.parent))
        inputs = _pinned_inputs(archive, extractor, pins, components)
        listing = run(("l", "-slt", "-sccUTF-8", str(archive)),
                      timeout=60, output_limit=MAX_CENTRAL_BYTES)
        members = parse_seven_listing(listing.decode("utf-8", errors="strict"))
        executable, source, metadata, selected, files = _selected_members(members)
        paths = work / "selected.txt"
        paths.write_text("\n".join(sorted(selected)) + "\n", encoding="utf-8")
        run(("x", "-y", "-aos", "-spd", "-scsUTF-8", f"-o{selected_root}", str(archive), f"@{paths}"),
            timeout=900, output_limit=1024**2)
    records = scan_tree(selected_root)["files"]
    if {name: record["size_bytes"] for name, record in records.items()} != selected:
        raise ValueError("Selected 7-Zip output differs from the admitted member list.")
    interpreter = _python_identity(selected_root / executable, executable, files)
    interpreter["executable_record"] = records[executable.as_posix()]
    return {"inputs": inputs, "archive_members": len(members), "archive_files": len(files),
            "archive_expanded_bytes": sum(files.values()),
            "python": interpreter,
            "bundled_distributions": _distributions(selected_root, metadata, records),
            "comfyui_source": {path.as_posix(): records[path.as_posix()] for path in source}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--extractor", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    arguments = parser.parse_args()
    work = arguments.work_dir.resolve()
    report = inspect(arguments.archive.resolve(strict=True), arguments.extractor.resolve(strict=True),
                     work, load_default_manifest().components)
    location = work / "report.json"
    with location.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, sort_keys=True)
    print(location)


if __name__ == "__main__":
    main()
