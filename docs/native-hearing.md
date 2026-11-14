# Native hands-free hearing

Chat offers a separate **Hands-free** checkbox. It defaults off and requires the
explicit **Microphone** opt-in. Opening chat, enabling Voice or enabling
Microphone alone starts no listener. Enable both Microphone and Hands-free to
listen when chat permits input. Their selections are in memory for that window;
persisted advanced hearing settings and managed setup remain migration work.

An admitted speech segment uses the same saved STT slot, transcript filters and
ordinary staged chat pipeline as [push-to-talk](native-input.md). Voice output
and Automatic conversation keep their independent controls. No audio recording
file is created and no existing user state is imported.

## Native capture and detection

`audio/dmo.py::VoiceCaptureDmo.iter_pcm` yields 16 kHz mono PCM16 on the native
owner thread. Its default chunk is 512 samples, or 32 ms. Only an admitted
`ListeningWorker` child constructs DMO. Each listening epoch lasts at most 30
seconds and owns its start/finish events, process, channels and controller.

`audio/listening_worker.py` delivers immutable frames through bounded child IPC.
Each frame carries listening session/generation, exact sequence and sample
offset, observed monotonic timestamp, PCM and the configured-AEC flag. PCM frames
are at most 4,096 bytes; at most 64 frames wait for GUI delivery. Queue overflow,
invalid payloads, discontinuity or stale delivery cannot silently reuse earlier
voice samples. A clean finished epoch closes all native owners before another
epoch begins; idle capture does not accumulate an unbounded recording.

`audio/vad.py::NativeVad` uses RMS of signed PCM16 normalized by 32,768. The
reference browser used 8-bit `getByteTimeDomainData` values normalized around
128. The native defaults preserve the reference thresholds and timing, while
the different quantization means identical acoustic sensitivity is not yet
established on real hardware.

| Gate | Default native behavior |
| --- | --- |
| Start | RMS strictly above 0.055 begins a segment. |
| Continue | RMS strictly above 0.035 resets its silence timer. |
| End after silence | Observed silence must exceed 900 ms. |
| Minimum | At least 400 ms of actually captured PCM. |
| Maximum | At most 30 seconds of PCM; the capture epoch is independently bounded. |
| Continuity | Reversed timestamps or gaps above 100 ms discard partial voice. |

Observation time controls silence and continuity; captured sample count controls
the admitted PCM duration. No wall-clock gap is converted into fabricated PCM
or tail silence. A clean native epoch can finalize a partial segment only if
the captured sample minimum is met. Cancelled, failed or short segments are
dropped.

## Automatic voice interruption

Idle listening does not claim the shared input token or block automatic
conversation. Once speech is detected, its fresh segment identity reserves that
token and cancels pending automatic work. During actual automatic playback, the
input requires the configured DMO AEC flag and a stricter gate: RMS must stay
strictly above 1.5 times the start threshold for 200 ms, with sample gaps no
greater than 100 ms. The live attempt, local chat turn, owned speech packet and
playback identity must all match the selected listening chat. Another chat's
proactive playback does not authorize interruption. The gate detects sustained
level, not recognized speech.

The DMO preset uses source-mode AEC, which needs an active matching speaker
stream. `echo_cancelled=True` records the configured capture path; it does not
measure echo rejection, far-end matching or microphone intelligibility. The
gate and its deterministic fixtures do not establish acoustic performance.

Ordinary active replies, disabled/muted capture, typed drafts, unrelated device
ownership and stale/malformed frame queues block or discard detection. After
playback stops, a 150 ms tail gate precedes idle listening. A detected automatic
interruption cancels playback without acknowledging speech. STT begins only
after the listener finishes naturally and its process/channels/events close,
and the old automatic playback/provider owners settle.

## Qt ownership and cancellation

`ui/hearing.py` retains one selected listening session across shared chats.
Closing or muting the selected listener returns selection to the most recent
enabled surviving chat, while preserving a newer selection made during cleanup.
The old native owner must settle before the surviving listener can start.
Speech detection creates a fresh shared input identity; the confirmed PCM is
admitted into `VoiceInput` with that same identity, generation and activity
sequence. It then uses the existing in-memory WAV/STT service. No separate
provider fallback or fabricated user turn is added.

Typing, Send, Stop, New chat, microphone disable, Hands-free disable, close and
conflicting shared activity fence pending voice. Old frames and transcripts
cannot migrate into a newer turn. PTT pauses the listener first and waits for
its native owners before opening its own capture. Listener failures provide a
safe retry status; unconfirmed cleanup retains actual owners and halts work.
Qt polls without waiting on native joins; final joins occur after GUI exit.

## Checks and acceptance boundaries

Use fresh repository-local data and report paths:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_audio_dmo.py tests/test_listening_worker.py tests/test_vad.py tests/test_hearing_gui.py tests/test_hearing_probe_cli.py -q --basetemp=.local/pytest-hearing-new
.\.venv\Scripts\python.exe -m amika --hearing-probe --data-dir .local/hearing-source-new --report .local/hearing-source-new/report.json
.\dist\Amika\Amika.exe --hearing-probe --data-dir .local/hearing-frozen-new --report .local/hearing-frozen-new/report.json
```

The probe uses native Qt controls and actual STT/staged-chat adapters with
deterministic capture frames and HTTP outcomes. It starts no physical microphone
or playback device, contacts no configured real provider, loads no private
avatar and imports no existing user state. Owning regressions separately cover
DMO iteration and the native controller/child protocol with fixtures. The frozen
command requires a newly built directory bundle. Final source/frozen and
full-suite/build evidence belongs in `STATUS.md`; these commands do not claim
release acceptance.

Real microphone/AEC performance, device switching, intelligible interruption,
persisted/managed hearing setup and approved native dependency provenance remain
separate gates. Vision, evidence-backed memory, Foto/PAP, complete Witch
visual/lifecycle acceptance and clean Windows installer/setup/start/upgrade/
uninstall also remain unfinished. Bounded native hearing integration does not
complete those features.
