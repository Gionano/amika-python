# Native typed chat

Save the chat provider in setup, then select **Open text chat** on the final page.
Opening the window performs no credential read or provider request. **Send**
loads the saved configuration and origin-bound DPAPI credentials on the owned
I/O worker. The optional `surface` slot provides a short reaction, using its
configured LLM inheritance; the required `llm` slot supplies the deeper reply.
An unavailable surface slot goes directly to the configured main provider.
There is no alternate provider or paid fallback.

The optional **Voice** checkbox defaults off. Voice-enabled Send uses the saved
TTS slot and native consumed-PCM playback; text generation continues while audio
plays. Muting keeps text running and applies to the current turn. See
[native voice](native-voice.md) for decoding, device acknowledgment and cleanup.

**Automatic conversation** is a separate checkbox, also default off. Selecting
it together with Voice permits private reflection and automatic replies using
the saved `reflection`, `llm` and `tts` slots. Voice readiness requires no
microphone permission or prior user message. Opening chat or selecting Voice
alone starts no automatic provider discovery. See
[native reflection](native-reflection.md) for the quiet delay, played-turn limit
and shared-session cancellation rules.

Both stages request JSON. Surface uses the short active persona and explicit
status/mode protocol; deep uses the full persona and continuation instructions.
Provider history keeps the newest eight valid messages within 700
estimated tokens (one token per four UTF-16 code units, rounded per message).
The newest history message is retained even if it exceeds that budget; the
current user message stays outside the history budget. Completed history remains
bounded in memory. The coordinator never fabricates another user message or
mutates history. The delivered surface reaction goes into deep system context,
with bounded optional private guidance. No memory context is loaded. Explicit
automatic/voice opt-in can request private reflection after a completed spoken
reply; text completion alone cannot start that follow-up.

Surface is capped at one natural sentence and 256 requested output tokens,
including when zero-pause merging would otherwise group sentences. `say` with a
nonempty reaction finishes the turn; `say+think` and `think` continue to deep.
An empty `say`/`ok` still calls deep, while empty `say` with `unfinished` or
`not-for-me` can finish silently. Silent turns create no empty assistant history.
Invalid/missing surface mode hides buffered surface text and invokes main once.

Each visible stage has one native bubble with start/delta/done part events.
Turn, generation, part and sentence/segment identities remain explicit. A
successful conversation stores one user/assistant pair with combined delivered
text. A partial surface failure preserves its actual visible reaction as deep
context; deep failure after a delivered surface retains that reply with a stage
warning. Deep failure without a delivered surface fails the turn. Such fallback
completion is text delivery; it makes no playback or memory acknowledgment.

The Qt window shows plain-text user/assistant bubbles. Partial replies stay
visible. **Stop** cancels the owned provider stream and fences pending text;
another Send becomes available after cleanup settles. Failed requests retain
the input draft for an explicit retry. **New chat** clears the in-memory
transcript and request context. Closing the window cancels its stream and polls
nonblocking worker cleanup; application shutdown confirms the join after GUI
exit. Unconfirmed provider cleanup keeps its owner and prevents new work.

`text_chat.py` admits immutable native `Command` messages and completed
user/assistant history. Typed turns append one user/assistant pair; an automatic
turn skips surface and appends only the assistant's completed reply, with no
invented user row or private cue in history. Limits are 32 KiB UTF-8 for input,
64 KiB for a reply, 32 completed history messages and 256 KiB aggregate request text.
Only completed text replies enter later requests. Failed/cancelled partial
replies are excluded. No transcript is persisted, imported, exported or treated
as memory/speech evidence.

`StreamMailbox` coalesces delivery into a bounded buffer and one terminal event.
Qt polls it every 20 ms; a fast provider cannot enqueue unlimited GUI signals.
Updates retain turn, generation and sequence identities. Cancellation drops
unpresented text and metadata and cannot transfer late output into the next turn. The worker
handler owns pure Python service state and never holds a Qt window. Saved
provider deadlines, cancellation, retry restrictions and credential-origin
binding remain in the existing adapters. Streamed text does not acknowledge
playback; Voice-enabled turn completion also waits for its speech scheduler and
native cleanup.

Ordered legacy and segmented JSON replies are decoded incrementally. Tone and
register choices come from top-level fields before the segment text; nested,
duplicate and late fields cannot replace those choices. Plain replies remain
supported. Split JSON escapes, including surrogate pairs, emit valid Unicode;
malformed escapes and unpaired surrogates fail admission. Raw responses are
limited to 256 KiB, headers to 8,192 characters, segments to 128 and JSON nesting
to 64 levels. These native admission limits bound the reference parser behavior.

The streaming tag policy preserves ordinary parentheses and Markdown link
labels, buffers unfinished delimiters, and removes unknown/voice tags from
bubbles. Optional allowlisted performance tags remain speech metadata only.
Immutable sentence events preserve decimal boundaries, first-sentence latency,
per-segment tone/register and pause values: defaults are 200 ms after a sentence
and 150 ms between segments. Transition pause-before is the positive difference
between those values after earlier speech. Short-sentence merging requires an
available TTS slot and zero sentence pause, and never crosses segments. Speech
emotion and writing-style prompts depend independently on saved TTS options;
reading those options makes no speech request. The normalizer preserves words,
removes emoji/URLs/formatting, and uses UTF-16 budgets for merging.

Metadata delivery is capped at 2,048 events and 512 KiB over the whole turn,
independent of GUI polling. Only completed bubbles retain immutable metadata.
An optional private reflection request is admitted from completed top-level JSON,
stripped of C0/DEL characters and capped at 500 UTF-16 code units; it never enters
display text or subsequent chat history. With automatic/voice opt-in, the matching
successful playback receipt can admit that request. Cancelled, stale or unheard
replies cannot admit it. Sentence metadata alone does not acknowledge playback
or create memory evidence; voice scheduling and avatar motion use admitted PCM
and its consumed-frame clock. The stage gap preserves the excess segment pause over the
preceding sentence pause.

`continuation.py` filters only repeated opening sentences before display and
sentence merging. It uses Unicode NFKC words, case/punctuation/whitespace
normalization and the greeting-plus-`juga` variant. Quoted discussion, distinct
continuations and later intentional repetition remain intact. Removed segments
lose their tone/inline tags; retained speech/display alignment survives split
chunks and display-only separators. Private final metadata survives an entirely
suppressed deep output. Pending filtering releases at 512 events or 4,096 UTF-16
characters across display/speech, so uncertain prefixes cannot grow indefinitely.
Closing any consumer explicitly closes its nested stage/provider streams;
unconfirmed cleanup prevents another stage/request and retains the failed owner.
Voice input/PTT, VAD and microphone interruption, persisted advanced conversation
settings, vision, memory and Foto/PAP remain separate ports. Physical audio and
full companion/release acceptance remain open.

## Verification

Use isolated repository paths. Automated tests use deterministic providers or
`httpx.MockTransport`; configured real providers are never contacted.

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_continuation.py tests/test_coordinator.py tests/test_reply_parser.py tests/test_reply_text.py tests/test_reply_prompts.py tests/test_text_chat.py tests/test_chat_gui.py tests/test_chat_probe_cli.py tests/test_setup_gui.py tests/test_core_foundation.py -q --basetemp=.local/pytest-stages-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
.\.venv\Scripts\python.exe -m amika --chat-probe --data-dir .local/chat-source-new --report .local/chat-source-new/report.json
.\dist\Amika\Amika.exe --chat-probe --data-dir .local/chat-frozen-new --report .local/chat-frozen-new/report.json
```

The diagnostic requires a new `.local` data directory and a report inside it;
other diagnostic/startup controls are rejected before work starts. It opens the
actual Qt chat window and existing OpenAI-compatible adapter against an owned
HTTP fixture. Checks cover lazy opening, visible streamed text, inherited
surface/deep context, separate parts, duplicate suppression, persona/JSON mode, early sentence metadata, split Unicode
and tag isolation, private reflection metadata, cancellation, safe errors, fresh context, closing cancellation,
off-GUI provider I/O and client/stream/worker cleanup. It opens no avatar or audio
device, reads no normal settings/credentials and makes no external network call.
Source/frozen fixture results and remaining release gates are recorded separately
in `STATUS.md`.
