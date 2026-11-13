# Native Python provider clients

`ProviderRegistry(document, credential_resolver, *, client=None, ws_connect=None)`
accepts an explicitly loaded version-1 settings document and captured
`SettingsService.credential_resolver()`. Native controls call the same adapters;
there is no application-owned HTTP server. The registry copies settings and each
adapter captures origin-bound credentials, profile/model overrides, capability
flags, slot parameters and timeouts. Surface, reflection, planner, vision filter
and memory writer follow the LLM slot only according to the reference rules.

## Implemented boundaries

| Adapter | Operations |
| --- | --- |
| OpenAI-compatible | SSE text/usage/completion, multimodal parts when enabled, JSON mode or explicit JSON prompt, multipart STT with confidence/duration |
| Anthropic-native | System/text/image blocks, SSE canonical text and usage, message-stop completion; thinking/tool data stays private |
| Fish Audio | MessagePack WebSocket start/text/flush/stop protocol, validated generation settings, audio chunks, native/mapped final speech tags |
| ElevenLabs | Supported four models, voice settings and v3 mapped tags, validated MP3 streaming; no synthesis replay |
| Local BGE | Loopback-only health/embed, 768-dimensional normalized vectors, revision checks, bounded query/document deadlines; no retries |

`get(slot)` returns an adapter or `None`. `status(slot)` contains availability and
a safe error code, without configuration values. LLM `.stream(request)` yields
canonical dictionaries (`text`, `usage`, `done`); `.complete(request)` collects
them without changing text. STT `.transcribe`, TTS `.stream` and embedding
`.embed`/`.health` retain their reference-shaped results. Requests use reference
camelCase fields, plus optional `cancel_event: asyncio.Event`. Cancelling the
calling task preserves `asyncio.CancelledError`; setting the explicit event
returns `ProviderError("ABORTED")`.

Only the explicit native action `await registry.test_slot("llm")` sends a bounded
eight-token diagnostic request. Registry construction, slot discovery, startup,
and automated tests do not contact providers. Diagnostics return only success/error
codes; generated diagnostic text is discarded. Close with `await registry.aclose()`.
An injected caller-owned HTTP client remains caller-owned.

## Preserved ownership and transport behavior

- Public unencrypted endpoints and metadata/link-local destinations are rejected.
  HTTP/WS remain available for explicit loopback/private-LAN endpoints.
- All requests stay on their configured origin; Host/authority overrides and
  redirects are refused. HTTP clients disable environment proxy inheritance;
  Fish uses a no-redirect subclass of the pinned WebSocket connector and disables
  automatic proxy selection.
- First-byte, inbound-byte idle, and whole-operation deadlines are separate.
  Incoming heartbeat bytes reset idle readiness without extending the total
  deadline. Optional cancellation wakes pending provider work and invalidates its
  late result. Bodies/sockets close on completion, errors, and consumer stop.
- Network/rate/server failures may retry at most twice before output. Any emitted
  event, including usage, prohibits replay. ElevenLabs and local embedding never
  replay. Retry-After remains bounded by the whole-operation deadline.
- Malformed/oversized streams, JSON, vectors, and completion events fail with
  value-free errors. Vendor error bodies, URLs, credentials, dialogue, thinking,
  and private reflections are never retained in those errors or logs.

## Verification and remaining work

Run `python -m pytest tests/test_providers.py -q --basetemp .local/pytest-provider`.
The **32 passing** deterministic cases exercise fragmented UTF-8 SSE, multimodal requests, slot/model
inheritance, immutable request/credential snapshots, STT multipart confidence,
normalized vectors and revisions, Fish MessagePack, ElevenLabs tags/non-replay,
redirect/Host refusal, safe errors, raw-byte deadlines, cancellation, consumer
cleanup, pre-output retry, and no retry after text or usage. No real provider,
paid synthesis, or local inference was used.

A cancelled transport that ignores task cancellation cannot extend the caller's
deadline. When its late pull eventually settles, deferred generator cleanup
closes the late response and observes cleanup errors. A regression fixture
explicitly swallows cancellation and verifies its late body still closes.
Deadline comparisons use `perf_counter` to account for CPython 3.11's coarse
Windows event-loop timer wakeups.

The continuation fixed expired-deadline delivery after an event-loop stall.
Already-buffered bytes cannot reset an expired first-byte or idle deadline, and
a completed pull cannot escape after the total deadline. Four deterministic
regressions reproduced the failures before the fix and verify rejection and
response cleanup without contacting a provider.

Live provider contract compatibility and native chat/audio integration still need
verification as their owning phases migrate. The final TTS text helper covers
normal final speech/tag preparation; the full streaming sanitizer, complex nested
tag/Markdown cases, sentence merging, early-sentence scheduling and private
reflection parsing belong to the conversation port and are not accepted as full
parity here. Retry/streaming defaults are infrastructure evidence, not end-to-end
conversation acceptance.
