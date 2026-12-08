"""Stage the repaired Windows PyAV wheel and check its actual FFmpeg libraries."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile


FFMPEG_COMMIT = "894da5ca7d742e4429ffb2af534fcda0103ef593"
FFMPEG_ARCHIVE_SHA256 = "9dad3557314f1b7923b61aff15e30079e964c3b41276bbd43dd8bb15b8028b5f"
NOTICE_FILES = ("COPYING.LGPLv2.1", "LICENSE.md")
WHEEL_NAME = "av-16.1.0-cp311-cp311-win_amd64.whl"
WINPTHREAD_COMMIT = "4564ee4b5063097bf747af3a3f8270a28adff820"
WINPTHREAD_DLL_SHA256 = "76cc52adfcdb8c800813b2ae8da42a908934eb1ee54ce8e9744fc8d703c76ee1"
WINPTHREAD_LICENSE_SHA256 = "63263614cdd29f2f93cba85e992f041b31f9fc7b4033692f31269489a8a1b177"

PROBE = """
import json
import os
from pathlib import Path
import shlex

import av
from av._core import library_meta

if not Path(av.__file__).resolve().is_relative_to(Path(os.environ['PYTHONPATH'])):
    raise SystemExit('PyAV resolved outside the selected wheel')
if av.__version__ != '16.1.0' or av.ffmpeg_version_info != '8.0.1':
    raise SystemExit('Unexpected PyAV or FFmpeg version')
required_flags = {'--enable-shared', '--disable-static', '--disable-gpl', '--disable-nonfree',
                  '--disable-libx264', '--disable-libx265', '--disable-encoders'}
for library in library_meta.values():
    if 'LGPL version 2.1' not in library['license']:
        raise SystemExit('Unexpected FFmpeg license')
    if required_flags - set(shlex.split(library['configuration'])):
        raise SystemExit('Unexpected FFmpeg configuration')
if {'libx264', 'libx264rgb', 'libx265'} & av.codecs_available:
    raise SystemExit('Unexpected external encoder')
if {'mp3', 'wav', 'ogg'} - av.formats_available:
    raise SystemExit('Required audio demuxer is missing')
for codec in ('mp3', 'opus', 'pcm_s16le'):
    if not av.Codec(codec, 'r').is_decoder:
        raise SystemExit('Required decoder is missing')
print(json.dumps({'pyav_version': av.__version__, 'ffmpeg_version': av.ffmpeg_version_info,
                  'libraries': library_meta}))
"""


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stage(wheel, source, winpthread_license, output):
    if wheel.name != WHEEL_NAME:
        raise ValueError(f"Expected {WHEEL_NAME}")
    if sha256(source) != FFMPEG_ARCHIVE_SHA256:
        raise ValueError("FFmpeg source archive does not match the pinned commit archive")
    if sha256(winpthread_license) != WINPTHREAD_LICENSE_SHA256:
        raise ValueError("winpthreads notice does not match the pinned MSYS2 package")
    output.mkdir(parents=True, exist_ok=False)
    temp = output / "tmp"
    temp.mkdir()
    site = output / "site"
    notices = output / "notices"
    env = dict(os.environ, PYTHONPATH=str(site), TEMP=str(temp), TMP=str(temp),
               UV_CACHE_DIR=str(output / "uv-cache"))
    env.pop("PYTHONHOME", None)
    subprocess.run(["uv", "pip", "install", "--python", sys.executable, "--target", str(site),
                    "--no-index", "--no-deps", str(wheel)], env=env, check=True)
    system = Path(os.environ["SystemRoot"])
    env["PATH"] = os.pathsep.join((str(system / "System32"), str(system)))
    report = json.loads(subprocess.check_output([sys.executable, "-B", "-s", "-c", PROBE], env=env))
    dll_hashes = {path.name: sha256(path) for path in sorted((site / "av.libs").glob("*.dll"))}
    runtime = {name: digest for name, digest in dll_hashes.items() if name.startswith("libwinpthread-")}
    if list(runtime.values()) != [WINPTHREAD_DLL_SHA256]:
        raise ValueError("winpthreads DLL does not match the pinned MSYS2 package")
    notices.mkdir()
    with tarfile.open(source, "r:gz") as archive:
        for name in NOTICE_FILES:
            with archive.extractfile(f"FFmpeg-{FFMPEG_COMMIT}/{name}") as stream:
                (notices / name).write_bytes(stream.read())
    (notices / "winpthreads-COPYING.txt").write_bytes(winpthread_license.read_bytes())
    report.update(ffmpeg_commit=FFMPEG_COMMIT, ffmpeg_source_sha256=FFMPEG_ARCHIVE_SHA256,
                  winpthread_commit=WINPTHREAD_COMMIT, winpthread_package="14.0.0.r426.g4564ee4b5-1",
                  wheel_sha256=sha256(wheel), dll_sha256=dll_hashes, extension_sha256={
                  path.relative_to(site).as_posix(): sha256(path)
                  for path in sorted((site / "av").rglob("*.pyd"))})
    (notices / "BUILD.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("ffmpeg_source", type=Path, help="Pinned GitHub commit .tar.gz used for compilation")
    parser.add_argument("output", type=Path, help="New directory inside repository .local")
    parser.add_argument("--winpthread-license", required=True, type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    local = (Path(__file__).resolve().parents[1] / ".local").resolve()
    if local not in output.parents:
        parser.error("Choose a new output directory inside repository .local")
    stage(args.wheel.resolve(strict=True), args.ffmpeg_source.resolve(strict=True),
          args.winpthread_license.resolve(strict=True), output)


if __name__ == "__main__":
    main()
