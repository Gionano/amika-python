# Native staged voice playback

Native chat can synthesize admitted reply sentences through the saved TTS slot.
The chat **Voice** checkbox defaults off. Opening chat constructs no audio device
and makes no TTS request; an explicit Voice-enabled Send starts synthesis.
Turning Voice off cancels current voice work and latches mute for that turn while
the text reply continues. Re-enabling Voice applies to the next turn.

The separate **Automatic conversation** checkbox also defaults off. Enabling
both controls permits private reflection and unsolicited spoken follow-ups.
Voice opt-in is independent of microphone permission; it does not verify that a
physical output device will succeed. Automatic speech uses the same scheduler,
PCM admission and native cleanup rules as a typed reply. See
[native reflection](native-reflection.md).

The separate **Microphone** checkbox also defaults off. It permits explicit
**Hold to talk** input through the saved STT slot; enabling Microphone alone
does not start listening. The default-off **Hands-free** control permits bounded
native VAD listening with that opt-in. An admitted transcript becomes an ordinary staged user turn and uses
voice output only when Voice is enabled. PTT can cancel automatic speech, but
capture waits for the cancelled playback's native cleanup. See
[native input](native-input.md) and [native hearing](native-hearing.md).

Hands-free interruption applies to actual automatic voice with the configured
DMO AEC flag and sustained above-threshold microphone samples. It cancels that
playback without acknowledging it, then waits for native capture and old
playback/provider cleanup before STT. Ordinary replies and stale, blocked or
muted observations drop the pending segment. The configuration flag does not
prove physical echo rejection.

## Ownership and acknowledgment

`conversation/speech.py` preserves turn, generation, reply part, stage, speech
and segment identity. It sends the sentence's native emotion and optional
provider speech emotion, and advances the global sentence index by actual spoken
sentence count. The scheduler waits for the Qt playback result of one sentence
before starting the next synthesis request. A bounded worker queue lets the conversation
generator continue independently, so playback time does not consume the LLM's
stream deadlines. Early surface voice can play while deeper text streams. Turn
completion still waits for the speech scheduler and native playback cleanup.

`audio/decode.py` uses PyAV on a worker thread. MP3, WAV and Opus in an Ogg
container resample to 24 kHz mono PCM16. Provider audio is bounded to 8 MiB and
29.2 seconds of voice, leaving room for two admitted pauses of up to 400 ms within
the WASAPI segment's 30-second limit. Buffered providers decode the complete
sentence and calculate its rhythm before playback.

**Start playback earlier** under **Settings → Voice → Speech synthesis** enables
progressive playback for Fish Audio. The adapter requests mono PCM16 at 44.1 kHz
and feeds one bounded Windows playback session for each sentence. Playback can
start with 120 ms of voice in the buffer. A shorter sentence starts after a
successful provider finish. Device starvation is recovered from the last
confirmed device position. The provider must finish successfully before the
player schedules the trailing pause and acknowledges speech.

`ui/speech_playback.py` owns playback control on Qt's GUI thread through
`WasapiPcmPlayer`. Device startup, native PCM transfer and process cleanup occur
on its controller thread and disposable native audio process. Qt never blocks
waiting for COM or process joins. The player includes the before/after pauses
in the PCM buffer. Successful speech requires the matching generation and mute
revision, the admitted PCM/pause shape, every consumed frame, final device drain
and native worker cleanup. A provider/decoder result, elapsed time, Qt idle state
or unverified finished signal cannot substitute for that evidence.

`AvatarPlaybackRelay` forwards consumed device progress to the explicitly
selected avatar. Buffered playback uses prepared rhythm. Progressive playback
measures the level of the PCM the device has consumed and extends the active
speech cue as frames arrive. In both modes, callbacks are fenced to the active
model session and playback token. Avatar completion does not acknowledge audio.

Stop, mute and shutdown invalidate pending voice. Failed playback retains its
native cleanup owners until they stop; uncertain cleanup halts new work. Shared
setup playback and relay owners remain owned by setup. Blocking joins belong to
post-GUI shutdown. TTS/device errors provide safe status while completed text
remains usable. Playback evidence is distinct from typed history and creates no
memory facts. Automatic readiness comes from the explicit controls and configured
services. A requested reflection requires successful owning playback; only
actually played automatic turns count toward the two-unanswered-turn limit.

The worker writes a bounded latest receipt to `speech-playback.json` under the
explicit data directory. It retains up to 128 actual device acknowledgments,
turn/part ownership and generation outcome. The receipt contains no dialogue,
PCM, provider credentials or memory extraction, and no older receipt is imported.
Failed TTS response/socket cleanup preserves its owner and fails the turn; a
second close attempt cannot overwrite the original failure with success.

Typing in a shared chat cancels pending reflection and automatic generation or
playback, including after generation has finished. The cancelled turn retains its
audio/provider owners until cleanup settles. Stale receipts cannot count played
turns or request another reflection. Disabling or closing one chat preserves
another chat's explicit automatic selection, while shared device work and
unconfirmed cleanup continue to block automatic speech.

## Decoder development provenance

Installed on 2026-11-14 with `uv pip install --python .venv/Scripts/python.exe
av==16.1.0`. The package version is pinned in `pyproject.toml` and
`requirements-prototype.lock`. The installed wheel metadata reports
`cp311-cp311-win_amd64`, setuptools 80.9.0 and `BSD-3-Clause`. Its project URLs
identify [PyAV's repository](https://github.com/PyAV-Org/PyAV) and
[documentation](https://pyav.basswood-io.com). No archive hash was recorded at
installation; the following hashes identify the installed files only.

| Installed file | SHA256 |
| --- | --- |
| `av-16.1.0.dist-info/RECORD` | `ea12148be2b9f8593c0730d573ccf7f8624859722310eea14253452693209200` |
| `av-16.1.0.dist-info/licenses/LICENSE.txt` | `f32ebcb6007dcc05eea369b3820e6391b0a7ef1ed763f30f1aca15dfdbacbe96` |
| `av.libs/avcodec-62-0796e49249259295c31f1add9f446a07.dll` | `342029ef3ac48f5e9264d815eaaa9a3265731a69a66171bd65154f93dbe55760` |
| `av.libs/avformat-62-53e4b42e12af6471a31ebc557d4cd83d.dll` | `80bd4a2cf55f585459a23a759b4db4126df0b433bfbe18b7a52c795989a3c4df` |
| `av.libs/swresample-6-4dfaff56ea39ed6b5f84fcde51061430.dll` | `dad612dde3c393d56e9547132d2707b3be0a60f3fb22c6026d920e9b874e50df` |

Runtime library versions are `libavutil 60.8.100`, `libavcodec 62.11.100`,
`libavformat 62.3.100`, `libavdevice 62.1.100`, `libavfilter 11.4.100`,
`libswscale 9.1.100` and `libswresample 6.1.100`.

The wheel contains 31 DLLs, including FFmpeg, LAME, Opus, Ogg, Vorbis, Speex,
OpenCORE AMR, OpenH264, x264, x265, AOM, dav1d, SVT-AV1, VPX, WebP, oneVPL,
iconv, GCC runtime and zlib. `avcodec_license()` reports **LGPL version 3 or
later**. Its configuration uses shared libraries and `--enable-version3`, and
enables `libx264`/`libx265` without reporting `--enable-gpl`. Both codec DLLs are
present. This observation does not resolve their licensing or distribution
requirements. The installed distribution supplies PyAV's BSD license/authors,
not a complete notice/source bundle for those native dependencies. Release review
must resolve the discrepancy and every selected library's obligations, or choose
an audited decoder build with approved provenance.

The later [frozen codec audit](release-codecs.md) traced the reported license
string to the PyAV FFmpeg build patch and verified that the installed encoders
are registered and loaded.

`packaging/amika.spec` copies the complete PyAV distribution metadata, retaining
those installed license/authors files. PyInstaller's installed `hook-av.py`
collects PyAV submodules and preserves the wheel's complete sibling `av.libs`
directory as data. Frozen codec functionality and exact DLL retention need the
source/frozen diagnostic and bundle audit; spec syntax alone is not that evidence.

## Verification boundaries

Deterministic fixtures use synthetic encoded audio, provider transports and
consumed-PCM worker outcomes. They start no physical audio device, contact no
configured real provider and import no existing user state. Source and frozen
checks establish software ownership, decoding and scheduling behavior only.

Use fresh repository-local diagnostic paths for each run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_audio_decode.py tests/test_speech.py tests/test_speech_playback.py -q --basetemp=.local/pytest-voice-new
.\.venv\Scripts\python.exe -m amika --voice-probe --data-dir .local/voice-source-new --report .local/voice-source-new/report.json
.\dist\Amika\Amika.exe --voice-probe --data-dir .local/voice-frozen-new --report .local/voice-frozen-new/report.json
```

The frozen command requires a freshly built directory bundle. Check `STATUS.md`
for recorded command results; the commands above do not claim passing results.

Physical speech intelligibility, speaker/microphone echo rejection, real device
switching and interruption, complete Witch visual acceptance and clean Windows
installer/setup/start/upgrade/uninstall remain separate gates. Release completion
also requires approved codecs, SDK/default-avatar provenance and full feature
parity. Test counts and directory bundling do not pass those gates.

Persisted advanced hearing/conversation settings, managed hearing setup, vision,
evidence-backed memory and Foto/PAP are not ported. Explicit PTT, bounded native
VAD/listening and STT have deterministic ownership checks; physical microphone,
AEC and real-device interruption acceptance remain separate gates.
