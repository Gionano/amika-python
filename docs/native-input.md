# Native push-to-talk input

Chat has a separate **Microphone** checkbox and **Hold to talk** button. Microphone
defaults off for each chat window. Opening chat or enabling the checkbox alone
starts no capture, provider discovery or transcription request. Voice output and
Automatic conversation retain their independent opt-ins.

Use **Mute microphone** in the Amika tray or press **Ctrl+Alt+Shift+M** to
mute both push-to-talk and hands-free. The command cancels outstanding voice
input and preserves the Microphone and Hands-free checkboxes. Unmuting allows
only the inputs you had enabled. The tray shows the registered shortcut when
Windows assigns a fallback.

The separate default-off **Hands-free** control can use that same Microphone
opt-in for automatic speech detection. Its admitted PCM segments enter this
STT/chat pipeline after native listener cleanup. Pressing Hold to talk first
pauses the listener and waits for its process, channels and event owners to stop.
See [native hearing](native-hearing.md).

Enable Microphone, hold the button while speaking, then release to send. Capture
ends on release or after its 30-second maximum. A valid saved `stt` slot must
use the existing OpenAI-compatible speech-recognition adapter and supported
profile capabilities. An unavailable STT slot produces a safe status and leaves
typed chat usable. Managed speech setup and optional-engine installation remain
separate work.

## Capture and transcription

`ui/voice_input.py` owns the Qt controls and one input job. A fresh capture ID,
generation and shared activity sequence fence every result. It starts the owned
`CaptureWorker` in explicit PTT mode; only that child constructs the native
`VoiceCaptureDmo`. Each capture has its own finish event and cancellation state.
Release requests a natural sampling end rather than treating cancellation as
successful capture.

The PTT child waits for controller start admission before opening DMO. Release,
cancellation or deadline expiry while process startup is pending prevents
admission. Native event operations remain outside the GUI thread.

The child must close native capture, exit and complete handle/controller cleanup
before PCM reaches STT. A success frame or release notification alone is not that
proof. Cancel, process failure or unconfirmed cleanup discards its PCM. Qt polls
without blocking; bounded process/thread joins belong to post-GUI shutdown.

`conversation/voice_input.py` admits 400 ms through 30 seconds of 16 kHz mono
PCM16, then creates its WAV in memory on the service worker. Short captures never
open a provider. The actual saved STT slot receives a multipart WAV request and
the selected language/format options through the existing adapter. Its native
request has a 30-second deadline and strict response cleanup. Capture audio is
not saved as a recording or imported from older user state.

Transcript admission preserves the reference filters:

- Text is bounded to 32 KiB of UTF-8, with at most 128 response segments. Invalid
  Unicode, embedded NULs and malformed response shapes fail safely.
- If every segment supplies a finite `noSpeechProb`, their mean strictly above
  0.5 admits no speech. Missing or nonfinite confidence alone does not discard
  valid text.
- After JavaScript-compatible whitespace trimming, fewer than three UTF-16 code
  units or an exact case-insensitive reference hallucination phrase admits no
  speech. These include the listed variants of `terima kasih`, `thank you`,
  `subscribe`, `halo` and `sampai jumpa.`; longer nonexact statements survive.

An empty/noise result starts no chat turn. An admitted transcript retains its
capture/STT identity when it enters normal staged chat as a real user message.
Surface/deep continuation, cancellation and optional voice output use the same
pipeline as typed input. Transcription creates no memory fact or automatic
playback acknowledgment.

## Cancellation and shared ownership

Typing, Send, Stop, New chat, Microphone disable, close or activity in another
shared chat fences a pending input. Late transcripts cannot overwrite a typed
draft, create an obsolete turn or advance a new generation. Send while input is
still busy cancels that input; retry the typed Send after cleanup. PTT does not
start over an ordinary active chat reply or a nonempty typed draft.

Explicit PTT cancels pending reflection and automatic generation/playback. It
waits for those provider and native playback owners to settle before recording.
A shared capture token prevents overlapping input across chats and blocks
automatic work while input is active. Another chat's unrelated device ownership
also blocks capture.

The pure STT service keeps a cleanup ledger independently of its returned future.
Future cancellation or a hidden/closed window cannot conceal a failed response
or registry cleanup owner. Native capture and STT failures retain the actual
owners and halt new work when cleanup is unconfirmed. A later successful close
does not erase the original failure. User status exposes safe codes, without
provider payloads, credentials or device identifiers.

## Checks and remaining gates

Use fresh repository-local paths:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_ptt_capture.py tests/test_voice_input.py tests/test_stt_cleanup.py tests/test_voice_input_gui.py tests/test_input_probe_cli.py -q --basetemp=.local/pytest-input-new
.\.venv\Scripts\python.exe -m amika --input-probe --data-dir .local/input-source-new --report .local/input-source-new/report.json
.\dist\Amika\Amika.exe --input-probe --data-dir .local/input-frozen-new --report .local/input-frozen-new/report.json
```

The fixture probe uses real Qt controls and the actual multipart STT/staged-chat
adapters with deterministic capture and HTTP outcomes. It starts no physical
microphone or playback device, contacts no configured real provider, imports no
existing user state and loads no private avatar. Owning regressions separately
exercise the capture controller/child protocol with deterministic native
fixtures. The frozen command requires a newly built directory bundle. Final
source/frozen, full-suite and build results are recorded in `STATUS.md`; these
commands do not claim release acceptance.

Bounded hands-free listening, native VAD and configured-AEC proactive takeover
have deterministic integration checks. Acoustic echo cancellation on real
hardware, physical microphone intelligibility, device switching,
persisted/managed hearing setup,
complete Witch visual/lifecycle acceptance, licensed dependencies/default
avatar and clean Windows installer/setup/start/upgrade/uninstall remain separate
from deterministic PTT/STT integration.
