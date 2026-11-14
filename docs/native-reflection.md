# Native private reflection and automatic conversation

Open native chat and enable both **Voice** and **Automatic conversation** to
allow automatic follow-ups. Both controls default off for each new chat window;
their selections and private guidance are in memory only. Opening chat or
enabling Voice alone starts no automatic provider discovery, reflection request
or microphone capture.

Readiness requires usable saved `reflection`, `llm` and `tts` slots, including
the registry's existing slot inheritance. Discovery and provider work run on an
owned service worker. Decisions use the saved reflection provider; there is no
alternate provider or paid fallback. Qt retains GUI and playback supervision.
Explicit Voice readiness requires no microphone permission or prior user
message. Successful physical output remains a separate playback requirement.
The separate Microphone control permits explicit PTT and, with Hands-free
enabled, native speech detection. Idle listening does not block automatic
conversation. A held PTT input or detected segment owns the shared input token
and cancels pending automatic work. PTT waits for playback cleanup before
recording; hands-free STT waits for both capture and cancelled playback cleanup.
See [native input](native-input.md) and [native hearing](native-hearing.md).

## Quiet timing and private decisions

An idle decision becomes eligible after 30 quiet seconds in the latest ready
conversation, with no active user input, conversation or shared playback work.
The quiet interval restarts after the owning spoken reply's final pause, device
drain and cleanup. An optional completed deep reply can request reflection
without waiting for that idle delay, but only after its matching successful
playback receipt is accepted for the same turn and activity sequence.

The bounded private JSON decision has three outcomes:

| Action | Native behavior |
| --- | --- |
| `SKIP` | Leave room for the user without speaking. |
| `GUIDE` | Save a private hint or plan without starting speech. |
| `SPEAK` | Start a fresh automatic assistant turn through the normal voice pipeline. |

Hints are consumed once when the next deep stage starts. Plans remain available
until replaced or explicitly cleared by an empty plan. Hints, plans, topics and
cues are private context; they never become a fabricated user message, visible
stage direction or transcript/history entry. Automatic turns skip surface and
store only the completed assistant reply. Private guidance is not user memory.

The idle prompt asks for one suitable fresh question; requested reflection asks
for a useful new contribution to an unfinished point. Repeated recent topics
are skipped. Provider output is still subject to normal reply admission; prompt
instructions are not a guarantee of real-provider conversational quality.

Only successfully played automatic turns with actual audio increment the
unanswered count. After two such turns, automatic work pauses until real user
activity. Generation completion, decoded PCM, elapsed time, silence or an
unverified finished signal cannot increment the count. Failed/no-audio automatic
speech waits for user activity before retry. Skipped or invalid decisions do not
create a tight retry loop.

## Ownership and cancellation

Each attempt owns its session, activity sequence, turn and speech identities.
Typing cancels pending reflection and automatic generation/playback across the
shared chats, including after generation has completed. Qt fences a stale
automatic turn before accepting queued audio or committing history. Late
decisions and playback receipts cannot transfer into the next turn or reopen an
obsolete reflection request. The input draft remains available.

Only the latest ready session is eligible; activity or busy work in any shared
chat blocks or invalidates automatic work. Each chat keeps its own explicit
selection, so unchecking or closing one preserves another selected chat.
Closing a chat cancels its work and retains its shared busy registration until
both owned service workers and native playback settle.

Provider, response/socket and native cleanup failures remain reachable even if
the command future is cancelled or the window closes. They halt new work;
another successful close cannot erase the original failure. Qt polls cleanup
without blocking the GUI, and post-GUI shutdown confirms worker joins. Safe
status labels expose no private guidance or provider error text.

## Bounds and verification

Reflection decisions have a 30-second output deadline and a 16,000 UTF-16-unit
response limit. History uses at most 12 recent messages within 256 KiB; hints
are capped at 800 UTF-16 units, plans at eight items of 200 units each, and cues
at 1,200 units. Unconfirmed cleanup retains ownership independently of the
decision deadline. Chat and voice admission limits still apply.

Use fresh repository-local data and report paths:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_reflection.py tests/test_reflection_transport.py tests/test_proactive.py tests/test_conversation_automation.py tests/test_automation_probe_cli.py -q --basetemp=.local/pytest-automation-new
.\.venv\Scripts\python.exe -m amika --automation-probe --data-dir .local/automation-source-new --report .local/automation-source-new/report.json
.\dist\Amika\Amika.exe --automation-probe --data-dir .local/automation-frozen-new --report .local/automation-frozen-new/report.json
```

The diagnostic accepts only its probe flag and explicit new `.local` paths. It
uses the actual native chat window, provider adapters, decoding, player and
avatar relay with deterministic HTTP/WebSocket and consumed-PCM worker fixtures.
It contacts no configured real provider, starts no physical audio device or
microphone, imports no existing user state and opens no private avatar. The
frozen command requires a newly built directory bundle. Recorded results and
build evidence belong in `STATUS.md`; these commands do not claim acceptance.

## Remaining gates

Persisted advanced hearing/conversation settings and legacy-default migration,
managed hearing setup, continuous vision, evidence-backed
memory, Foto/PAP and managed optional-engine installation are not ported. This
GUI currently supplies no vision context to reflection. Physical speech/AEC and
device switching, complete Witch visual/lifecycle acceptance, approved
codec/SDK/avatar provenance and clean Windows install/setup/start/upgrade/uninstall
remain separate gates. Native reflection scheduling does not complete those
features or establish release acceptance. Explicit PTT, bounded hands-free VAD,
STT and proactive takeover have deterministic fixtures; they do not establish
physical acoustic rejection or real-device interruption quality.
