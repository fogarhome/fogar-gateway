# OpenClaw wire protocol — living reference for fogar-gateway

OpenClaw is beta software; its WebSocket API drifts between minor server versions with **no
changelog surfaced anywhere fogar-gateway can see**. This file is the project's own,
continuously-updated technical record of what the protocol actually does, as observed against
the real running instance — not what any general OpenClaw documentation says it should do.

**Update this file whenever you discover a protocol change, inconsistency, or undocumented
event shape while working on fogar-gateway** — dated, with the server version if known. This is
separate from the general-purpose `openclaw` skill (`~/.claude/skills/openclaw/`), which
explains what OpenClaw is and how to use it across any project; this file tracks *our specific,
current, hyper-detailed understanding* of its API as it affects this codebase. The code that
responds to what's documented here lives in `src/fogar_gateway/services/openclaw/`.

**Minimum supported OpenClaw server: 2026.6.11** (since 2026-10-28, issue #262). The gateway no
longer understands the older protocol shapes described below as "gone".

---

## Breaking change — v2026.6.11

Confirmed live against the real `mi-servidor` OpenClaw instance on 2026-07-03 (PRs #70, #71).
Two changes, both **silent** — no error is raised, the old client code just quietly stops
working:

1. **`hello-ok`'s `snapshot` no longer embeds the agent roster.** A captured real `hello-ok`
   payload's `snapshot` only contains `presence`, `health`, `stateVersion`, `uptimeMs`,
   `sessionDefaults` — no `agents` key at all. See "Discovering Available Agents" below.
   `GatewayInfo.has_agent()` (`src/fogar_gateway/services/openclaw/models.py`) silently rejected every
   agent name until fixed.
2. **`chat.send` never gets a second `res`.** The completion signal is a `chat` event with
   `payload.state == "final"` — not a matching `res` frame. `stream_response()`
   (`src/fogar_gateway/services/openclaw/client.py`) hung indefinitely after the first token until fixed.

**If turns silently hang after the first token, or agent-name validation always rejects
everything that used to work** — check `hello-ok.server.version` against what's assumed here
before assuming your own code is at fault.

---

## hello-ok response (real shape, server 2026.6.11)

```json
{
  "type": "res", "id": "...", "ok": true,
  "payload": {
    "type": "hello-ok",
    "protocol": 4,
    "server": {"version": "2026.6.11", "connId": "..."},
    "features": {"methods": ["chat.send", "..."], "events": ["chat", "..."]},
    "snapshot": {
      "presence": {},
      "health": {},
      "stateVersion": 1,
      "uptimeMs": 12345,
      "sessionDefaults": {
        "defaultAgentId": "main",
        "mainKey": "main",
        "mainSessionKey": "agent:main:main",
        "scope": "per-sender"
      }
    },
    "pluginSurfaceUrls": {},
    "auth": {"deviceToken": "...", "role": "operator", "scopes": ["operator.read", "operator.write"]},
    "policy": {"maxPayload": 26214400, "maxBufferedBytes": 52428800, "tickIntervalMs": 30000}
  }
}
```

`snapshot.sessionDefaults.defaultAgentId` is the only agent info here — enough for the
*default* agent, not the full roster.

## Discovering Available Agents

Call `agents.list` right after `hello-ok` (`OpenClawClient.connect()` does this):

```json
// req
{"type": "req", "id": "...", "method": "agents.list", "params": {}}

// res
{
  "type": "res", "id": "...", "ok": true,
  "payload": {
    "defaultId": "main",
    "mainKey": "main",
    "scope": "per-sender",
    "agents": [
      {
        "id": "main",
        "name": "Main Agent",
        "identity": {"name": "Fogar", "theme": "...", "emoji": "🦞"},
        "workspace": "/home/user/.openclaw/workspace",
        "agentRuntime": {"id": "auto", "source": "implicit"},
        "thinkingLevels": [{"id": "off", "label": "off"}, "..."],
        "thinkingOptions": ["off", "minimal", "low", "medium", "high"],
        "thinkingDefault": "high",
        "model": {"primary": "...", "fallbacks": ["..."]}
      }
    ]
  }
}
```

Note the field is `id`, not `agentId` (the older `hello-ok.snapshot.agents[]` shape — now gone
— used `agentId` + per-item `isDefault`; `agents.list`'s shape uses `id` + a top-level
`defaultId` to compare against instead). `GatewayInfo.update_agents_from_list()`
(`src/fogar_gateway/services/openclaw/models.py`) parses this. Since 2026-11-15 (audit 3.0, B-1)
an `ok:true` answer outside this shape (payload not an object, `agents` not a list, or a list with
no entry carrying a string `id`) is treated like `ok:false`: the connection goes on and keeps the
last known roster (#151) instead of failing every reconnect; entries without a string `id` are
skipped and a non-string `defaultId` is ignored. OpenClaw has always sent `id`; this only guards
against a server outside the schema.

**No per-agent `tools` field is included.** There is currently no known API method that
returns an agent's *resolved* tool list. `config.get` with no params returns the entire raw
`openclaw.json` (`operator.read` in 2026.10.5, see "Method → scope" below; the gateway asks for
read, write and admin since 2026-11-13, see "Device identity, pairing and `operator.admin`", and
since 2026-12-26 calls `config.get` and, for a person's own agent, `config.patch`), including `agents.list[].tools.allow`/`.deny` — but that's the config-level
allow/deny, not the resolved set after profile expansion. The only reliable way found so far:
ask the agent to do something and watch for `session.tool` events (below).

---

## Turn completion (`chat` events with `state`)

While the agent is responding, `chat` events stream:

```json
{
  "type": "event", "event": "chat",
  "payload": {
    "sessionKey": "my-session-key",
    "deltaText": "The answer is",
    "message": "The answer is",
    "replace": false,
    "state": "delta",
    "seq": 10
  }
}
```

`state: "final"` on the last chunk is the real completion signal (server 2026.6.11+ — see
breaking change above). `stream_response()` yields `status: "done"` on `state == "final"`; the
old `res`-based completion (`status: "done"`) was removed on 2026-10-28 (issue #262).

> Since 2026.10.5 `final` also carries the full reply text and no `deltaText` — see
> "Breaking change — OpenClaw 2026.10.5" below.

### Agent failure after the turn was accepted (2026-11-01, server 2026.10.5, issue #300)

When the agent fails after `chat.send` was accepted (`res ok`, `status: "started"`), for
example with no provider credentials, there is no `final` and no `agent` `phase: "end"`.
Observed on mi-servidor (structure only):

1. `chat` `state: "status"` (`preparing_workspace`, `preparing_context`);
2. `agent` with `data.phase` `model`, then `fallback_step`, then **`error`** (`data` has
   `error`, `startedAt`, `endedAt`, `executionSettled`); no `start` phase was seen;
3. `chat` **`state: "error"`** with `errorMessage` (and `runId`, `seq`).

How the gateway reacts: a `chat` `state: "error"` ends a normal turn at once without
`chat.abort` (the run is already over), with a stable code classified from its structural
fields (since #397, see "Failure fields over the WebSocket"; `orchestrator_error` when they say
nothing); `errorMessage` never reaches the client or the logs. An `agent` `phase: "error"` closes
a push turn like `end`, after its `TURN_ERROR` with the classified code (since #397). Before #300 the normal turn waited for `turn_timeout` (`TURN_TIMEOUT_S`, 120 s) and a
failed push stayed open.

---

## Breaking change — OpenClaw 2026.10.5 (2026-10-20, issue #241)

> **2026.11.7:** a queued or absorbed run's `final` carries no `message`; see "Breaking change — 2026.11.7" under "C3 queue behaviour and failure fields".

Captured live against production (2026.10.5) for a one-sentence prompt. Frame order
(`payload` fields only, text shortened):

```
chat {state:"status", phase:"preparing_workspace", seq:1}        # no deltaText
chat {state:"status", phase:"preparing_context",   seq:2}
chat {state:"status", phase:"starting_model",      seq:4}
chat {state:"delta",  seq:6, deltaText:"1, 2, 3,",
      message:{"role":"assistant","content":[{"type":"text","text":"1, 2, 3,"}],"timestamp":...}}
chat {state:"delta",  seq:9, deltaText:"", replace:true,
      message:{"role":"assistant","content":[{"type":"text","text":""}],...}}
chat {state:"final",  seq:11, stopReason:"stop",                  # NO deltaText
      message:{"role":"assistant","content":[{"type":"text","text":"1, 2, 3, 4, 5"}],...}}
```

What changed versus 2026.6.11/2026.7.1:

- `state:"final"` carries the **complete** reply in `message` (`content` is a list of typed
  parts; only `type:"text"` parts matter) and **no `deltaText`**. The deltas received before
  it can be a strict prefix of the reply (here `'1, 2, 3,'`), so a client that only reads
  `deltaText` loses the tail (`' 4, 5'`).
- `delta` events with `replace:true` may appear (empty `deltaText` in the capture). They are
  not a retraction the gateway can honor: tokens already sent to the client cannot be taken
  back. Official semantics below ("Official delta/replace/snapshot semantics", issue #243).
- **An empty `replace` ends an `assistant` message** (2026.12.22, live): before a tool call and at the
  end. The next message of the run starts with another `replace:true` carrying its first letters. The last
  letters of a message that ends fast come in no delta: they are in its `session.message`, just before the
  empty `replace`, and in the `final`, which joins all the messages with a blank line. When the connection
  is busy OpenClaw joins the empty `replace` to the next one, so it may not come
  (`ChatTextTracker.saw_whole`). That `session.message` is not the same text: it keeps OpenClaw's own tags
  (`[[audio_as_voice]]`, `[[tts:text]]…[[/tts:text]]`, `[[reply_to_current]]`), which `chat` never carries, and
  past 8,000 characters it is cut and ends with `\n...(truncated)...` (`__openclaw.truncated: true`,
  `reason: "display-cap"`). In both cases the gateway does not use it: what is missing is left to the `final`.
  `claude-cli` does it another way: its deltas join the messages with a blank line and its `final` brings only
  the last one, and what its `message` tool said comes in a `replace:true` right after the tool, with no empty
  one before.
- New `chat` events with `state:"status"` and a `phase` (`preparing_workspace`,
  `preparing_context`, `starting_model`, ...). They carry no text. Since #254 the gateway
  forwards them to the client mapped to its own vocabulary (see "Startup phases and tool
  progress" below).

### Official delta/replace/snapshot semantics (issue #243)

Source: `docs/gateway/protocol/rpc-bootstrap-and-events.md` of the OpenClaw 2026.10.5
package (read on the server by the maintainer; summarized here):

- `chat` `state:"delta"`: `deltaText` is **what was added**. The **first** text frame of a run
  for a receiver (also when it joins mid-run or reconnects) additionally carries the complete
  `message`; later append frames **omit `message`**.
- A supplied `message` is **authoritative and already includes `deltaText`**: never add the
  delta twice.
- Non-prefix replacements carry `replace:true` and use `deltaText` as the **entire**
  replacement text (the empty string deletes it); replacements always include a full snapshot.
- Pending `chat` appends are concatenated in order and flushed **at most every 75 ms** per run
  (`LIVE_TEXT_PACING_MS = 75`, `src/gateway/server-chat.ts:125` in OpenClaw v2026.10.5); tool
  and terminal boundaries flush pending text before settlement.
- The "at most once every two seconds" limit of that same document (`NARRATION_INTERVAL_MS =
  2_000`, `src/gateway/server-broadcast-narration.ts`) applies **only** to `session.narration`
  snapshots for subscriptions declared with `mode:"narration"`, not to `chat` deltas. The
  gateway does not use narration mode: it only sends `sessions.subscribe`
  (`src/fogar_gateway/services/openclaw/frames.py:28-29`).
- `final`, `aborted` and `error` keep full-message semantics.

**Deliberate gateway decision:** the gateway emits a text tail only for `final`. On
`aborted` and `error` it does **not** emit any tail from `message`: after an `aborted` the
client has already cut the reply (`cancel` or a `send` with `interrupt`), and speaking more text after the user
interrupted would be wrong; an `error` may omit `message` on purpose. Pinned by a test.

How the gateway responds (`src/fogar_gateway/services/openclaw/chat_text.py`, used by
`OpenClawClient.stream_response()` and `FogarBridge.deliver_push()`): `ChatTextTracker` keeps
`current` (the message text per OpenClaw) and `emitted` (already delivered). `replace:true` →
`current = deltaText`; `message` present → `current` = its text (no re-adding `deltaText`);
otherwise `current += deltaText`; `final` → `current` = text of the final `message`. After
each update it emits only `missing_tail(emitted, current)`. In order: current starts with what
was delivered (including nothing delivered) → the suffix; equal → nothing; equal after
stripping leading whitespace on both sides → the suffix of the stripped text; a strict,
non-empty prefix of what was delivered (retraction) → nothing, `emitted` is kept (so regrowth
does not repeat text) and a fixed INFO line without content is logged; otherwise (real
divergence, e.g. a non-prefix `replace`, a correction in `final`, or `final.message` holding
only the last of several assistant messages, when the second one came only as `deltaText`
appends; one that starts with a `message` snapshot, or after a steer mark, is handled as in "mode
`steer`" since 2026-11-28) → the **full** current text plus a WARNING with a
fixed reason (no content): losing the reply is worse than repeating a fragment. An empty
`current` (empty replace or empty snapshot) emits nothing and does not reset `emitted`. The
tracker resets after every `final` (and per turn / on opening a push turn). Tokens already sent
cannot be retracted, so a retraction to a shorter text is not reflected to the client (and
never re-emitted).
The tracker also keeps `all_out`, the concatenation of every token delivered in the response;
when `current` diverges from the last aligned text it is compared against `all_out` before
falling back to the divergence policy (this avoids re-emitting the whole `final` after an
empty replace followed by a `delta` without `message`). A whitespace-only `emitted` never
logs the divergence WARNING.
Observation: with 2026.10.5 most of the text arrives at once in `final` (capture: a
16-character delta, a 409-character final), so TTS starts only when generation ends. The 2 s
narration interval does not explain it (it does not apply to `chat`, see above); fixing that
latency is an OpenClaw streaming-configuration matter.

---

## Startup phases and tool progress (2026-11-14, server 2026.10.5, issue #254)

Read in the npm package `openclaw@2026.10.5` (not a new live capture; the capture above already
showed three of the phases). No server change; this records the full phase set and how the
gateway uses it.

- **The full set.** `chat` `state:"status"` is a closed schema (`ChatStatusEventSchema`):
  `{runId, sessionKey, seq, state:"status", phase, retry?}`, where `phase` is one of
  `ChatRunStartupPhaseSchema`, documented upstream as "coarse startup stages shown while a run
  has not produced visible activity yet": `waiting_for_state`, `preparing_workspace`,
  `naming_worktree`, `creating_worktree`, `running_setup`, `provisioning_environment`,
  `preparing_context`, `memory_flushing`, `starting_model`. No text, ever.
- **Where they come from.** The server projects its internal `agent` stream `run_status` onto
  `chat` (`server-chat`), only for a run linked to a chat (`chatLink`), visible to the control
  UI and not aborted, and with `dropIfSlow` (a slow consumer may miss some). The runner maps its
  milestones to them (`resolveRunStartupPhase`): `runner_entered`/`workspace`/`runtime_plugins`
  → `preparing_workspace`; `before_agent_reply`/`model_resolution`/`auth`/`context_engine`/
  `attempt_dispatch`/`context_assembled` → `preparing_context`; `turn_accepted`/
  `process_spawned`/`model_call_started` → `starting_model`; tool execution and assistant
  output end the startup phases (no status for them).
- **Retries.** A model retry (`run_status` `retrying`) arrives as `phase:"starting_model"` plus
  `retry {attempt, maxAttempts, reason:"rate_limit"}` (only for `rate_limit`).
- **Order.** Startup phases are meant to precede visible activity (the server's own in-flight
  progress snapshot ignores a startup phase once a tool or item was recorded); a retry can
  bring `starting_model` back. In the #300 failure they came before the `agent` `error`, with
  no `agent` `start`: for a push, the phases can arrive before the push turn is open.

How the gateway reacts (`src/fogar_gateway/services/turn_progress.py`): it sends the client a
`turn_progress` message (docs/client-protocol.md §5) with its own vocabulary, never OpenClaw's
string. Every startup phase except `starting_model` → `preparing`; `starting_model` (also a
retry) → `thinking`; a phase not in the list above (a new startup stage) → `preparing`, with
only a DEBUG line. `session.tool` `start` → `tool` with the tool `name` if it matches
`[A-Za-z0-9_.:-]{1,128}` (otherwise no name); `result` → `thinking` (or the last tool still
open, when several run at once). `args` and `result` never reach `turn_progress`. These frames
go through the same `runId` filter as the rest of the turn ("How the gateway uses `runId`"), so
nothing of an aborted run, and nothing after the turn's end, becomes progress. A startup phase
that arrives while no push of its run is open (before its `agent` `lifecycle` `start`) is kept
per `runId` (the last 8 runs, 30 s) and sent right after that push's `turn_start`. `update` tool
frames and the `agent` `run_status`/`thinking` streams are still ignored.

---

## `agent` events of streams other than `lifecycle` (2026-11-14, server 2026.10.5)

> **2026.11.7:** a run drained from OpenClaw's queue gets no lifecycle `start`; see "Breaking change — 2026.11.7" under "C3 queue behaviour and failure fields".

Read in the npm package `openclaw@2026.10.5` (`server-chat`, `builtin-openclaw`, the
`AgentActivityItemSchema` in `sessions`); not a new live capture. **Gateway bug fixed.**

- Every `agent` event carries `stream` (the payload spreads the internal agent event). OpenClaw
  itself reads a run's lifecycle only from `stream:"lifecycle"`
  (`lifecyclePhase = evt.stream === "lifecycle" && … data.phase`).
- Other streams also carry `data.phase`: `item` (`start`/`update`/`end`, one item per tool
  activity, `AgentActivityItemSchema`), `tool` (`start`/`update`/`result`), `run_status`
  (the startup phases), `plan` (`update`), plus `assistant`/`thinking`/`usage`. Non-tool
  streams of a control-UI-visible run are broadcast as `agent` events to every operator
  connection (`sendOrBufferAgentTextEvent` → `sendLivePayload("agent", …)`), so the gateway
  receives `item` `start`/`end` whenever the agent uses a tool. `tool`-stream `agent` events
  go only to connections registered as tool recipients of the run, or (for a run hidden from
  the control UI) to session-message subscribers; the gateway gets tools as `session.tool`.
- Before this fix `FrameDispatcher._handle_agent_lifecycle` read `data.phase` whatever the
  stream: an `item` `end` closed the open push (the rest of its text was then lost) and an
  `item` (or `tool`) `start` with no push open could open one; an `end` also marked the run
  ended for the active-run tracking.

How the gateway reacts now: an `item` `end` or a `tool` `start` opens or ends nothing. Since
2026-11-28 a lifecycle `end` does not end a push either (its `chat` terminal does: see "Cron
reminders"); lifecycle `error` still does. A frame without `stream` (not sent by 2026.10.5)
keeps the old reading, as lifecycle. Since 5.0 PR 2b.2 a push also opens on its run's first
`run_status`, lifecycle `model`/`fallback_step`, `chat` status/delta or `session.tool`, not only
on lifecycle `start` (see "How the gateway reacts (5.0 PR 2b.2)").

---

## Tool Use (`session.tool` events)

Reverse-engineered from real traffic while building tool-call surfacing (PR #70) — not
documented anywhere upstream as of 2026-07-03.

```json
{
  "type": "event", "event": "session.tool",
  "payload": {
    "sessionKey": "my-session-key", "runId": "...",
    "data": {
      "phase": "start", "name": "read", "toolCallId": "call_function_8roff6zqcgdv_1",
      "args": {"path": "/home/user/.openclaw/workspace-foo/IDENTITY.md"}
    }
  }
}
// ... time passes while the tool executes ...
{
  "type": "event", "event": "session.tool",
  "payload": {
    "sessionKey": "my-session-key", "runId": "...",
    "data": {
      "phase": "result", "name": "read", "toolCallId": "call_function_8roff6zqcgdv_1",
      "isError": false,
      "result": {"content": [{"type": "text", "text": "<file contents>"}]}
    }
  }
}
```

| `data` field | Present in | Meaning |
|---|---|---|
| `phase` | both | `"start"`, `"update"` (streaming partial — observed, not reverse-engineered in detail, currently dropped), or `"result"` |
| `name` | both | Tool name (e.g. `read`, `exec`) |
| `toolCallId` | both | Correlates a `"start"` with its `"result"` — format `call_function_<random>_<n>`, treat as opaque |
| `args` | `"start"` | Arguments passed to the tool |
| `result` | `"result"` | `{"content": [{"type": "text", "text": "..."}, ...]}` — a list of typed content blocks, not a bare string. `ToolCallEvent.from_session_tool_payload()` (`src/fogar_gateway/services/openclaw/models.py`) flattens the `text`-type blocks and joins with `\n` |
| `isError` | `"result"` | Whether the tool call failed |

Routed by `FrameDispatcher._handle_session_tool()` to the active turn's queue, or to
`bridge.deliver_push_tool_call()` if there's no active client-initiated turn for that session.
Forwarded to the client as `{"type": "tool_call", ...}` only when `ClientConfig.tool_calls_enabled`
is `True` (default `False`).

**Verified live 2026-07-03** against the `ci-tester` test agent (see `tests/e2e/test_tool_use.py`):
asking it to read `IDENTITY.md` (a real file it has access to via the `read` tool) produced the
exact `start` → `result` sequence above, with the file's real content in `result`.

---

## Multiple turns per message (agent-initiated push during an active turn)

**Confirmed live 2026-07-03**, discovered while stabilizing `tests/e2e/` (`send_turn()` was
truncating responses intermittently before this was understood): a single `chat.send` can
produce **more than one** `turn_start`/`turn_end` pair on fogar-gateway's client-facing WS, not
exactly one.

Observed directly: sending one message to an agent that uses a tool produced *three* distinct
turn-start events client-side — the tool-invoking turn, then at least one more — all tied to
the same incoming user message. This appears to be the agent treating each step of its own
multi-step reasoning/tool-use as a fresh "turn" from the gateway's perspective (an `agent`
event with `phase: "start"`/`"end"`, the same mechanism used for genuinely unsolicited
agent-initiated pushes — see `docs/client-protocol.md` §10), firing **while the
original `chat.send`-triggered turn is still active**, not only as a fully separate later
event.

**fogar-gateway mitigation (since fix for issue #84, 2026-07-10)**: `FogarBridge` collapses
multiple agent start/end pairs into a single client-facing turn. The first `agent` start opens
the logical turn (increments `_turn_seq` once, emits `turn_start`); subsequent `agent` starts
received while a push turn is already open are dropped silently. The first `agent` end closes
the logical turn (emits `turn_end`); subsequent `agent` ends received with no open turn are
also dropped. Result: any client that previously had to track "which `turn_id` is mine" across
multiple pairs now sees exactly **one** `turn_start`/`turn_end` pair per user message even when
the agent does tool-use or multi-step reasoning. The trade-off: the client cannot distinguish
intermediate reasoning steps from a single response (which it never needed to anyway).

**fogar-gateway mitigation extended (fix for issue #112, 2026-08-04)**: the #84 mitigation above
only collapsed *nested* agent pairs into one push turn — it never asked whether a **normal**
`chat.send` turn was already active for that `session_key`. `FrameDispatcher._handle_agent_lifecycle`
was the one event handler (of three: `_handle_chat`, `_handle_session_tool`,
`_handle_agent_lifecycle`) that didn't check `TurnRegistry.get_queue_by_session()` first, so an
`agent` start/end pair could open a *second*, fully independent client-facing turn on top of a
normal one already in flight — reproduced live 2026-08-02 with the simplest possible prompt
("Responde solo con la palabra: hola"): two `turn_start` events, and the `token`/`turn_end`
frames arrived with mismatched `turn_id`s. Fixed by adding the same `get_queue_by_session()`
guard the other two handlers already had: while a normal turn's queue is registered for a
`session_key`, `agent` lifecycle events are dropped entirely (no push turn opens or closes) —
that turn's `chat`/`session.tool` content keeps reaching the client normally, only the
duplicate lifecycle framing is suppressed.

**Consequence for any code that consumes fogar-gateway's client WS protocol** (and for anything
reading OpenClaw's own frames directly): do not assume "one message in → one turn out." Track
frames by `turn_id`/`sessionKey`, not by "the next `turn_end` I see." `tests/e2e/ws_helpers.py`'s
`send_turn()` was fixed to track only the first `turn_id` observed and ignore frames from other
turns — a stray unrelated turn ending early was silently truncating collection of the real
turn's tokens mid-word (reproduced twice: an empty tool-use response, `"CHARLIE"` truncated to
`"CHARL"` in the concurrent-sessions test).

---

## No per-session/per-message system-prompt hook exists (as of npm `openclaw@2026.4.12`)

**Investigated 2026-07-18** while resolving issue #100 (`system_prompt_extra` silently dropped).
Source: the local `openclaw` npm package (`~/node_modules/openclaw`, version `2026.4.12` —
**older** than the `2026.6.11` server version referenced elsewhere in this file; not verified
live against a running instance, but these are long-stable core schema/session methods, not the
volatile turn-completion signal documented above). If behavior here ever contradicts a real
server response, trust the server and update this section.

**`chat.send` cannot carry a system prompt.** Its wire schema
(`ChatSendParamsSchema`, TypeBox, `additionalProperties: false`) accepts exactly: `sessionKey,
message, thinking, deliver, originatingChannel, originatingTo, originatingAccountId,
originatingThreadId, attachments, timeoutMs, systemInputProvenance, systemProvenanceReceipt,
idempotencyKey`. `systemInputProvenance`/`systemProvenanceReceipt` are about *tracking where an
input message originated* (subagent lineage, cross-session sourcing), not a prompt field. With
`additionalProperties: false`, any extra field a client sends is rejected outright by the
server — there is no soft/ignored extension point here.

**`chat.inject` exists but is the wrong tool for this.** `{sessionKey, message, label?}` →
writes the message into the session's persisted transcript via
`appendAssistantTranscriptMessage` (so it *does* become context for future turns, despite the
gateway protocol doc's "transcript-only chat event" phrasing) — but always as an **assistant**
role message, and it broadcasts a visible `chat` event (`state: "final"`) to every subscribed
UI/node client for that session. Using it to carry system instructions would make the model
appear to have said its own steering instructions, and would show up as a visible transcript
entry — wrong role semantics and wrong visibility for an invisible system-level prompt.

**`sessions.patch` does not support a system-prompt field either.** Confirmed directly against
its handler (`applySessionsPatchToStore`, `src/gateway/sessions-patch.ts` in the OpenClaw
source): the only patchable fields are `spawnedBy, spawnedWorkspaceDir, spawnDepth,
subagentRole, subagentControlScope, label, thinkingLevel, fastMode, verboseLevel, traceLevel,
reasoningLevel, responseUsage, elevatedLevel, execHost, execSecurity, execAsk, execNode, model,
sendPolicy, groupActivation`.

**The only real system-prompt mechanisms in OpenClaw, and why neither fits fogar-gateway's
per-client model:**

1. `agents.defaults.systemPromptOverride` / `agents.list[].systemPromptOverride` — static,
   per-**agent** config (settable via `agents.update`), documented in OpenClaw's own changelog
   as being for "controlled prompt experiments." Every session sharing that `agent` — i.e.
   every fogar-gateway client using the same `agent` name — would get the same override. Wrong
   granularity: fogar-gateway's `system_prompt_extra` is per-**client**, not per-agent.
2. The `before_prompt_build` plugin hook (`docs/concepts/agent-loop.md` in the OpenClaw
   package) can inject `systemPrompt`/`prependSystemContext`/`appendSystemContext` dynamically
   per turn — but only from **inside an OpenClaw plugin running on the OpenClaw server itself**.
   Not reachable from a remote WS "backend" client like fogar-gateway. Building this would mean
   writing and installing a custom OpenClaw plugin with its own way of learning each
   fogar-gateway client's `system_prompt_extra` — a separate, cross-repo project, not a
   same-scope fix.

**Conclusion applied in issue #100:** with no wire-level hook available today, the field was
removed from fogar-gateway entirely (schema, DB, admin API, CLI) rather than faked via
message-concatenation. Revisit if OpenClaw ever adds a `chat.send` field for this, or if a
dedicated OpenClaw plugin becomes worth building.

---

## Session key carries the conversation (fogar-gateway convention)

**Since M19 (2026-11-14):** every turn fogar-gateway sends over `chat.send` uses
`sessionKey = "agent:{agent}:fogar-{conversation.id}"`, where the conversation is a row of the
gateway's `conversations` table (its own index: client, agent, kind, day; no text). This is a
fogar-gateway convention layered on OpenClaw's opaque `sessionKey` string, not something the
OpenClaw server enforces or validates. Consequences observable on the wire:

- A client gets a new OpenClaw session per agent and day (its default conversation, the day
  starting at `CONVERSATION_DAY_START_HOUR`), or the one it picks in the handshake. The gateway
  never resets a session: OpenClaw's own `session.reset` (daily/idle, global to every channel)
  would reset a conversation under the same key, so the gateway does the daily cut itself.
- Push events come back tagged with that `sessionKey`; the gateway routes them through an
  in-memory index `sessionKey → conversation → live session` (`ClientRegistry.route`). A key
  missing from the index reaches no client (since 4.0.1).
- **Before M19** the key was `agent:{agent}:{client.id}` (one session per client and agent,
  forever). Since 4.0.1 the gateway no longer imports those sessions: pushes on them are dropped.
- The REST trusted-origin legacy path (no Bearer) has no client row, so it keeps the fixed id
  `ha` (`agent:{agent}:ha`) and is not a conversation.
- Since server 2026.11.1, `chat.send` rejects session keys that do not identify an agent; ours
  always do (see "Connect deadline and `chat.send` session keys" below).
- **The whole key is lower-cased by OpenClaw** (2026-11-15, server 2026.10.5, read in the
  installed package; audit 3.0, C-1): `normalizeSessionKeyPreservingOpaquePeerIds` applies
  `toLowerCase` to the entire key, so `resolveSessionStoreKey("agent:Main:fogar-AbC123")` is
  `agent:main:fogar-abc123`. `chat.send` with a mixed-case key stores and runs the session under the
  canonical key, **emits every `chat`/`agent` event with the canonical key**, and its ack carries
  `sessionKeyAliases: ["<the key as sent>"]`. A gateway that matched events by the key it sent
  would never see them (turn `turn_timeout`, pushes lost). The gateway therefore never sends a
  mixed-case key: agent ids are lower-cased wherever they enter (`DEFAULT_AGENT`, admin
  `default_agent`/`allowed_agents`, handshake `agent`, `/v1` `model`, and client rows saved by 2.x
  when read), and `make_session_key`/`session_key_for` lower-case the key (client and conversation
  ids are lower-case UUIDs, or `panel-web`/`ha`, anyway). `sessionKeyAliases` is not read.

How the `agent` segment is resolved and validated lives in `src/fogar_gateway/core/agent_policy.py`
(summarised for clients in `docs/client-protocol.md` §1, "Selección de agente").

---

## Frame size, malformed frames and connection end (2026-10-18, issue #213)

Observed/decided while hardening the gateway's boundary with OpenClaw (audit G-03/G-04/G-05/G-47/G-48):

- **`hello-ok.policy.maxPayload` (25 MiB = 26214400 on 2026.6.11) is the largest frame the
  server may send.** `websockets` defaults to a 1 MiB inbound limit, so one larger frame closes
  the socket with 1009 and drops every multiplexed session. The client connects *before*
  `hello-ok`, so it starts with 25 MiB (or the last announced value on a reconnect) and re-aligns
  the live socket right after `hello-ok`; clamped to [1 MiB, 64 MiB].
- **Malformed frames are possible in principle** (not valid JSON, a JSON array, `payload: null`,
  `data: null`). The gateway drops them per frame; they never end the connection.
- **A clean close (1000) from the server ends the iteration silently** (no exception), so
  in-flight turns must be failed explicitly on any exit from the listen loop.
- **`res` frames:** `chat.send`'s ack is `ok:true` with `payload.status == "started"`. Only
  `ok:false` is a failure that ends the turn. Any other `ok:true` status (including the
  pre-2026.6.11 `status: "done"`, no longer supported) is not a turn end; the real completion
  is the `chat` event with `state == "final"`.
- **`hello-ok` carries `protocol` and `server.version`;** the gateway logs both once per
  connection (INFO) so version drift shows in the logs.
- **Lone surrogates (2026-11-16, audit 3.0 r3, G-r3-1).** OpenClaw (Node) can send a string
  with an unpaired surrogate escaped in JSON (`"\ud800"`: a half-stored emoji, a delta that
  splits a pair, a user message saved that way). It is valid JSON but cannot be encoded as
  UTF-8. The gateway drops each lone surrogate (no replacement character) when it parses a frame
  that carries a `\ud`/`\uD` escape, so a snapshot that ends in half an emoji stays a prefix of
  the next one; paired surrogates (normal emoji) are untouched. The text of a `chat` event
  (`deltaText`, `message`) is the exception (audit 3.0 r4, B-r4-1): an emoji can arrive split
  between two `deltaText`-only deltas, so it is kept as received and cleaned only when the reply
  text is compared and emitted, after joining the halves; a high surrogate at the end waits for
  its pair. A binary frame (OpenClaw sends text) is always cleaned the same way, since a raw
  surrogate there carries no `\ud` escape (C-r4-1); its encoding is left to `json.loads`.
  A frame whose routing would change by cleaning (the frame `id`, `payload.sessionKey`,
  `runId` or `runIds`) or whose `payload` stops being an object (a key that collides once
  cleaned, `"payload\ud800"`) is dropped instead (audit 3.0 r5/r6, B-r5-1, B-r6-1, B-r6-2).

---

## Errors toward clients and handshake failures (2026-10-19, issue #228)

OpenClaw's own error text (`res` with `ok:false`, a `hello` rejection, an unexpected
handshake frame) and raw exception messages (websockets close reasons end up inside
`ConnectionClosed`'s text) are internal: the gateway never relays them to a client nor writes
them to a log. What it does instead:

| Situation | Client sees (`TURN_ERROR.message` / `/v1` error) | Log |
|---|---|---|
| `chat.send` can't be written | `orchestrator_send_failed` | WARNING with the exception *type* only |
| `res` with `ok:false` for a turn | `orchestrator_error` (no structural field tells more, #397) | WARNING with OpenClaw's short `error.code` only (see below) |
| `chat` `state:"error"`, or a push's `agent` `phase:"error"` | the code classified from structural fields (#397, below), else `orchestrator_error` | WARNING with that code only |
| Not connected / reconnecting | `orchestrator_unavailable` | — |
| Connection ends mid-turn | `orchestrator_disconnected` (#213) | type / close codes only |
| `turn_timeout`, `turn_overflow`, `turn_in_progress` | same literals (unchanged; since 5.0 PR 2b.3 only `turn_timeout` is still sent, and `/v1` adds `turn_cancelled` and `turn_absorbed`) | — |
| Unexpected exception wrapping the stream | `orchestrator_error` | type only; traceback without message at DEBUG |

Handshake (`connect()`): a rejected `hello`, a first frame that is not `connect.challenge`, or
a challenge/`hello`/`hello.payload` that is not a JSON object all raise
`OrchestratorHandshakeError`, whose reason is the fixed `orchestrator_handshake_failed`. It is
retried by the reconnect loop like any failed connect (the one exception, the retryable
`startup-sidecars` `UNAVAILABLE`, is first retried inside `connect()` itself — see "OpenClaw
still starting" below). `ReconnectingOpenClawClient`'s
`last_error` (exposed by `GET /system/services/orchestrator`) holds that code, or just the
exception type name (`OSError`, `TimeoutError`...) for anything else. The same `last_error`
rule applies to every wrapper that goes through `reconnect_with_backoff`.

For operator diagnostics, a rejected `hello`, a failed `agents.list` and a rejected turn log one
WARNING line with OpenClaw's `error.code` (`code=...`), only when it matches
`[A-Za-z0-9_.:-]{1,48}`; otherwise `code=unspecified`. `error.message` and the rest of the body
are never read (the one exception: a rejected `connect`'s `retryable`, `retryAfterMs` and
`details.reason`, read only to recognise `startup-sidecars` and compute the wait; only that
computed wait is logged, never the raw error).

Note: the `websockets` library itself logs raw frames at DEBUG on its own `websockets.*`
loggers; keep those at their default level in production.

## `runId`, `chat.abort` and a concurrent `chat.send` (2026-10-22/23, server 2026.10.5, issue #219)

Observed live on mi-servidor with throwaway session keys; structure only (no text recorded).
Full notes in the team's Obsidian vault (observations of 2026-10 on OpenClaw and the slow client on Linux).

- **Every `chat` and `agent` event carries `runId`** (and `seq`), including `chat` `aborted`.
  The `chat.send` ack arrives in 30–60 ms as `res ok` with `payload {runId, status}`, so the
  run id is known before any event of the run.
- **Non-terminal `chat` states exist:** `state:"status"` with `phase`
  (`preparing_workspace`, `preparing_context`, `starting_model`). Terminal states seen:
  `final` (with `stopReason`) and `aborted`; `error` was not observed here (it was later, on
  2026-11-01: see "Agent failure after the turn was accepted"). Do **not** treat
  "anything but `delta`" as terminal.
- **`chat.abort`:** `chat` `state:"aborted"` (+ `stopReason`, and `message` if text had
  started) arrives 9–28 ms after the abort, then `agent` `lifecycle end` and the
  `res ok` `payload {ok, aborted, runIds}`. **No late `delta`/`final`** in the next 10 s; only
  `sessions.changed`/`session.message` bookkeeping. Same if the abort lands before the model
  starts.
- **`chat.send` while another run is active on the same `sessionKey`:** accepted (`res ok`,
  new `runId`), no error. The new run gets **no lifecycle/status/delta events of its own**;
  it ends with a `chat` `final` carrying its `runId` while the original run keeps streaming
  and later sends its own `final` (OpenClaw appears to fold the message into the running run;
  not verified, no text recorded). Confirmed on 2026.11.7 (it is `steer`, the default queue
  mode): see "C3 queue behaviour and failure fields".
- Events the gateway ignores today: `agent` streams `assistant`, `thinking`, `item`, `plan`,
  `usage`; `sessions.changed` (until 5.19, which reads its `groups`/`patch` reasons: «Session
  groups»); a `session.message` of any role but `user`. Since 5.0 PR 2b.2 a
  `run_status` opens the turn or push of its run, and a `user` `session.message` goes to its
  conversation's channel (see "How the gateway reacts (5.0 PR 2b.2)").

### `session.message` (server 2026.11.7, read in the package source)

- Broadcast to the connections subscribed with `sessions.subscribe` (scope `operator.read`) each
  time a message is appended to a session's transcript (`dist/server-session-events-*.mjs`).
- Payload fields: `sessionKey`, `agentId`, `message` (an object with `role`: `user`, `assistant`,
  `system`, `developer`, `tool` or `toolResult`, plus its content), `messageId`, `messageSeq`,
  `runId` when it belongs to a run, and a session snapshot. It carries user text: never log it.
- Until 5.0 PR 2b.1 the gateway ignored it (the turn's text already arrives as `chat`). Since
  2b.2 it reads only a `user` one, for its ids and `steer`'s mark (see "How the gateway reacts
  (5.0 PR 2b.2)"), never its content. Still a candidate source for E2 (what OpenClaw does ends
  up in the conversation's history, including messages from other channels) without a plugin.

**Breaking for fogar-gateway as of v1.21.0:** `stream_response()` ends a turn on the first
`chat` `final` of its `sessionKey` and its queue receives every `chat` event of that key,
regardless of `runId`. With a push in flight, a user `send` therefore receives the push's
deltas and is closed by whichever `final` comes first, and the rest of the other run is
lost. Fix belongs to M9 (correlate by `runId`; issue #202). Since 7e a `send` aborts the
open push before its `chat.send`; since M19 the gateway correlates by `runId` (next section).

### How the gateway uses `runId` (2026-11-14, M19, issues #285/#286)

No server change; this records how the gateway reacts. Frames are still routed by
`sessionKey` (a normal turn owns its key in `TurnRegistry`), and `runId` filters on top:

- **The ack names the run.** The `res ok` of `chat.send` (`payload {runId, status}`) is
  recorded for its turn (`TurnRegistry.note_run`). From then on no frame (`chat` or
  `session.tool`) of **another** run on the same key reaches the turn: not the late reply
  of an aborted turn, not a push whose `agent start` was suppressed (#112). Frames with a
  `runId` that arrive **before** the ack are held (bounded like the turn queue) and the ack
  delivers those of its run, in order; an ack without `runId` delivers them all. Frames
  without `runId` are delivered as they come. `chat.abort`'s own short registration takes
  every frame of the key (its answer is caught by id, not through the dispatcher).
- **Aborted runs are tombstoned** (`RUN_ABORT_TOMBSTONE_S`, 300 s; run ids are never reused)
  on every abort path: a turn that ends without its terminal `chat` (a `send` with
  `interrupt`, `cancel`, the client gone, `turn_timeout`, `turn_overflow`) tombstones its run;
  if its ack had not arrived yet, the late ack does it. The answer to `chat.abort`
  (`{ok, aborted: true, runIds}`) tombstones the runs it names, and a push the gateway cuts
  or times out has the `runId` of its `agent start` tombstoned too, before its `chat.abort`
  (also on another agent's session key, where it is not aborted; a push whose `turn_start`
  could not be sent, too). `FrameDispatcher` drops every `chat`, `agent` and `session.tool`
  frame of a tombstoned run before routing it, so the late reply of an interrupted turn
  neither closes the next turn nor comes back as a push (G-14); the push worker asks the
  same tombstones for what was already queued. When every run a `chat.abort` answer names
  is already tombstoned, the gateway does not wait for their `aborted` (the dispatcher
  drops it).
- **No other run is active on the key when the user's `chat.send` goes out.** Because of the
  folding described above, the reply would otherwise come under the other run's `runId` and
  the filter would drop it. `TurnRegistry` keeps the runs it sees active per session key
  (from their first `agent`/`chat`/`session.tool` frame to a terminal `chat` or an `agent`
  `end`/`error`; forgotten after `RUN_ABORT_TOMBSTONE_S` without frames, or when the
  connection drops). Before a user turn, under the turn lock, any active run on our key is
  tombstoned and `chat.abort`ed: a push not opened yet (still in the worker's queue, the
  client has `push_enabled=False`, or its `turn_start` failed — that one is aborted right
  away too).
- **A push has the same budget as a normal turn:** `TURN_TIMEOUT_S` without any event of it
  (idle-reset) closes it with `turn_timeout` and, on our own session key, `chat.abort` (G-15).
- `agent` `phase: "error"` reaches the bridge as its own push event (`turn_error`), so the
  push ends with reason `error` instead of `done` (internal; the wire is unchanged).

---

## OpenClaw still starting: `UNAVAILABLE` / `startup-sidecars` on `connect` (2026-11-06, server 2026.11.1)

Read from the npm package `openclaw@2026.11.1` (not captured live). The `connect.challenge`
arrives before the server has finished booting; while its startup sidecars are pending, the
answer to `connect` is a retryable rejection instead of `hello-ok`, and then the server closes
the socket with **1013** `"gateway starting"`:

```json
{
  "type": "res", "id": "...", "ok": false,
  "error": {
    "code": "UNAVAILABLE",
    "message": "gateway starting; retry shortly",
    "retryable": true,
    "retryAfterMs": 500,
    "details": {"reason": "startup-sidecars"}
  }
}
```

- `reason` lives in `error.details.reason`; `retryAfterMs` and `retryable` are top-level fields
  of `error` (`ErrorShapeSchema`: `retryAfterMs` integer ≥ 0, `dist/sessions-CVESrViJ.mjs:2065`).
- Emitted by `rejectGatewayStartupConnect` (`dist/message-handler-D_4tBaZX.mjs:590-604`), with
  the constants in `dist/startup-unavailable-D0-EeFjq.mjs` (`GATEWAY_STARTUP_CLOSE_CODE = 1013`).
  Documented in `docs/gateway/protocol/handshake.md` ("Retry within your connection budget
  instead of treating it as a terminal handshake failure") and `docs/gateway/embedding.md`
  ("Wait for protocol readiness").
- OpenClaw's own test, `isRetryableGatewayStartupUnavailableError`, requires `code ==
  "UNAVAILABLE"`, `retryable === true` and `details.reason == "startup-sidecars"`; its reference
  client (`resolveGatewayStartupRetryAfterMs`) clamps the wait to 100–2000 ms, 500 ms when
  `retryAfterMs` is missing.

How the gateway reacts (`OpenClawClient._do_connect`): on exactly that error it waits
`retryAfterMs` (500 ms if missing or invalid, at least 100 ms, at most 5 s, and never longer
than what is left of a 30 s budget counted from the first attempt) and repeats the whole
handshake on a new socket. Once the budget is spent no new attempt starts: it raises
`OrchestratorStartingError`, a subclass of `OrchestratorHandshakeError` with the same stable code
(`orchestrator_handshake_failed`), and the reconnect loop takes over (`fogar-gw onboard` uses the
subclass to say "not answering in time" instead of "token rejected"). Any other `UNAVAILABLE`
(e.g. `details.reason: "authenticated-profile-unavailable"`) fails the handshake at once, as
before. Only the fixed text
and the computed wait are logged (the first retry of a `connect()` at INFO, the rest at DEBUG),
never `message` or `details`. Side effect: the lifespan's first `connect()` can hold the
gateway's startup (port 8004 still closed) for up to those 30 s while OpenClaw boots; that is why
`fogar-gw install|start|restart`, and `fogar-gw config set` when it restarts the service, wait up
to 120 s for `/healthz` (`HEALTH_TIMEOUT_S`; 45 s until 2026-12-21, when a slow first boot
after an update outlasted it).

The `connect` frame also carries `client.displayName: "fogar-gateway"` since this date. The
`client` object is closed (`additionalProperties: false`), but `displayName` is an optional
non-empty string in `ConnectParamsSchema` both in 2026.11.1 (`dist/sessions-CVESrViJ.mjs:1936`)
and in 2026.4.12 (`dist/protocol-9t-_D3R4.js`), so every supported server (≥ 2026.6.11) accepts it.

## Token rejected on `connect`, and `/healthz` (2026-11-06, server 2026.11.1)

Read in the npm package source, not observed live. A wrong or missing token is answered with
`ok:false` and then a close with **1008** (`dist/message-handler-D_4tBaZX.mjs`,
`sendHandshakeErrorResponse`):

```json
{"type": "res", "id": "...", "ok": false,
 "error": {"code": "INVALID_REQUEST", "message": "unauthorized: gateway token mismatch (...)",
           "details": {"code": "...", "authReason": "token_mismatch", "...": "..."}}}
```

`authReason` is also `token_missing`, `rate_limited` (with `retryable`/`retryAfterMs`), etc. The
gateway does not read it: a `type: "res"` frame with `ok: false` (other than `startup-sidecars`)
raises `OrchestratorRejectedError`, a subclass of `OrchestratorHandshakeError` with the same stable
code. Anything else in its place (an event such as `tick`, a `res` whose `ok` is missing, `null`
or another falsy value other than `false`, a malformed or non-object frame) raises the plain
`OrchestratorHandshakeError`.
`fogar-gw onboard` (`cli/verify.py`) reports only the subclass as "OpenClaw rejected the token",
and the plain error as an unexpected answer.

`GET /healthz` (and `/health`) answers 200 `{"ok":true,"status":"live"}` as soon as the HTTP
listener is up (`dist/gateway-prewarm.js`, `handleGatewayProbeRequest`). It carries **no server
version**: `detect_openclaw()` returns `""` (found, version unknown); the version only arrives in
`hello-ok`, after a successful token handshake.

## Connect deadline and `chat.send` session keys (2026-11-06, server 2026.11.1)

Read in the package source of 2026.11.1 and compared with 2026.10.5, not observed live:

- **Handshake deadline 15 s → 30 s.** `DEFAULT_PREAUTH_HANDSHAKE_TIMEOUT_MS` went from `15e3` to
  `3e4` (`dist/timeouts-ClVlVfGz.mjs`). Per `docs/gateway/protocol/handshake.md` it is a *total*
  deadline for challenge → `connect` → `hello-ok`, not an idle timeout, shared by the server's
  pre-auth timer and OpenClaw's own client; operators can change it with
  `OPENCLAW_HANDSHAKE_TIMEOUT_MS`. The gateway's own waits (15 s for `connect.challenge`, then
  30 s for `hello-ok`, in `OpenClawClient._connect_once`) are not shorter than that default, so a
  slow host is not cut short by the gateway; a server that closes at its deadline fails that
  attempt like any closed socket and the reconnect loop takes over.
- **`chat.send` rejects ambiguous session keys** with `INVALID_REQUEST`: malformed keys, an
  `agentId` that conflicts with an agent-qualified key, and unqualified keys that do not identify
  an agent (`docs/gateway/protocol/rpc-session-control.md:14`, absent in 2026.10.5). The gateway is
  not affected: every `sessionKey` it sends is agent-qualified (`agent:{agent}:fogar-{conversation}`, see
  "Session key carries the conversation") and `frames.chat_send` never sends `agentId`.

## Device identity, pairing and `operator.admin` (2026-11-13, server 2026.10.5)

Read in the npm package `openclaw@2026.10.5` (`dist/message-handler-*.mjs` ~1135–1290 and ~3081,
`dist/node-connect-reconcile-*.mjs`, `dist/device-auth-*.mjs`, `dist/ed25519-signature-*.mjs`,
`dist/connect-error-details-*.mjs`, `dist/core-method-policy-*.mjs`, `docs/gateway/protocol/auth.md`)
and in the reference client `@openclaw/gateway-client@2026.8.1`; the local admin path was also
**probed live** against a 2026.10.5 instance on loopback. Remote pairing was **not** observed live
(no non-loopback port available where it was probed): it is read from the source.

**Who the gateway is.** `connect` declares `client.id: "gateway-client"`, `client.mode: "backend"`,
`role: "operator"`. That id/mode is also the default of OpenClaw's own reference client for external
apps (`@openclaw/gateway-client`, only in its code, not its docs), so it stays. Since this date the
gateway asks for `scopes: ["operator.read", "operator.write", "operator.admin"]` (the only
admin method is `config.patch`, see "Creating an agent already closed") and signs every `connect` with a device identity.

**Local trust path (same host).** With `gateway-client`/`backend` on a loopback connection
authenticated by the shared token (`resolvePairingLocality` → `direct_local` or
`shared_secret_loopback_local`, no browser `Origin`, no proxy headers),
`shouldSkipLocalBackendSelfPairing` is true: OpenClaw trusts it directly, **creates no pairing
record, issues no device token and keeps the requested scopes**. Live probe: asking for read +
write + admin → `hello-ok.auth.scopes` has all three and `sessions.reset`/`sessions.compact` answer
`ok`; without admin they answer `FORBIDDEN: missing scope: operator.admin`. Same-host LAN or
tailnet addresses, and OpenClaw in Docker behind a published port (the connection arrives from the
bridge address), count as **remote**.

**Remote: device identity and pairing.** From a non-loopback address a device identity is
required; without it the scopes are cleared (`missing scope` on every call) or the connect fails
with `NOT_PAIRED` / `DEVICE_IDENTITY_REQUIRED`. With it, the **shared token is checked first** (a
wrong one is `INVALID_REQUEST` / `AUTH_TOKEN_MISMATCH`, never a pairing request), then an unpaired
device gets:

```json
{"type": "res", "ok": false,
 "error": {"code": "NOT_PAIRED", "message": "pairing required: device is not approved yet",
           "details": {"code": "PAIRING_REQUIRED", "reason": "not-paired", "requestId": "...",
                       "remediationHint": "...", "deviceId": "<hex>", "requestedRole": "operator",
                       "requestedScopes": ["..."]}}}
```

and a close 1008. For an operator backend there is no `recommendedNextStep` (it is
`wait_then_retry` only for bootstrap/Control UI/node waits). The operator approves once on the
OpenClaw host with `openclaw devices approve <requestId>` (without an id, or with `--latest`, it
only previews the newest request and prints the exact command). The next `connect` answers
`hello-ok` with `auth: {method, role, scopes, deviceToken, issuedAtMs}`; a device that is already
paired gets its token even on the local path. `reason` can also be `role-upgrade`,
`scope-upgrade` or `metadata-upgrade` (e.g. a different `client.platform` than when it was paired).

**Device auth v3.** Identity: an Ed25519 key. `device.id` = SHA-256 hex of the raw 32-byte public
key (`deriveDeviceIdFromPublicKey`); `device.publicKey` = the raw key in base64url without padding
(PEM is also accepted); `device.signature` = Ed25519 over the UTF-8 payload, base64url without
padding; `device.signedAt` = `connect.challenge.payload.ts` (must be within ±120 s of the server
clock); `device.nonce` = the challenge nonce. The payload (`buildDeviceAuthPayloadV3`; `v2` without
the last two fields is still accepted):

```
v3|{deviceId}|{client.id}|{client.mode}|{role}|{scopes joined by ","}|{signedAt}|{token}|{nonce}|{platform}|{deviceFamily}
```

`token` is `auth.token ?? auth.deviceToken ?? auth.bootstrapToken ?? ""`; `platform` and
`deviceFamily` are trimmed and lower-cased (ASCII A–Z only), `""` when absent. A bad proof is
`INVALID_REQUEST` with `details.code` `DEVICE_AUTH_DEVICE_ID_MISMATCH`, `…_SIGNATURE_EXPIRED`,
`…_NONCE_REQUIRED`, `…_NONCE_MISMATCH`, `…_SIGNATURE_INVALID` or `…_PUBLIC_KEY_INVALID`.

**Device token.** The reference client sends a stored device token in **both** `auth.token` and
`auth.deviceToken`, requests the scopes stored with it, and in `acceptHello` stores
`hello-ok.auth.deviceToken` with `hello-ok.auth.scopes ?? []` when it is new or different; an
identical token always keeps its stored scopes (`stored.token === token ? stored.scopes : …`).
A token that no longer works (revoked, rotated, device removed) is `AUTH_DEVICE_TOKEN_MISMATCH`;
one that does not cover the requested scopes is `AUTH_SCOPE_MISMATCH`. `hello-ok.auth.scopes` is
the live session's scopes (what was requested, within the grant); older servers (≥ 2026.6.11)
may omit it.

**How the gateway reacts** (`services/openclaw/device.py`, `client.py`): the identity lives in
`<base>/data/openclaw-device.json` (0600; private key, public key, deviceId and, once paired, the
device token with its scopes and the OpenClaw `host:port` it belongs to). Every write is atomic
(temp 0600 + fsync + rename) and every read-modify-write runs under an exclusive `flock` on the
sibling `.openclaw-device.json.lock`, because `fogar-gw onboard` can write it while the gateway
runs; file I/O runs in `asyncio.to_thread`, with one read per connect (identity + token).
`fogar-gw migrate --from-docker` copies it from `DIR/data/` when present (read-only source, 0600,
never over an existing one). Every challenge with a nonce is signed. A stored token for the
configured `OPENCLAW_HOST:OPENCLAW_PORT` is preferred over `OPENCLAW_TOKEN`; on
`AUTH_DEVICE_TOKEN_MISMATCH`/`AUTH_SCOPE_MISMATCH` the gateway drops it (only if the file still
holds that same token: a newer one another process saved meanwhile is kept; audit 3.0 r6, B-r6-3)
and retries once, on a new socket, with the shared token. **`fogar-gw onboard` never uses the stored device token**
(`OpenClawClient(use_device_token=False)`): it tests the token that was pasted, still signing so
pairing is detected.

**Transport and proxies** (observed 2026-11-14, server 2026.10.5): OpenClaw treats a connection
as local only when it arrives over loopback **and carries no forwarded headers**
(`isLocalDirectRequest`); an SSH tunnel is therefore local (no pairing), while any reverse proxy
is not. A request with forwarded headers and no `gateway.trustedProxies` is refused with HTTP 403
("Proxy client attribution is required"), so a plain nginx `location` in front of 18789 does not
work. OpenClaw's own `gateway.tailscale.mode: serve` publishes it on the tailnet over HTTPS (443)
through a separate internal listener, keeping `bind: loopback`; it is reached with
`OPENCLAW_TLS=true` (`wss://<host>.<tailnet>.ts.net:443`) and needs device pairing like any
remote connection.

- **Same token, different scopes (deliberate deviation).** Like the reference client an identical
  token never narrows its stored scopes, but when `hello-ok.auth.scopes` is a strict superset of
  them (an approved scope upgrade can keep the token: `ensureDeviceToken` reuses it when it
  already covers the request) the broader set is stored, so the next `connect` requests it.
  Without `hello-ok.auth.scopes` the scopes are **unknown**: `None` in `GatewayInfo`/
  `OrchestratorAccess`, `null` in the file (never an empty list), «desconocidos» in the CLI.
- **`PAIRING_REQUIRED`** to a connect that carried the device proof raises
  `OrchestratorPairingRequired` (stable code `orchestrator_pairing_required`, in `last_error`;
  `auth_method` says which credential OpenClaw accepted), logs the request id and the approval
  command once per request at WARNING, and the usual reconnect loop keeps retrying until the
  approval. `PAIRING_REQUIRED` or `DEVICE_IDENTITY_REQUIRED` to a connect **without** device proof
  (identity file unusable, or a challenge without nonce) raises
  `OrchestratorDeviceIdentityRequired` (`orchestrator_device_identity_required`, `cause`
  `identity_file_invalid`|`challenge_without_nonce`) and never suggests `devices approve`.
- `/system/state` (`services.orchestrator`), `fogar-gw status` and `fogar-gw doctor` show the
  granted scopes, `admin`, `auth_method` (`shared_token`|`device_token`), `pairing`
  (`unknown`|`not_required`|`paired`|`pending`|`identity_required`) with the request id or the
  `identity_error`, and the deviceId (public: `openclaw devices list` shows it). This is the access
  **now**: a failed connect, a dropped connection and `close()` reset it to `unknown` (keeping the
  deviceId), and doctor then reads the identity file instead.

**Method → scope** (`core-method-policy`, 2026.10.5):

| Method | Scope |
|---|---|
| `chat.send`, `chat.abort` | `operator.write` |
| `chat.history`, `sessions.list`, `sessions.subscribe`, `sessions.preview`, `sessions.describe`, `agents.list`, `config.get`, `config.schema` | `operator.read` |
| `sessions.reset`, `sessions.compact`, `config.set`, `config.apply`, `config.patch`, `agents.create`, `agents.update`, `agents.delete` | `operator.admin` |
| `sessions.patch`, `sessions.delete` | dynamic (depends on the change) |
| `sessions.title.prepare` | `operator.write` |
| `fogar.hello`, `fogar.catalog`, `fogar.nextCall`, `fogar.result` | `operator.write` (registered by the Fogar plugin, not by OpenClaw; see "The Fogar plugin") |

`operator.write` and `operator.admin` also satisfy `operator.read`.

**Session reset policy** (config, not a method): `session.reset: {mode: "daily" | "idle",
atHour: 0–23, idleMinutes}` (host local time; per type/channel in `resetByType`/`resetByChannel`);
the default is `none` (no automatic reset, compaction bounds the context). It is global to every
OpenClaw channel and resets the session under the **same key**.

**The shared token.** `openclaw config get gateway.auth.token` always prints it redacted (also with
`--json`) and does not resolve SecretRefs. The command that shows it is
**`openclaw gateway auth-token --show`** (resolves `gateway.auth.token`, `OPENCLAW_GATEWAY_TOKEN`
and SecretRefs; prints only in an interactive terminal on the OpenClaw host).

**2026-11-26, server 2026.11.7 (read in `dist/gateway-auth-token-*.mjs` and checked live on
mi-servidor).** "Interactive" is `process.stdin.isTTY && process.stdout.isTTY`
(`isTerminalInteractive`); without it the command exits 1 with "Refusing to print the Gateway
token outside an interactive terminal". It also refuses on a host whose config has
`gateway.mode: "remote"`. A SecretRef `{source: "store", provider, id}` (mi-servidor's
`gateway.auth.token`) is resolved through the running gateway (`resolveCommandSecretRefsViaGateway`),
so `~/.openclaw/openclaw.json` never holds the token in clear there; reading that file is not
an option. The output is the token alone on one line (`${token}\n`). With OpenClaw found on
loopback, the interactive `fogar-gw onboard` runs this command itself under a pseudo-terminal
(`cli/verify.read_openclaw_token`: `PATH`, then `~/.npm-global/bin`, then `~/.openclaw/bin`;
15 s; it keeps the last output line and never logs the output). If that fails, or the token it
read does not verify, the wizard shows the command and asks for the token. With `--answers` it
never runs the command.

## Reading sessions: `sessions.list` and `chat.history` (2026-11-14, server 2026.10.5)

**Observed live** against a 2026.10.5 on loopback (`gateway run --dev --auth token --bind
loopback`, connected as `gateway-client`/`backend` with `operator.read`), after creating two
sessions with `chat.send` (no model credentials, so each run failed with `chat` `state:"error"`),
and **read** in the package source (`SessionsListParamsSchema`, `ChatHistoryParamsSchema`,
`deriveSessionTitle`, `docs/gateway/protocol/rpc-session-control.md`). Both are `operator.read`.
The gateway uses them only through `OpenClawClient.request`, which refuses any method outside
`READ_METHODS` (`sessions.list`, `chat.history`): no admin method is called in M19 (5.18 adds the
group methods, see "Session groups"; #451 adds the title ones, see "Conversation titles"). Since #480 it
also allows the four `PLUGIN_METHODS` (`fogar.*`, `operator.write`; see "The Fogar plugin").

**`sessions.list`** — params (closed schema): `limit` (≥1; default bounded, 100 observed as
`limitApplied`), `offset`, `archived` (`false`/omitted = active only, `true`, `"all"`),
`rowMode: "compact"` (drops detail-only fields), `includeDerivedTitles`, `includeLastMessage`,
`agentId`, `search`, and many filters the gateway does not use. Answer:

```json
{"ts": 1794665075306, "count": 2, "totalCount": 2, "limitApplied": 100,
 "hasMore": false, "nextOffset": null, "owners": [], "defaults": {...},
 "sessions": [{"key": "agent:dev:fogar-probe-0001", "agentId": "dev", "kind": "direct",
               "sessionId": "a460a678-…", "createdAt": 1794665068411, "updatedAt": 1794665071133,
               "lastInteractionAt": 1794665068405, "lastActivityAt": 1794665071055,
               "archived": false, "status": "failed", "lastRunId": "5c629a99-…",
               "hasActiveRun": false, "activeRunIds": [], ...}]}
```

- Timestamps are epoch **ms**. Rows carry no title by default; with `includeDerivedTitles: true`
  a row gets `derivedTitle` = `label` ?? external `displayName` ?? `displayName` ?? `subject` ??
  a title derived from the first user message (empty for a short greeting: our probe sessions had
  none). The gateway shows `derivedTitle` ?? `displayName` ?? `label` ?? `autoLabel` (the order OpenClaw's own UI
  uses) and `null` when none; the title is user-derived text: it goes to `/admin` only, never to a
  log. `includeLastMessage` adds `lastMessagePreview` (user text too; the gateway does not ask).
- Archived sessions (OpenClaw archives old ones) are **not** listed unless `archived` is `true` or
  `"all"`; the gateway always sends `"all"` and pages with `offset` while `hasMore`.
- `search` matched a substring of the key (`"fogar-"` found only the M19-style key).

**`chat.history`** — params (closed schema): `sessionKey` (required), `limit` (1–1000),
`offset`, `cursor`, `maxBytes`, `maxChars`, … Answer, oldest first, the last `limit` messages:

```json
{"sessionKey": "agent:dev:3f2b…", "sessionId": "4de1a9e5-…", "hasMore": false,
 "totalMessages": 2, "deltaCursor": "…", "pendingInputs": {...}, "defaults": {...},
 "sessionInfo": {"key": "…", "agentId": "dev", "hasActiveRun": false, ...},
 "messages": [
   {"role": "user", "content": "hola 556666", "timestamp": 1794665071190,
    "idempotencyKey": "c285c151-…:user", "__openclaw": {"id": "…", "seq": 1, ...}},
   {"role": "custom", "customType": "run-failed-before-reply", "display": true,
    "content": "Your request couldn't be completed: …", "timestamp": 1794665071823,
    "__openclaw": {"runId": "c285c151-…", "seq": 2, ...}}]}
```

- `content` is a string for a user message; an assistant message carries parts
  (`[{"type":"text","text":…}, …]`, the same shape as `chat` `message`). The history is
  display-normalised by OpenClaw (directive tags, tool-call XML and silent `NO_REPLY` rows
  stripped). Other roles appear (`custom` notices like the failed run above, tool rows): the
  gateway keeps only `user`/`assistant` with text, as `{role, text, timestamp}`.
- **Tool rows (read in the openclaw 2026.12.5 and 2026.12.17 packages; checked live on green-house,
  2026.12.17, 2026-12-22, #538).** They are kept, not stripped, and come in **two shapes**,
  depending on the runtime that wrote the session:
  - **Embedded runtime** (`clawd/*` models): an assistant row with
    `{"type":"toolCall","id","name","arguments"}` parts and, separately, a row
    `{"role":"toolResult","toolCallId","toolName","isError","content","details","timestamp"}`.
  - **`claude-cli` runtime** (`provider: "claude-cli"`, `anthropic/*` models): **one** assistant row
    per call with `{"type":"toolcall","id","name","arguments","caller"}` (lower case) followed by a
    **part** `{"type":"tool_result","tool_use_id","name","is_error","content"}` in the same row; the
    row has no text and `stopReason: "toolUse"`. The `content` can be non-text blocks
    (`{"type":"tool_reference","tool_name"}`), so a step may have no output.

  OpenClaw reads both case-insensitively (`dist/tool-content-*.mjs`): call types `toolcall`,
  `tool_call`, `tooluse`, `tool_use`; result types `toolresult`, `tool_result`; ids from `id`,
  `tool_call_id`, `toolCallId`, `tool_use_id`, `toolUseId`; error flag `isError ?? is_error`. The
  gateway does the same. Before #538 it matched `toolCall` exactly and read results only from
  `toolResult` rows, so replies of `claude-cli` sessions came back with no `steps` (#538). A row
  with `role: "custom"` that carries `toolCall`/`toolResult` parts also exists (`display: true`); the
  gateway ignores it. `timestamp` is when the result was emitted, and there is no reliable start
  time, so the history has no step durations. Rows with `display: false` are hidden. Newer servers
  also send a top-level `activity: [{messageId, items: [{toolCallId, name, status, title, meta, …}]}]`,
  already paired; `title`/`meta` may carry argument-derived text. There is no param to include or
  exclude tools (`toolResultMaxChars` only truncates). The gateway reads the `messages` path only
  (`history_messages`): each assistant reply gets `steps: [{name, state, detail, input, output, at}]`,
  with `name` through `safe_tool_name`, `failed` when the result is an error, `arguments` (or `input`;
  a JSON string is parsed, any other string kept as text) giving `detail` and `input`, and the text
  blocks of the result `content` giving `output`, clipped by the gateway (200/4000/8000
  characters; `toolResultMaxChars` is not sent, the minimum server may not know it). `at` is how
  much of the row's text came before the call (UTF-16 units), and the steps of a row with no text
  move to the next row that has some, at 0. They go to the client only, never to a log. Still to
  check live: that the 2026.6.11 minimum has the same rows, and that the text parts and call parts
  of one row come in the order they were produced (a `claude-cli` row only has one call). Also not
  seen live and not read: a `tool_result` part inside a `user` row (the Anthropic API shape); the
  gateway skips it, and the `role == "user"` row also clears the steps still waiting for a reply
  with text.
- **A key with no session is not an error:** `ok:true` with `messages: []`, `totalMessages: 0` and
  a `sessionInfo` for that key (`updatedAt: null`). An unknown conversation is the gateway's 404,
  never OpenClaw's.
- **Agent ids** (read in `dist/agent-id-*.mjs`, 2026.10.5): `VALID_ID_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/i`,
  canonical form lower-case; anything else is normalised (invalid runs → `-`) or falls back to
  `main`. The gateway validates `DEFAULT_AGENT` and a client's `default_agent`/`allowed_agents`
  with the same pattern (`core/session_key.AGENT_ID_PATTERN`): a `:` or a space would also break
  the `agent:{agent}:fogar-{id}` key.
- An archived session's history is served and leaves it archived (seen live 2026-12-28, 2026.12.22; see
  "Archived and deleted sessions"). Not checked live: one moved to cold storage, and the `deltaCursor` catch-up. The gateway does not use the cursor.

## C3 queue behaviour and failure fields (2026-11-23, server 2026.11.7)

Observed live on mi-servidor (OpenClaw 2026.11.7, loopback, connected as `gateway-client`/`backend`
with the shared token, the gateway's device identity and `caps: ["chat-queue-status"]`) with
throwaway keys `agent:e2e:fogar-probe-<uuid>` (agent `e2e`; this server has no `main` agent),
capturing raw frames below `FrameDispatcher`; structure only, no text recorded. Read in the package
source (`dist/`) where noted. Basis for 5.0 PR 2 (#406) and #397.

### Breaking change — 2026.11.7 (2026-11-23)

These observations contradict rules stated earlier in this file:

1. **A run drained from OpenClaw's queue sends no `agent` lifecycle `phase:"start"`.** An `agent`
   `stream:"error"` `data {reason: "seq gap", expected, received}` arrives in its place (seen
   twice). "Only `stream:"lifecycle"` opens … a push" (see "`agent` events of streams other than
   `lifecycle`") no longer holds for these runs: a turn or push must open on the first event of
   its `runId`, not on `start`.
2. **The `chat` `final` of a queued or absorbed run carries no `message`.** The text arrives only
   in the deltas (queued run), or under the absorbing run's `runId` (steered run). "Breaking
   change — OpenClaw 2026.10.5" ("`final` carries the full text") holds only for a run that
   started normally.
3. **`activeRunIds` / `hasActiveRun` include queued runs**, not only running ones (`sessions.list`
   and `sessions.changed`: `[B, C, A]` while only A ran). They do not mean "running".

**Stop-point verdicts:**

- **Steer:** a message absorbed by `steer` can be detected **only after it is absorbed**, never at
  `chat.send` (the ack is `status:"started"` in every case). See "mode `steer`" below.
- **#397:** **agent missing/forbidden has no structural field.** `chat.send` is refused with
  `res ok:false` `INVALID_REQUEST`, carrying only `code` and `message`. The other four cases do
  have fields: see "Failure fields over the WebSocket".

### Queue mode: where it comes from and how to read it

- Modes (`QUEUE_MODES`): `steer`, `followup`, `collect`, `interrupt`. Resolution: per-session
  override (`/queue <mode>`) → `messages.queue.byChannel.<channel>` → `messages.queue.mode` →
  default **`steer`**. mi-servidor sets nothing, so every session is `steer`.
- **Read it with `sessions.list`:** each row has `queueMode` (the session override, `null` if none)
  and `effectiveQueueMode` (resolved). Observed `null`/`steer` on a fresh session, then
  `followup`/`followup` right after `/queue followup`.
- `/queue followup` sent as a `chat.send` message is a command: ack `status:"started"`, then at
  once a `chat` `final` with a `message` (the command's reply) and **no** lifecycle, status or
  `agent` events. Two `session.message` (user, assistant) are appended to the transcript.
- `chat.send` also accepts a per-message `queueMode` param (`ChatSendParamsSchema`, read in the
  source; not tried live).

### `chat.send` while a run is active, mode `steer` (the default)

B was absorbed (the sequence below) in both runs where A was still working when B arrived:
one where A used a tool (`read`, B sent at A's first tool event), and one without tools (B sent
at A's `chat` `status` `starting_model`). In a third run without tools, B was sent at A's first
delta and arrived while A was already finishing. That B was **not** absorbed: it ran as its own
turn after A, like a followup (see below: no `start`, a `seq gap` notice, a `final` without
`message`).

Run A is active, B is sent:

1. B's ack: `res ok` `{runId: B, status: "started"}` — **identical to a normal start**; nothing in
   the ack says it will be steered.
2. `sessions.changed`: `activeRunIds: [B, A]`.
3. When A reaches a runtime boundary (after a tool result, or after the model call), B's user
   message is appended: `session.message` `role:"user"`, `messageId` M, no `runId`,
   `message.idempotencyKey` = `"<B>:user"`. **The same `messageId` comes again** a few ms later
   with `message.__openclaw.steerTargetRunId: A` (the run that absorbed it); `activeRunIds` is
   back to `[A]`.
4. `chat` `final` for B: `{runId: B, seq: 1, sessionKey, state}` — **no `message`, no `agentId`,
   no `stopReason`**. B has no lifecycle, status, delta or tool events at all.
5. **The answer to B comes under A's `runId`:** A keeps streaming (another `agent` `phase:"model"`,
   deltas, then `finishing`, `end`) and the assistant message after B's has `__openclaw.runId: A`.
   A's `final` carries the whole reply.

So a steered message is recognisable on the wire, though only once it is absorbed, not at
`chat.send`: (a) `session.message` with `__openclaw.steerTargetRunId` = the active run, linked
to B by `idempotencyKey` `"<B>:user"`; (b) B's terminal `chat` `final` is `seq: 1` with no
`message` and no prior event of B. Before that, B looks the same as a queued message (see below).

**The text of the absorbing run (2026-11-28, server 2026.11.7, deduced from what the web panel
showed, frames not captured):** A's run then carries two assistant messages, and A's `final`
`message` holds both joined by `"\n\n"` (A's answer, then B's), unlike a tool run, whose `final`
holds only the last message. Whether B's answer began with a `message` snapshot or only with
`deltaText` appends is not known (both give the same screen).

**Seen again live (2026-11-28, panel, not captured), every time:** OpenClaw stops sending the
deltas of A's first message when it absorbs B. The live text of A stops after a few words; the
rest of A comes only in A's `final` (joined with B's answer) and in `chat.history`.

How the gateway reacts (`ChatTextTracker`): an assistant message starts when the steer mark
names the run whose turn is open here (`new_message()`, from `_absorb`), or when a `delta` brings
a `message` snapshot without `replace` that continues neither the current message nor everything
emitted. A new message is emitted as `"\n\n"` plus its text; a snapshot that still continues
everything emitted is not separated. Once a run had two messages, a `final` that matches nothing
is not emitted again (fixed INFO line, no text): nothing is ever repeated, also for voice.

**Completing A's first message (assumption, not confirmed on the wire).** The transcript ends up
A, A's answer, B, B's answer, so the gateway assumes that A's answer is appended, as an
`assistant` `session.message` with `__openclaw.runId: A` and its whole text, **before** B's user
`session.message` with the steer mark (the steps above never mention that message).
The channel (`ConversationChannel._complete_message`) uses it only while the run's turn is open here,
another run of the channel is still `queued` (what `steer` can absorb) and no second message
started: the tail it adds to what was streamed goes out then (`ChatTextTracker.complete`), so
A comes out whole before B's `delivered` and B's answer. Arriving after the mark, or not at all,
it changes nothing (A stays cut until `chat.history` is read again). DEBUG lines (`mensaje
completado tail_len=…`, `mensaje de asistente tras otro mensaje, ignorado`) tell which order
OpenClaw used.

### `chat.send` while a run is active, mode `followup`

Session in `followup` (via `/queue followup`); A running, then B and C sent back to back:

- Acks: `{runId, status: "started"}` for both. Again no "queued" marker in the ack. (Only one ack
  carried `messageSeq`: the first send after `/queue` on an existing idle session; first sends on
  fresh sessions and the queued ones did not. Do not rely on it.)
- **No `session.message` for B or C while they wait.** `sessions.list` row: `hasActiveRun: true`,
  `activeRunIds: [B, C, A]` (queued runs are listed as active).
- **`chat.history` shows them:** `pendingInputs` = `{items, total, queuedCount}`; each item
  `{id, acceptedAt, state: "queued", message, runId, queued: true}` (`runId` = the `chat.send`
  runId); the answer also has `inFlightRun` while A runs. This is the usable "pending" source.
- **`chat.abort {sessionKey, runId: C}` while C waits:** `chat` `state:"aborted"`
  `stopReason:"rpc"` (`seq: 1`) for C, `agent` lifecycle `phase:"end"` with `aborted: true`,
  `status: "cancelled"`, `providerStarted: false`, then `res ok {ok, aborted: true, runIds: [C]}`.
  **A is not touched** (keeps streaming to its `final`), C never runs, and `pendingInputs` keeps
  it as `state: "cancelled"` (`queuedCount: 0`).
- After A's `final`, **B runs as its own turn under its own `runId`**: `session.message` of B's user
  message (`status` `queued`, then `running`), `agent` `run_status`, `chat` `status`
  `starting_model`, lifecycle `model`/`finishing`/`end` (`completionSource: "reply-dispatch"`),
  deltas, and a `chat` `final` **without `message`** (text only in the deltas).
- **B's `agent` lifecycle `phase:"start"` did not reach us:** instead `agent` `stream:"error"`
  `data {reason: "seq gap", expected: 3, received: 4}` (OpenClaw's own seq-gap notice,
  `server-chat-*.mjs`). Same for a run that started right as the previous one ended in `steer`
  mode. A queued run must not depend on `start` to open a turn (this also affects today's push
  path: `FrameDispatcher` opens a push only on lifecycle `start`).
- The queue notice (`broadcastChatQueueNotice`, a `chat` `delta` with a `text`, only to clients
  that declare the `chat-queue-status` cap) is sent only for an explicit `/followup <msg>` or when
  the queue is full (read in the source); it was not seen here. It carries text only, no marker.
- Not tried: `collect` and `interrupt`.

### `session.message`

Arrives when a message is **appended to the transcript**, not when `chat.send` is accepted: for a
message sent to an idle session right after the ack (`status` `queued`, then again `running`);
for a steered one only when it is injected (1 s and 5.6 s after its ack in the two runs); for a
queued followup only when its turn starts. The same `messageId` can arrive two or three times
(status updates, `steerTargetRunId` added): dedupe by `messageId`. It is not a "pending" signal;
`chat.history` `pendingInputs` is.

### Stable message ids (`chat.history` vs `session.message`)

- A `chat.history` message has **no top-level `id`/`messageId`**. Its id is
  `message.__openclaw.id` (string) with `__openclaw.seq` (integer); assistant rows also carry
  `__openclaw.runId`, user rows `__openclaw.idempotencyKey` (`"<runId>:user"`).
- They are the same ids as `session.message`: `messageId` = `__openclaw.id` and `messageSeq` =
  `__openclaw.seq` for every history message (10/10 across two sessions, including a steered one).

### Failure fields over the WebSocket (#397)

**`chat` `state:"error"`** (closed schema `ChatErrorEventSchema`): `runId`, `sessionKey`, `seq`,
`agentId`, `errorMessage` (text: never forward or log), `stopReason?`, `suppressErrorNotice?`,
`message?`, `usage?`, and two structural fields:

- `errorKind?` — enum `refusal`, `timeout`, `rate_limit`, `context_length`, `state_contention`,
  `unknown`. Derived from the run's terminal `errorKind`, else from the error: `rate_limit` covers
  failover reasons `rate_limit` and `overloaded`, `context_length` covers `context_overflow`.
- `errorDetail?` — closed object, every field optional: `provider`, `model`, `failoverReason`,
  `providerRuntimeFailureKind`, `providerErrorCode`, `providerErrorType`, `httpStatus` (100–599),
  `providerErrorMessagePreview` (text: never forward or log). Projected from the `agent` error's
  `errorObservation`.

**`agent` lifecycle `phase:"error"`** `data`: `error` (text), `startedAt`, `endedAt`,
`executionSettled`, and optionally `errorObservation` (same keys as `errorDetail`), `stopReason`,
`timeoutPhase`, `aborted`, `providerStarted`, `livenessState`, `replayInvalid`, `terminalReceipt`,
`terminalReply`. **`agent` lifecycle `phase:"fallback_step"`** `data`: `fallbackStepFromModel`,
`fallbackStepToModel?`, `fallbackStepFromFailureReason?` (a failover reason),
`fallbackStepFromFailureDetail?` (text), `fallbackStepChainPosition?`, `fallbackStepFinalOutcome`
(`succeeded`, `next_fallback`, `chain_exhausted`).

Enumerations (read in the source):

- `failoverReason` (`FAILOVER_REASONS`): `auth`, `auth_permanent`, `format`, `rate_limit`,
  `overloaded`, `billing`, `server_error`, `timeout`, `tls_certificate`, `context_overflow`,
  `model_not_found`, `session_expired`, `empty_response`, `no_error_details`, `unclassified`,
  `unknown`.
- `providerRuntimeFailureKind`: `auth_invalid_token`, `auth_refresh`, `auth_scope`, `dns`,
  `empty_response`, `gateway_storage`, `no_error_details`, `proxy`, `refresh_contention`,
  `replay_invalid`, `sandbox_blocked`, `schema`, `timeout`, `unclassified`, `upstream_html`.
- `providerErrorType` is the provider's own error type (redacted, free-form); `httpStatus` an int.

Observed live: a `chat.send` with `timeoutMs: 50` → `agent` `phase:"error"` with
`timeoutPhase: "provider"`, `providerStarted: true`, `aborted: false`, `livenessState: "paused"`,
no `errorObservation`; then `chat` `state:"error"` with `errorKind: "timeout"` and no `errorDetail`.
The other cases were not provoked live (they need a broken credential, quota or model).

How the five #397 cases map (every field is optional, so a classifier needs an `unknown` fallback):

| Case | Structural signal |
|---|---|
| Auth failed (expired/invalid key) | `errorDetail.failoverReason` `auth`/`auth_permanent`/`session_expired`, or `providerRuntimeFailureKind` `auth_invalid_token`/`auth_refresh`/`auth_scope`, or `httpStatus` 401/403; also `fallback_step.fallbackStepFromFailureReason` (the 2026-11-01 no-credentials failure had a `fallback_step` but no `errorObservation`, so read both) |
| Model unavailable, no fallback | `failoverReason` `model_not_found` (also `fallback_step.fallbackStepFromFailureReason`), with `fallbackStepFinalOutcome: "chain_exhausted"` when there was a chain |
| Rate limit / quota | `errorKind: "rate_limit"`, or `failoverReason` `rate_limit`/`overloaded`/`billing`, or `httpStatus` 429/402 |
| Timeout | `errorKind: "timeout"` (seen live), `failoverReason`/`providerRuntimeFailureKind` `timeout`, `agent` `timeoutPhase` |
| Agent missing/forbidden | **not a run error:** `chat.send` is refused before any run with `res ok:false` `error.code: "INVALID_REQUEST"`, `error` keys `code` and `message` only (no `details`, no `retryable`); seen live for an unknown agent id. Only the code is structural: OpenClaw gives no field that tells this case apart; the gateway's own context (`agents.list` roster, `resolve_agent`) does |

How the gateway reacts (#397, `src/fogar_gateway/services/openclaw/failures.py`,
`classify_failure`): it reads only the structural fields above, never `errorMessage`, `error`,
`providerErrorMessagePreview` or `fallbackStepFromFailureDetail`. First match wins:
`failoverReason` → `providerRuntimeFailureKind` → `httpStatus` (of `errorDetail`, or
`errorObservation` in an `agent` error) → `errorKind` → a non-empty `timeoutPhase` → the
`fallbackStepFromFailureReason` of the run's last `fallback_step` (forgotten when a step ends
`succeeded`). The dispatcher hands a lifecycle `fallback_step` to the normal turn of its run (or to
the open push). Codes: `auth`/`auth_permanent`/`session_expired`, `auth_invalid_token`/
`auth_refresh`/`auth_scope`, 401/403 → `orchestrator_auth_failed`; `model_not_found` →
`orchestrator_model_unavailable`; `rate_limit`/`overloaded`/`billing`, 429/402, `errorKind`
`rate_limit` → `orchestrator_rate_limited`; `timeout` (any of the three), `timeoutPhase` →
`orchestrator_timeout`; anything else (`refusal`, `context_length`, `state_contention`,
`unknown`, a new value, a wrong type, nothing) → `orchestrator_error`. A bare `res`
`INVALID_REQUEST` stays `orchestrator_error`: the agent case is decided by the gateway before
`chat.send` (`orchestrator_agent_unavailable` when the session's agent left the device's
`allowed_agents`, checked per turn; the roster is checked only at the handshake, for an
explicitly requested agent, as `resolve_agent` does; the handshake keeps its 4020/4021 closes and
`/v1` its 403).

### How the gateway reacts (5.0 PR 2b.1, 2026-11-24)

`src/fogar_gateway/services/channel.py` (`ConversationChannel`), `services/openclaw/client.py`
(`send`, `abort_run`), `services/openclaw/dispatcher.py`:

- **No abort before `chat.send`.** A WebSocket message is a plain `chat.send` (no `queueMode`:
  the per-message param is still untried live); during a turn it waits in OpenClaw's queue. The
  ack's `runId` is the message's id. Only `cancel`, a `send` with `interrupt` and `withdraw`
  abort, each with `chat.abort {sessionKey, runId}` (only that run; the gateway tombstones it
  first, so its `aborted`/lifecycle `end` are dropped). The WebSocket path never aborts the
  whole key: a push without `runId` is only cut on the gateway's side (WARNING, nothing sent),
  because `chat.abort` of the key would also take the queued messages. `/v1`
  (`stream_response`, until 2b.3) still sends a whole-key `chat.abort` when it gives up.
  (Since 2b.3 nothing does: see "5.0 PR 2b.3".)
- **A run opens its turn on its first event**, not on lifecycle `start`: `chat` status, delta,
  tool or an `error`, a `final` that carries text, `agent` lifecycle `start`/`model`/
  `fallback_step` or a `run_status`. The `seq gap` `agent` `stream:"error"` opens nothing (it
  only shows the run alive). A `final` without `message` closes the turn with the text the
  deltas already brought (`ChatTextTracker`).
- **Origin before the ack:** while a `chat.send` of the channel waits for its ack, frames of a
  `runId` nobody knows yet are held by the channel (every `agent` stream too: a `run_status`
  or a lifecycle `model` may be the run's first event); the ack says whose they are, and what
  is still unowned is a push, through the same filters as any push (#112, #130). A send
  cancelled or failed before its ack releases what was held. (Lifecycle `start` still opens a
  push for a run the channel does not know: removing that rule is 2b.2.)
- **Not yet (2b.2):** a steered run (`session.message` `steerTargetRunId`) is only recognised by
  its `final` `seq: 1` without `message` and without prior events: the message turns
  `delivered` and no turn opens; `session.message` is still ignored, and `pendingInputs` is not
  re-read on reconnect. (Done in 2b.2, next section.)

### How the gateway reacts (5.0 PR 2b.2, 2026-11-24)

`services/channel.py`, `services/openclaw/dispatcher.py` (`push_route`),
`services/openclaw/reconnecting.py` (`on_connected`). No server change; tested against the
fake's copies of the sequences above (`tests/unit/test_channel_runs.py`), not live.

- **`session.message` is read**, only `role:"user"` and only its ids: it goes to its key's
  channel, in order with the frames (held with them while a `chat.send` waits for its ack).
  Copies of one message are not dropped as duplicates: each updates what is known by OpenClaw's
  `messageId` (`oc_message_id` in the code; `__openclaw.id` when `messageId` is missing). The
  link to the `chat.send` (`idempotencyKey` `"<runId>:user"`, read from `message`,
  `message.__openclaw` or the payload) is remembered per `oc_message_id`, because `steer`'s mark
  (`message.__openclaw.steerTargetRunId`) may come on a copy without it. A mark naming another
  run makes the message's run **absorbed**: its message turns `delivered` for every session
  (once), it never opens a turn of its own, and the active turn keeps its sender and audio. Its
  `final` `seq: 1` without `message` then just ends it; if that `final` never comes, it ends with
  the turn that absorbed it. The content is never read or logged.
- **The terminal of a run that never opened its turn** (a queued or absorbed message): a `final`
  without text opens nothing (its message `delivered` if it was pending: absorbed, or empty); a
  `final` with text (the reply to a `/queue …` command) opens, emits it and closes at once; an
  `aborted` opens nothing (`withdrawn` if pending); a `chat` `error` **or an `agent` lifecycle
  `error`** opens and closes with its `TURN_ERROR` (classified, #397), so a failing pending
  message does not vanish (a later `chat` `error` of the same run is dropped). With its turn
  open, a run still waits for its `chat` `error` (with `errorKind`) after a lifecycle `error`.
  What would open a turn waits while another turn is open (one at a time); what opens nothing
  happens at once.
- **A push opens on its run's first event**, not only on lifecycle `start`: a `chat` status or
  delta, a `session.tool` start/result, an `agent` lifecycle `start`/`model`/`fallback_step` or
  a `run_status` (`push_route` is the single mapping, also for frames released after an ack). A
  terminal `chat` never opens one (#109), the `seq gap` `agent` `stream:"error"` opens nothing
  (DEBUG only), nor do `item`/`tool`/`assistant`… streams. Once lifecycle `end`/`error` closed a
  push, a late `run_status`/`model`/phase/delta of its run opens nothing; only a new lifecycle
  `start` of it does (#84). Still: tombstones (#285), #112 (no push opens while a /v1 turn holds
  the key; for the openers other than `start` it is checked when the channel's worker handles
  them), #130 S3b, startup phases of a run kept while another push is open (#254). During a user
  turn a push's opener waits for that turn to end.
- **Reconnect and `pendingInputs`.** When the connection drops, a run with its turn open (or with
  frames already waiting for one) ends at once with `orchestrator_disconnected`, as before; an
  absorbed one just ends; one still in OpenClaw's queue without a turn is kept **unconfirmed**
  (its message stays `pending`). When `ReconnectingOpenClawClient` connects again it calls
  `on_connected` → `ChannelHub.reconnected`: every channel with subscribers or unconfirmed runs
  reads `chat.history` (`{sessionKey, limit: 1}`, a `READ_METHODS` read) and keeps pending the
  unconfirmed runs whose `runId` is in `pendingInputs.items[]` with `state:"queued"` (or
  `queued: true` without `state`) or is the `inFlightRun` (`{runId}` or a bare id: **its shape
  was not seen live**, read defensively). The rest, or all of them when the read fails or has no
  readable `pendingInputs`, end with `orchestrator_disconnected` (each its own pair: delivered,
  turn_start, TURN_ERROR, turn_end). (Since 2026-11-25 the unlisted ones are re-read for a
  while instead: see "How the gateway reacts (2026-11-25, after the two restarts)".) Without a
  reconnection within `RECONNECT_GRACE_S` (15 s then, 45 s now,
  `services/channel.py`) they end the same way. A frame of an unconfirmed run confirms it. Items
  the channel does not know (another client's, a /v1 one) are ignored. Only counts and ids are
  logged.
- **An open push's frames are not held behind a slow ack:** a frame of the open push's run
  (known not to be the sender's) goes straight to the push, so its #286 clock keeps seeing
  progress while a `chat.send` waits for its ack; one with an earlier frame of its run still
  held waits behind it (order first), and its arrival still counts as the push's progress.
- **Runs failed after a drop are aborted:** each one the reconnection (or `RECONNECT_GRACE_S`)
  fails, and each one whose open turn the drop itself failed, is tombstoned and `chat.abort`ed by
  its `runId`: at once when connected, on the next reconnection otherwise, so it does not go on
  running (tools, side effects) after its client was told it failed. A channel with an abort
  still promised for the next reconnection is not idle (it is not forgotten). The reconnection
  is handled by each channel's worker, behind the drop.
- **#112 is now partly checked in the channel's worker:** for push openers other than
  lifecycle `start`, "a /v1 turn holds the key" is read when the worker handles the frame, so
  a frame of a /v1 run handled after /v1 unregistered may open a push. 2b.3 moves /v1 into the
  channel and reworks this (next section).
- **Withdraw vs. steer race (inherent):** OpenClaw tells that it absorbed B only afterwards (its
  `session.message`). A `withdraw` of B in between finds it pending, aborts it (OpenClaw has
  nothing left to abort) and announces `withdrawn`, while B's answer arrives inside A's turn.

### How the gateway reacts (5.0 PR 2b.3, 2026-11-24)

`src/fogar_gateway/api/openai_routes.py`, `services/channel.py` (`send_exclusive`). No server
change; tested against the fake in `steer` mode (`tests/integration/harness/test_v1_channel.py`),
not live.

- **`/v1` goes through its conversation's channel.** Its run is one of the channel's runs (a
  `RunInfo` like a WebSocket message's), so its frames reach the channel by `runId`
  (`take_frame`); `stream_response`, the per-key turn registration in `TurnRegistry`
  (`register`/`deliver_by_session`/`blocks_push`) and the dispatcher's `/v1` paths (including
  the separate `fallback_step` path, #397) are gone. `TurnRegistry` keeps only the tombstones
  (#285).
- **`queueMode` untested live; the gateway waits instead.** `/v1` (Home Assistant) must get the
  answer of its own run, never a reply folded by `steer` into someone else's run, nor someone
  else's message folded into its own. The per-message `queueMode: "followup"` would say that to
  OpenClaw, but it was only read in the source, never tried: `chat.send` still carries no
  `queueMode`. The channel guarantees it instead: a `/v1` message takes the channel's send lock,
  waits until the channel is calm (no open turn, no unfinished run of the channel's own —
  queued, running or absorbed —, no `chat.send` waiting for its ack, nothing deferred or still
  queued for the channel's worker), sends, and keeps the lock until its run ends. WebSocket
  sends and other `/v1` messages that arrive meanwhile wait behind it in arrival order (their
  `message` goes out once they are sent): a WebSocket message sent during `/v1`'s run would be
  steered into it and change `/v1`'s answer. Residual risk: a push (a run nobody sent) that
  starts after `/v1`'s `chat.send` is OpenClaw's to order; the gateway cannot hold it back.
- **Subscribers see it like any message:** its `message` (`from.source: "device"`, the caller's
  client id and name; the trusted-origin caller without a client row uses `device_id: "ha"`,
  name `Home Assistant`, on a channel of its own key `agent:{agent}:ha` that no session can
  attach to) and its turn (`turn_start.by` = that device), with no audio for anyone. The turn
  counts in its conversation on the `chat.send` ack, as before.
- **Ending:** the run's terminal ends it as for any channel run (`final`, `error` classified
  #397, `turn_timeout` after `TURN_TIMEOUT_S` without progress, `orchestrator_disconnected`).
  A Home Assistant client that leaves (or a timeout) aborts only its run, `chat.abort
  {sessionKey, runId}` (tombstoned first); the whole-key `chat.abort` is gone from the
  gateway. A client `cancel` from a WebSocket session stops `/v1`'s turn like any other:
  `/v1` answers 502 `turn_cancelled`. Two `/v1` requests on one conversation no longer get
  409 `turn_in_progress`: the second waits for the first.
- **Review fixes (2026-11-24):** a WebSocket session never stops reading while its `send`
  waits behind `/v1` (its sends go out from a per-session task, in order), so its `cancel`
  stops `/v1`'s turn at once and a `send` with `interrupt` cuts it at once (`chat.abort` by
  `runId`) before going out. The wait for calm (lock included) is capped at `TURN_TIMEOUT_S`
  → `turn_timeout`, nothing sent. A `/v1` run that ends without ever opening its own turn —
  `steer` folded it into a run that started after its `chat.send`, e.g. a push; OpenClaw only
  says so afterwards (`steerTargetRunId`, or the `final` `seq: 1` without `message`) — is
  answered 502 `turn_absorbed`, never an empty 200; cutting such an absorbed run neither
  announces `withdrawn` nor aborts anything. `chat.send` is shielded: a sender that leaves
  before the ack (a `/v1` client gone, a WebSocket session closing) leaves the ack to the
  channel, which tombstones and `chat.abort`s that run by its `runId` when it arrives; frames
  held for it until then are dropped, never handed to a push.
- **Second and third review rounds (2026-11-24):** «send now» cuts once (what is open when it
  is read; the send itself carries no second `chat.abort`). A client `cancel` read right after
  a `send` stops that message only when nothing is ahead of it (no open turn, no unfinished
  run of the channel): before its `chat.send` it is not sent; in `chat.send` its run is
  aborted by `runId` on the ack and never announced — **OpenClaw still has it in
  `chat.history`** (the user message was appended), only no session ever saw it. With
  something ahead the cancel stops that and the message stays queued. Whether "a /v1 message
  is ahead" (the session's waiting sends then stay) is decided by a counter of `/v1` messages
  waiting or running in the channel: approximate in the moments one starts or ends.

### How the gateway reacts (5.0 PR 2b, final review, 2026-11-25)

- **Between two turns** the next queued run is still `pending` for the gateway until its first
  event, though OpenClaw is already running it: a client `cancel` (or a `send` with
  `interrupt`) with no turn open now aborts that head run by `runId`, pending or delivered,
  and its `message` becomes `withdrawn`. `withdraw` still takes only pending messages.
- **A channel's own runs are remembered once they end** (`TurnRegistry.finish_run`, as long as
  a tombstone): the dispatcher drops their late frames (a `run_status`, a stray delta) before
  routing, so they never open a push, even after the channel was dropped (a trusted-origin
  `/v1` channel nobody subscribes to is dropped as soon as its run ends).
- **`TURN_QUEUE_MAX`:** a run whose frames do not fit (held before its ack, or waiting for the
  open turn) fails with `TURN_ERROR internal_error` and is aborted by `runId`; a frame that ends
  a run or a push is never dropped.
- **Untested idea (not relied on):** the live capture shows the `chat.send` user message's
  `idempotencyKey` as `"<runId>:user"`, so OpenClaw may be using the `idempotencyKey` the
  gateway sends as the run's `runId`. If a live check confirms that `runId == idempotencyKey`
  for every `chat.send` (queued and steered ones included), the gateway would know a message's
  run before the ack and the held-frames logic (decision 3: frames of unknown runs held while a
  `chat.send` waits for its ack) could be simplified or removed. (Confirmed live on 2026-11-25
  for the cases tried: see "Live check of 5.0", next section.)

## Live check of 5.0 (2026-11-25, server 2026.11.7 `e31bbf0`)

Observed live on mi-servidor: OpenClaw 2026.11.7 (`e31bbf0`) on loopback with the shared token
(`pairing=not_required`, so no device was paired); the `next/5.0` gateway (`13e1ab5`) on a
throwaway base on port 8014, agent `e2e`, protocol-5 WebSocket clients and `/v1`. Raw frames were
recorded by a second `OpenClawClient` (structure only: types, ids, states, lengths). No text or key
recorded.

### `runId` == `idempotencyKey` (confirmed)

For every `chat.send` tried, the ack's `runId` was exactly the `idempotencyKey` sent:

- a send to an idle session;
- a send while another run was active, later absorbed by `steer`;
- a send with `queueMode: "followup"`.

The user `session.message` carries `"<runId>:user"`, in both `message.idempotencyKey` and
`message.__openclaw.idempotencyKey`. Not tried: `/queue` commands, sends from other clients,
cron runs (their user message has no `chat.send`).

### `chat.history`: `inFlightRun` and `pendingInputs`

- **`inFlightRun` arrives**, but only while a run of the key is active; an idle key's answer has
  no `inFlightRun` key. Shape: `{runId, text, startedAt, events}`.
  - `text` is the reply so far (agent text: never log it).
  - `events` holds the run's latest `agent` events, each
    `{runId, seq, stream, ts, data, sessionKey, agentId}`.
  - The gateway's defensive read (`{runId}` object) matches.
- **`pendingInputs.items[]`** is `{id, acceptedAt, state, message, runId}`.
  - No `queued` field was seen.
  - The item `id` is the `messageId` of that user message's later `session.message`.
  - A message waiting under `steer` is listed too (`state: "queued"`) until it is absorbed.
- **`queuedCount` stayed 0** while one item was `state: "queued"`, in both `steer` and
  `followup`. Do not rely on it: read the items.

### `steer` (the default): confirmed, with timing

The sequence in "mode `steer`" above was reproduced with a single long model call (about 12 s,
no tools) and B sent 3 s after A's `starting_model`:

1. B's ack is `started`; `activeRunIds` is `[A, B]`.
2. Nothing more about B until A's model call ends.
3. Then B's user `session.message` arrives, again with `steerTargetRunId: A`.
4. B's `final` arrives (`seq: 1`, no `message`).
5. A makes a second model call (another lifecycle `model`) and its `final` carries the whole
   reply.

**B is absorbed only at a model-call boundary.** During one long generation it stays pending (in
`pendingInputs`) for as long as the call lasts.

Through the gateway: both sessions saw B `pending`, then `delivered` at the absorption. B had no
turn of its own, and A's turn ended `done` in both sessions.

### Per-message `queueMode: "followup"`: works (first live try)

`chat.send` with `queueMode: "followup"`, on a session whose effective mode is `steer`, while
run D was active:

- **Accepted:** ack `started`, no error.
- **Waited:** C sat in `pendingInputs` with `state: "queued"`.
- **Ran as its own run after D's `final`, never absorbed:**
  - user `session.message` `queued`, then `running`;
  - `run_status`;
  - `agent` `stream:"error"` `seq gap` in place of lifecycle `start`;
  - its own deltas;
  - a `final` without `message`.

So the per-message parameter works on 2026.11.7. The gateway still never sends it: `/v1` waits
for a calm channel instead (5.0 PR 2b.3), which also held live.

### Cron reminders: the reply comes only as a `session.message` (affects push)

- **`openclaw cron add --session-key K` does not run in K.**
  - The run goes to `agent:<agent>:cron:<jobId>` and `…:cron:<jobId>:run:<uuid>` (isolated).
  - Those keys are unindexed, so it reaches no client. That is expected.
- **`--session session:K` runs in K.**
  - Frames: `run_status`, lifecycle `start`/`model`/`finishing`/`end`, and a `chat` `final`
    **without `message`**.
  - **No `chat` delta and no `assistant` stream.**
  - **The reply arrives only afterwards**, as a `session.message` `role: "assistant"`:
    - `status: "done"`;
    - `message.openclawAutomation` present;
    - `__openclaw.idempotencyKey` `"cron-current-completion:cron:<jobId>:<ts>"`;
    - **no `__openclaw.runId`**.
- **Gateway effect, as tested live (fixed the same day, below).**
  - The push opened on the run's first event and closed on its lifecycle `end` with **no
    `token`**: an empty `turn_start`/`turn_end` `done`.
  - The notify device's TTS opened with 0 characters, so **nothing sounded**.
  - The gateway ignored `assistant` `session.message`.
- **How the gateway reacts now** (`services/channel.py`; tested against the fake with the live
  sequence, then live the same day: the reply came 0.2 s after lifecycle `end`, the attached
  session and the notify device got its text, and only the notify device got audio; since
  2026-11-28 the end is decided by OpenClaw's signals, never by a fixed wait):
  - The dispatcher hands an `assistant` `session.message` to its key's channel, like a `user`
    one, in order with the frames. Its text is never logged.
  - **A push ends when its answer is complete**, whatever the order of its frames:
    - with text in `chat` (deltas or a snapshot): on its `chat` `final`, before or after its
      lifecycle `end` (a run launched with `openclaw agent --session-key …` sends `end` before
      its last deltas and its `final`, live 2026-11-28), after the tail the `final` brings;
    - without text in `chat` (a cron: no delta, a `final` without `message`): on the
      `assistant` `session.message` that brings its reply (without `__openclaw.runId`, or with
      the push's own), whose text goes out as the push's `token` (and to the notify device's
      TTS);
    - `chat` `aborted` ends it `cancelled`; `chat` `error` or lifecycle `error` end it with
      its classified `TURN_ERROR`.
  - A lifecycle `end` ends nothing. After it, its own run's `chat` text (the last deltas, its
    terminal `chat`) still counts; any other late frame of its run is dropped.
  - Meanwhile a push of another run or a user turn waits behind it, as any turn, except when
    the push's run is fully over (`end` and a `final` without text): then a push of another run
    or a user run's first event ends it first (`done`, empty), since only a cron's reply could
    still come. `cancel` cuts it as always.
  - **Safety net, the only timed end:** `TURN_TIMEOUT_S` without progress (#286). A push that
    only waits for a cron's reply ends `done`, empty, with no error; any other ends with
    `turn_timeout` and its run is aborted. Case left to it: a run without text whose reply never
    comes as a `session.message` (no other signal says "no reply"), unless a turn arrives first.
    A cron that already spoke through the `message` tool waits only `REPLY_WAIT_S` for it.
  - An `assistant` message of another run, or while no push waits for one (the copy of a reply
    already streamed), is ignored, except the open run's own message while another run waits
    (see "mode `steer`": it completes the run's first message).
- **Routing was right.**
  - With the owner's notify device set, the push reached the session attached to the private
    conversation (text) and the notify device as a guest. The guest was `foreign`, in another
    conversation, and was the only one to open TTS.
  - With none set, only the attached session got it, and no TTS opened anywhere.
  - With nobody attached and no notify device, nothing was sent.
  - A home device (itself the home's notify device) and another person's device got nothing in
    every case.

### OpenClaw restarted mid-turn (`systemctl --user restart`)

Setup: run A was generating, and B was pending under `steer`.

**Before closing**, OpenClaw sends:

- a `shutdown` event (`{reason, restartExpectedMs?}`);
- for B, `chat` `state: "aborted"`, `stopReason: "restart"`, `seq: 1`, with no lifecycle `end`;
- no terminal event for A (only one more lifecycle `model`).

Then the socket closes with 1012. OpenClaw refused connections (`InvalidStatus`, then refused)
for about 15 s.

**Gateway:**

- B turned `withdrawn` for both sessions (from that `aborted`).
- A ended with `TURN_ERROR` `orchestrator_disconnected` and `turn_end` `error` in both sessions:
  stable codes, as documented.
- `status` went `reconnecting`, then `restored` after about 15 s.

**After restarting, OpenClaw recovers on its own**, about 13 s after accepting connections:

1. **A new run** (new `runId`) re-runs the interrupted A.
   - It is driven by a synthetic user message: `senderIsOwner: false`,
     `__openclaw.transport.channel`, `provenance`, and a fresh `idempotencyKey`, not A's.
   - It produces the whole reply.
2. **B runs with its original `runId`**, as a queued run (`seq gap`, `final` without
   `message`), although it had been reported `aborted` with `stopReason: "restart"`.

**A second restart the same day** (sessions kept attached, `chat.history` read every second):

- **No `aborted` for B this time**: B stayed `pending` through the drop. So both orders happen.
- **Down about 22 s**, longer than the gateway's `RECONNECT_GRACE_S` (15 s then): B failed with
  `orchestrator_disconnected` before the reconnection, then ran in OpenClaw anyway and answered,
  unseen. The gateway's `chat.abort` of B at the reconnection was a no-op: OpenClaw had not
  restored B yet.
- **`pendingInputs` right after the reconnection: empty, and no `inFlightRun`.** About 13 s later
  it listed the recovery input (`state: "queued"`), with `inFlightRun` already naming B although B
  had not started. Then B was listed (`state: "queued"`, its own `runId`), ran, and the list
  emptied.
- **The recovery input's `runId` in `pendingInputs` is not the `runId` of the run that executed
  it.** `runId == idempotencyKey` holds for `chat.send`, not for OpenClaw's recovery runs.
- **A's recovery run reached clients as a push** of the conversation (`origin: "push"`, the
  whole reply), after A had failed with `orchestrator_disconnected`. Its audio, as for any push,
  goes only to the notify device.
- **`shutdown` payload** (read in the source): `{reason, restartExpectedMs?}`, sent before the
  socket closes with 1012. `restartExpectedMs` is only set on some paths.

### How the gateway reacts (2026-11-25, after the two restarts)

`services/channel.py`; tested against the fake with both live sequences, then live.

- **`RECONNECT_GRACE_S` is 45 s** (15 s before): the restarts measured 15 s and 22 s without
  connections.
- **At the reconnection, a queued run that `pendingInputs` does not list no longer fails at
  once.** The channel re-reads `chat.history` every `RECOVERY_POLL_S` (3 s), up to
  `RECOVERY_WINDOW_S` (30 s) after the reconnection; an unreadable answer is retried too. The run
  is confirmed when it is listed, is the `inFlightRun`, sends any frame, or OpenClaw re-appends
  its user `session.message` (`idempotencyKey` `"<runId>:user"`). Only when the window closes
  does it fail, with its pair and `orchestrator_disconnected`, and get aborted by `runId`.
- **`chat` `aborted` with `stopReason: "restart"`** for a queued run without a turn is no longer
  `withdrawn`: the run stays unconfirmed, as after a drop. Any other `aborted` still withdraws it.
- **The `shutdown` event is not used**: a crash or a kill sends none.
- **Costs:** after a plain network drop where OpenClaw really lost a queued message, its failure
  comes up to 30 s later than before. A `/v1` request waits for calm behind unconfirmed runs, so
  during that window it waits too (capped at `TURN_TIMEOUT_S`, 120 s by default).
- **Residual risk:** when the window closes, the gateway's `chat.abort` of the failed run may
  still be a no-op if OpenClaw restores it even later; that run would then answer unseen.
  (Since 2026-11-28 it is aborted again on its first frame: see below.)

### Aborts while OpenClaw is down (2026-11-28, gateway reaction; no new server behaviour)

- **An abort that cannot go out is owed, not lost.** `withdraw`, `cancel` or `cancel_head` while
  disconnected (the message was `pending` at the drop): `ReconnectingOpenClawClient.abort_run`
  returns False and the channel keeps the `runId` for the reconnection, like the runs the drop
  failed. Before, that `chat.abort` was dropped and OpenClaw, restoring its queue ~13 s after
  the reconnection, ran a message the user had withdrawn.
- **The abort at the reconnection may be a no-op** (OpenClaw has not restored the run yet, as
  seen on 2026-11-25), so every such run stays owed (`TurnRegistry.owe_abort`, as long as its
  tombstone) until a `chat.abort` answer names it in `runIds`. When a frame of it shows up (it
  was restored and started), the dispatcher drops the frame and the hub sends one more
  `chat.abort` of that `runId`. The window left: whatever the run does before its first frame.
- **A push open at the drop ends with it** (`orchestrator_disconnected`, `turn_end` `error`),
  tombstoned and aborted on reconnection, like a user turn; before, it held the conversation
  until `TURN_TIMEOUT_S`.
- **A `chat.send` without ack in `TURN_TIMEOUT_S`** (`turn_timeout`) is tombstoned and
  `chat.abort`ed by its `idempotencyKey` (= its `runId` for `chat.send`), so a late acceptance
  never runs unseen nor comes back as a push.
- **A closed push's late frames stay closed across channels:** the memory of pushes closed by
  their lifecycle `end`/`error` moved from the channel to the hub's `TurnRegistry`, so a late
  `run_status`/`model`/delta reaching a fresh channel of the key (after `drop_if_idle`) no
  longer opens a push that held the conversation until `turn_timeout`. A new lifecycle `start`
  of the run still reopens it (#84).
- **A's recovery run** stays a push (its `runId` is nobody's): clients see A's
  `orchestrator_disconnected` and then the whole answer as a push. Linking it to A would be a
  guess.

### Events seen and not handled

All harmless. Since 2026-11-30 (#456) they are known and ignored on purpose (`IGNORED_EVENTS`
in `dispatcher.py`, DEBUG only); the full list and what each is for are in «Review against the
official docs» below.

- `shutdown`
- `cron`
- `cron.inventory.changed`
- `plugins.changed`
- `chat.metadata.changed`
- `skills.changed`
- `node.runnerInventory.changed`
- `node.presence`
- `node.hostStats`
- `presence`
- `health`
- `tick`, `update.available`, `sessions.changed` (seen on mi-servidor 2026-11-29/30)

### Through the gateway: matched `docs/client-protocol.md`

- **Two personal devices in one conversation:** each got every `message` (with `from.self`) and
  its own `turn_start`/`turn_end` pair of every turn.
- **`cancel` from the other device:** `turn_end` `cancelled` in both sessions.
- **`send` with `interrupt`:** `interrupted` in both, then the new message `delivered` and its
  own turn in both.
- **`withdraw` from a session that did not send the message:** `withdrawn` in both, and the
  running turn went on to `done`.
- **`/v1` with a home device's Bearer while a WebSocket turn was running in its conversation:**
  - It waited about 10 s, until that turn ended, and got only its own short reply.
  - The WebSocket session saw its `message` directly `delivered`, never `pending`, and a turn
    with `by` = the Home Assistant device.
- **Opening another home device's conversation by id** from a home device worked.

## Review against the official docs (2026-11-30, server 2026.11.7)

Issue #456. Source: the protocol docs shipped inside the installed 2026.11.7 package
(`docs/gateway/protocol/*.md`, `docs/gateway/protocol.md`, `CHANGELOG.md`), compared with this
file and the code. Nothing here was captured live: where the official docs and an observed
section above disagree, the observed section stands until a live check says otherwise.

The official docs do not cover agent lifecycle `start`/`end`/`fallback_step`, `timeoutPhase`,
`errorObservation`, `stopReason`, the `chat` `status` phases, `runId == idempotencyKey`,
`steerTargetRunId`, `queuedCount` nor the `pendingInputs` item shape. Those stay as observed
above: "not covered", not "agrees".

### Server events and how the gateway treats them

- **Handled:** `chat`, `agent`, `session.message`, `session.tool`.
- **Approvals** (`APPROVAL_EVENTS`, chat UI piece 2): `exec.approval.requested/resolved` and
  `plugin.approval.requested/resolved` go to `services/approvals.py`, which keeps only those of
  Fogar conversations and bridges them to the devices (`client-protocol.md` §20). It answers with
  `exec.approval.resolve` / `plugin.approval.resolve` (`{id, decision: "allow-once" | "deny"}`)
  and, on connect and reconnect, backfills with `exec.approval.list` / `plugin.approval.list`.
- **Ignored on purpose** (`IGNORED_EVENTS`, DEBUG only, never drift):
  - `tick`: the server's keepalive. The reference client closes with 4000 after 2 × `tickIntervalMs`
    without one; the gateway does not watch it and relies on WebSocket ping/pong (websockets'
    defaults, 20 s + 20 s) plus its own `health` request.
  - `heartbeat`, `health`, `presence`, `node.presence`, `node.hostStats`,
    `node.runnerInventory.changed`, `update.available`, `shutdown`.
  - `cron`, `cron.inventory.changed` (no payload), `plugins.changed` (`{generation}`),
    `skills.changed` (`{reason}`), `config.changed`, `voicewake.changed`.
  - `chat.metadata.changed`: model catalog and commands only (`commandsChanged`,
    `modelCatalogChanged`, `modelCatalogStatusChanged`). It carries **no title**.
  - `sessions.changed`: a session row changed (the gateway calls `sessions.subscribe`, so it gets
    them). A finished generated title arrives here with `reason: "chat.title"` and the row:
    useful for conversation titles (#451).
  - `session.operation`, `session.observer`, `session.narration`, `session.approval`,
    `socket.drain` (a session reset or deleted).
- **Still drift** (one INFO line each): anything else, including pairing events
  (`device.pair.*`, `node.pair.*`, `node.invoke.request`), which an operator connection should
  not get in practice.

### Where the official docs differ from this file or the code

| What | 2026.11.7 docs | Here / the code | Status |
|---|---|---|---|
| Session titles | `sessions.list` rows carry *stored* titles: generated from the first message by the agent's **utility model** (never the primary model; `sessions.title.prepare` returns `null` without one), set at `sessions.create` (`displayName`, `label`, `titleSource`), or repaired by `openclaw doctor --fix`. No `includeDerivedTitles`/`derivedTitle` in the docs. | `list_openclaw_sessions` sends `includeDerivedTitles: true` and `session_title` reads `derivedTitle` → `displayName` → `label` («Reading sessions», 2026.10.5). The journal on mi-servidor shows no rejected `sessions.list` (2026-11-30). | To check live in #451 |
| Connect `caps` | Without `chat-queue-status`, a queued input gets "a transient textual acknowledgment". | The C3 probes connected with `caps: ["chat-queue-status"]`; `frames.connect_backend` sends only `approvals` (below). | To check live: can that text reach a turn? |
| Restart resume | Only queued inputs in the graceful-shutdown marker resume; rows left by a crash stay inert. | «Live check of 5.0» saw the re-listing after `systemctl restart` (graceful). After a crash, `reconcile_pending` fails them after `RECOVERY_WINDOW_S`. | Consistent; crash case not observed |
| `chat.send` | `queueMode` per request: `steer`, `followup`, `collect`, `interrupt`; `sessions.steer` is a deprecated alias. New: `timeoutMs`, `expectedLeafEntryId`, `messageSeq` in the ack. Same key again → `{runId, status: "in_flight" \| "ok"}`; same key, different request → `INVALID_REQUEST` `details.reason: "chat-request-conflict"`. | Sends `sessionKey`, `message`, `idempotencyKey`; no caller passes `queueMode` (`followup` worked on its first live try, 2026-11-25). Never retries with the same key. | Docs only |
| `chat.abort` | Optional `sessionId` fence next to `runId`; `sessions.abort` gains `clearQueued`. | Sends `{sessionKey, runId}`. | Docs only (`sessionId` would guard a stale abort after a reset) |
| `errorDetail` | 7 fields; no `providerErrorCode`. | «C3 queue behaviour» lists 8 with `providerErrorCode` (read in the source); `failures.py` does not use it. | Docs only |
| Auth error codes | New `OPERATOR_ACCESS_DENIED` ("keep reconnecting with backoff"); `AUTH_DEVICE_TOKEN_MISMATCH` not mentioned. | `client.py` maps `AUTH_DEVICE_TOKEN_MISMATCH`/`AUTH_SCOPE_MISMATCH`; `OPERATOR_ACCESS_DENIED` falls to a generic error. | Only on servers with access policies |
| Protocol range | `MIN_CLIENT_PROTOCOL_VERSION` 4; v3 only for nodes. | `minProtocol: 3`, `maxProtocol: 4`. | Harmless |
| Auth order | The reference client tries the shared token first, then the device token. | The gateway prefers the stored device token and falls back once to `OPENCLAW_TOKEN`. | Deliberate (M19) |

Never advertise `roster-message-bodies-optional`: it strips `session.message` bodies, and a cron
run's reply comes only there.

### Since 2026.11.7: release 2026.11.12 and upstream `main`

Compared the same docs in `openclaw/openclaw` at `v2026.11.7` (`e31bbf0`, identical to the
package above), `v2026.11.12` (`d8f98b6`, latest release, 2026-11-28) and `main` (`0977b96`,
2026-11-30, unreleased). No event was added, renamed or removed (`IGNORED_EVENTS` unchanged), no
new error code, the protocol range is the same (4; v3 only for nodes), and the `connect`,
`chat.send`, `chat.abort`, `chat.history` and `sessions.list` params the gateway sends are
unchanged. Nothing breaks the gateway. What changed:

- **2026.11.12**
  - **Server capabilities:** `hello-ok.features.capabilities` lists markers such as
    `chat-input-custody-v1` (per-request `queueMode` and exact input receipts). A missing
    marker means support is unknown; a client must not infer it from the protocol version or
    the method list. If the gateway ever sends `queueMode`, it should check this marker first.
  - **Input reconciliation:** `chat.history` accepts `inputRunIds` and returns
    `inputReceipts` (`pending`/`consumed`) and `inputConsumptions`; a missing receipt does not
    prove consumption. A pending item can carry `steerNow: {status, tools}` (new method
    `chat.steerNow`). Exact receipts would be a stronger check than re-reading `pendingInputs`
    in `reconcile_pending`.
  - **`sessions.changed` reasons:** `agent.input.steering` and a catalog-only `groups` (no
    session key) are new. A handler for titles (#451) must filter on `reason: "chat.title"` and
    check that the row and its key are there.
  - Hello for `operator.admin` clients also carries `authMode`, `bindHost` and
    `tailscaleMode`; `expectedLeafEntryId` (not sent) now rejects only on a rewind, branch
    switch or reset.
- **`main` (unreleased, may still change)**
  - `chat.send` `expectedSessionId`: a missing or replaced session fails with
    `INVALID_REQUEST` `details.reason: "session-incarnation-changed"` (would guard a send after a
    reset).
  - Client cap `chat-history-queue-observation`: `pendingInputs.hasQueuedInput` covers the whole
    queue, read in the same snapshot as the run state; without the cap the field is absent, and
    absence does not mean an empty queue.
  - `chat.history` `inFlightRun.textThroughEventSeq`: which event the in-flight text already
    covers (a late attach could join without repeating text).
  - A reply that is only `NO_REPLY` is hidden from `chat.history` in any casing; a key-only
    `chat.abort` also cancels child runs (the gateway always sends a `runId`).
  - New event `models.snapshot`, only for clients that advertise `model-catalog-snapshot`.

Titles (#451): `sessions.title.prepare`, `sessions.create` `titleSource`, `label`/`displayName`,
`sessions.changed` `reason: "chat.title"` and the `sessions.patch` scopes are unchanged in both.

## The Fogar plugin: `fogar.*` gateway methods (2026-12-03, server 2026.11.13)

The tools that devices offer to the agent (`docs/client-protocol.md` §19, #480) reach OpenClaw
through a plugin, `fogar` (repo [`fogarhome/fogar-openclaw`](https://github.com/fogarhome/fogar-openclaw), versioned apart from the gateway). OpenClaw
cannot call the gateway, so everything travels over the operator connection the gateway already
has, as gateway methods the plugin registers. The gateway is the only caller; the code is
`services/tools/plugin_link.py` (`PluginLink`) and `OpenClawClient.request()`.

**Scope.** All four methods are registered with `scope: "operator.write"`, which the gateway's
connection already holds (it asks for read, write and admin). `request()`
accepts them (`PLUGIN_METHODS`) next to its other closed lists and refuses anything else with a `ValueError`.

| Method | Params | Result |
|---|---|---|
| `fogar.hello` | `{}` | `{"version": str, "families": {"tv": ["tv_activity", …]}, "capabilities"?: [str]}`: the families and tool names the plugin knows (they go with the plugin: its manifest `contracts.tools` has no wildcards). The gateway only accepts from a device the names of its family, and only offers a gateway tool (see "Tools the gateway serves") if the plugin lists its family and name. `capabilities` (plugin ≥ 0.5.0; missing or not a list = none): `sensitive_approval` (the plugin asks for a native approval before a `sensitive` tool, so the catalog includes those) and `call_check` (plugin ≥ 0.6.0: it answers `kind: "check"` messages, so the catalog includes tools with `check`) |
| `fogar.catalog` | `{"tools": [{name, description, input_schema, timeout_s, level, online, visibility}], "audiences": {sessionKey: "household" \| "person:<user_id>"}}` | ignored. The live catalog, **without** the `confirm` tools, those an admin disabled from the panel nor those whose effective level is `sensitive` or `manage` (the agent's ceiling is `operate`: it could never use them), and who each conversation is. Every audience is a **string**, as in 5.3: plugin 0.1.0 rejects the whole catalog if a value is not (it ignores extra fields of a tool object, so `level` is safe). `visibility` is `household` or `person:<user_id>` (the provider device's owner). `level` is the tool's **effective** level (`read` < `operate` < `sensitive` < `manage`: the device's declared one raised to the gateway's floor for that tool, `client-protocol.md` §19 «Niveles»). A tool of a gateway-served family has `visibility: "household"`, `online: true` and, if the gateway asks about each call, `"check": true`; a plugin without `call_check` never receives those. The speaker's role is **not** here: it only travels in the `audience` of the `tool_call` event to the device (`client-protocol.md` §19). Sent after every good `fogar.hello` and on every change (a burst is one send, 0.2 s debounce) |
| `fogar.nextCall` | `{"waitMs": 25000, "catalogAware": true}` | `{"call": {callId, kind?, tool, args, sessionKey, agentId, runId, toolCallId} \| null, "needCatalog"?: true}`: a long wait; `null` when it ran out without a call. The gateway reads those fields only (`args` missing = `{}`; `toolCallId` is the agent's own call id, what an approval guards). `kind` is missing or `"call"` for a call, `"check"` for an approval query (see below); any other `kind` is answered at once with `fogar.result` `{"callId", "ok": false, "error": "unsupported_kind"}` and runs nothing. `catalogAware` tells plugin ≥ 0.3.0 that this gateway resends the catalog when asked; while a freshly loaded plugin instance has no catalog it adds `needCatalog: true` (at once on its first wait, then at the end of each one), and the gateway sends another `fogar.hello` (the new instance may be another version, installed directly in OpenClaw) and with it one more `fogar.catalog`, coalesced with any other (only the literal `true` counts; at most one every `NEED_CATALOG_MIN_S` 5 s, so a plugin asking in a loop cannot hammer OpenClaw). Plugin 0.2.x ignores the extra key |
| `fogar.result` | `{"callId", "ok": true, "result"}` or `{"callId", "ok": false, "error", "code"?}` | ignored. `error` is one of the stable codes of `client-protocol.md` §19 (plus `not_approved`, and `unsupported_kind` for an unknown message kind) |

**Tools the gateway serves.** Besides the tools devices declare, the gateway can serve tools
itself (`ToolCatalog.register_gateway_tool(family, spec, handler, check=…, available=…)`): the
handler runs in the gateway, no device is involved and no `tool_call` event is sent. They reach
the plugin in `fogar.catalog` like any other (same filters: not `confirm`, not above the agent's
ceiling, family and name known to the plugin) and a call to one arrives in `fogar.nextCall` the
same way. The gateway applies the same conversation, actor and permission checks, validates the
arguments, caps the result (64 KiB, `device_error` / `result_too_large`) and records the call once
with provider `gateway`. A handler that fails or raises never shows its message: the plugin gets
`device_error` (or the stable `code` a handler gives with `ToolFailure`). `available` says whether
the tool is on offer right now; the owner calls `notify_changed()` when it changes and the plugin
gets a new catalog. Handlers and approval queries together run at most `MAX_GATEWAY_IN_FLIGHT`
(16) at a time (`device_busy`; a query over the cap is answered `deny`). A family the gateway
serves (`ha`, always, plus every family a gateway tool registers) is reserved: a device that
declares it in `PUT /tools/catalog` gets 422 `invalid_catalog` (`field: "family"`, `error:
"reserved"`), so a device can never serve or shadow a gateway tool.

**The approval query (`kind: "check"`, plugin ≥ 0.6.0 with `call_check`).** For a tool with
`"check": true` the plugin's `before_tool_call` hook queues, in the same `fogar.nextCall` queue,
`{"callId", "kind": "check", "tool", "args", "sessionKey", "agentId", "runId", "toolCallId"}` and
waits at most 10 s. The gateway resolves the conversation and the turn's actor exactly as for a
call (`ToolCalls.check`) and asks the tool's check handler, then answers `fogar.result`
`{"callId", "ok": true, "result": {"decision": "allow" | "approval" | "deny", "title"?, "description"?, "reason"?}}`.
The gateway bounds the text (`title` 80, `description` 512, `reason` 200 characters; the plugin
caps the first two the same). `allow`: nothing is asked. `approval`: the plugin asks for a native
approval showing the gateway's `title` and `description`. `deny`, an error, an unknown or
unavailable tool, an actor that may not use it, bad arguments, a handler that fails or takes
longer than 8 s (the actor lookup included): the plugin blocks the call (the gateway answers `deny`,
it never answers `allow` by default). Asking records nothing, but an `allow` or `approval` verdict
is remembered for 3 minutes under (`sessionKey`, `toolCallId`, `tool`), at most 256 at a time (the
oldest goes first), and only when `toolCallId` is not empty. When the call then arrives for
execution the gateway decides again: a tool with `check` **never runs without the verdict of its
query** (`not_approved` otherwise, also when it expired); the verdict is used up by the execution.
The verdict is bound to the arguments that were checked (sha256 of their canonical JSON: sorted
keys, compact separators, UTF-8): an execution under the same `toolCallId` with other arguments is
`not_approved` and uses the verdict up, so an approval of one act never covers another.
An `approval` verdict also needs the grant of that very `toolCallId` (`Approvals.take_grant`, one
use), else `not_approved`. The handler is told who approved, if anyone; it may still refuse with
`not_approved`. A tool with `check` is subject to the agent's ceiling like any other and must be
`read` or `operate` (`register_gateway_tool` refuses `sensitive` and `manage` with a `check`); what
needs an approval is the handler's call.

**Who the audit names.** For a `check` tool with a grant, the call's permission (the agent ceiling)
is evaluated for the **speaker** of the turn, but the audit row (and the call log) names the
**approver** as the actor, because that is who authorised this call. They can be different people.

**The `ha` family (`services/ha/agent_tools.py`).** Three gateway tools over the live Home
Assistant copy, on offer only while it is `ready` (`HomeAssistantHome.on_ready_change` →
`notify_changed`, so the plugin hears when HA connects or drops):

| Tool | Level | Arguments | Result |
|---|---|---|---|
| `ha_overview` | `read` | none | `{as_of, areas: [{area, counts: {domain: n}, notable?: {lights_on?, covers_open?, climate?: [{name, state, temp?, target?}], climate_more?, vacuum?: [{name, state}], vacuum_more?}}]}`; rooms by name, the entities without a room last under `area: null`; at most 8 climates and 8 vacuums listed per room, the rest counted in `climate_more`/`vacuum_more`. About 3.4 KiB for 180 entities |
| `ha_search` | `read` | `query?` (≤ 100; only its first 8 words count; every word must appear, accents and case ignored, in the name, an entity alias, the `entity_id`, the room or a room alias), `area?` (id, name or alias), `domain?`, `label?` (id or name), `detail?` | `{as_of, total, results: [{entity_id, name, area, state}]}`, at most 20. With `detail`: `attributes` (a closed list per domain, never the whole dump) and `actions: [{action, decision, params?}]`, the catalog actions the entity supports with `allow`, `approval` or `deny` for the speaker |
| `ha_act` | `operate`, `check` | `entity_id`, `action`, `params?` (object, ≤ 8 keys) | `{ok: true, entity_id, action}`; a failure is `device_error` with `code` `not_found`, `unsupported_action`, `invalid_params`, `ha_unavailable`, `ha_timeout`, `ha_action_failed`, `audit_unavailable`, `confirmation_required` or a policy reason (`entity_blocked`, `house_rule`, `not_exposed`, `delicate_requires_admin`), or `not_approved` |

- **One visibility rule** for the three: a speaker who is not admin (a member, the household
  conversation) only sees what is exposed to Assist; a `blocked` entity, a hidden one, the
  integrations `mobile_app`, `icloud`, `life360`, `owntracks`, `gpslogger` and `traccar` and the
  domains `person`, `device_tracker`, `camera` and `zone` (personal data: where people are, their
  phones) never exist for the agent, admin or not. What is not visible does not count in the overview and is `not_found` on
  an act, like an entity that does not exist. Who the speaker is for the policy comes from the same
  `Actor` the audit records (`control.Requester.for_actor`).
- **The check of `ha_act`**: catalog (`unsupported_action`, `invalid_params` → `deny`), level
  (`actions.level_of`), the physical-security floor, the entity's setting and its exposure, for the
  speaker. An everyday act the policy allows is `allow`; anything sensitive is `approval` whoever
  speaks (the agent never does it alone), with the title `<action> · <entity>` (user-facing, es:
  «Abrir cerradura · Entrada») and the description `<entity> · <room> (<entity_id>)`; an action
  with a value shows it in both, so a person approves the value too («Mover a 30 % · Garaje»,
  description `… · a 30 %`; the validated value, bounded). The approval is bound to the checked
  arguments (see above), so that value is the one that runs; a blocked or
  not exposed entity, or a failing policy, is `deny` with its reason.
- **At execution** the handler decides again from the real arguments and the copy of that instant
  (an entity that stopped being exposed is `not_found`; a call whose check said `allow` but is now
  delicate is `not_approved`). A delicate act runs only with the approver of that very call, as the
  approver (`control.act` with `confirm`; an approver without the right is refused by the policy;
  a person of another home is `not_approved`, and so is an approval whose `entity_id` belongs by
  then to another HA entity); anything else runs as the speaker. An approval
  resolved in OpenClaw's own Control UI arrives as the `system` actor (`OPENCLAW_ACTOR`): OpenClaw
  operator access is root for Fogar (Sito, 2026-12-07), so it may run a delicate act, audited and
  recorded as the machine (`system`, trace `openclaw-approval`), never as the speaker. Every act
  goes through `control.act`: prior audit of a
  sensitive act, the action record (`home_actions`, the approver's or the speaker's device) and the
  `audit_events` row with the full identity.
- Everything HA wrote (names, aliases, rooms, states, attribute strings) is cleaned
  (`clean_display`, runs of spaces collapsed) and bounded (names 48, states 32 characters) before it
  reaches the model or an approval.
The handler receives both (`GatewayCall.actor` = the speaker, `GatewayCall.approver`).

**The `reminders` family (`services/reminder_tools.py`, 2026-12-25).** Three gateway tools over the
same service as `/automations`, always on offer to a plugin whose `fogar.hello` knows them:

| Tool | Level | Arguments | Result |
|---|---|---|---|
| `reminder_set` | `operate` | those of `POST /automations` without `conversation` and `request_id`: `kind` (`timer`, `reminder`, `order`), `text?`, `in_s?` or `at?` (the home's local time, no zone), `days?`; of an order, also `name`, `every_h?`, `options?` and, to change one, `id` with only what changes and `paused?` | `{id, kind, text, at, days, now, timezone}`; `at` and `now` in the home's local time, or in UTC with `timezone: null` while the home has no zone |
| `reminder_list` | `read` | none | `{now, timezone, reminders: [{id, kind, text, at, days}]}`, next first; each text cut to 80 characters |
| `reminder_cancel` | `operate` | `id` | `{ok: true}` |

- A failure is `device_error` with `code` `invalid_automation`, `in_the_past`, `timezone_not_set`,
  `automations_limit`, those of an order (`docs/client-protocol.md` §21) or, for a cancel, `not_found`
  (missing or not visible, the same).
- An order's item adds `name`, `every_h`, `options` (all of them, so the agent can say what it chose),
  `status` and `last_run`. While an order runs, `reminder_set` and `reminder_cancel` in its chat fail
  with `not_during_an_order`. An agent only changes the orders it carries out itself.
- The owner is the conversation's, never an argument. A person's private conversation only sees
  that person's; a household one, only the home's, and of those only the ones asked for in a
  conversation of the same agent or in none.
- A timer rings on the device that opened the turn; asked through Home Assistant (`/v1`), on the
  notice device. The same `runId`, `toolCallId` and arguments in the same conversation create one;
  without either id, each call creates another.

**Approvals need `caps: ["approvals"]` (checked live, 2026.12.18, 2026-12-26).** OpenClaw hands
`plugin.approval.requested` and `exec.approval.requested` only to clients that declare that capability in
`connect` (or to Control UI). With none connected the call is blocked at once, «Plugin approval
unavailable (no approval route)», and nobody is asked: `frames.connect_backend` declares it. Two more
facts the scheduled orders rely on: `chat.abort` with an approval pending resolves it as `deny` and the
tool never runs, and the next message in that session works and asks again; an approval that is not
granted does **not** stop the agent, which goes on with the rest.

**Audiences.** `audiences` lists the Fogar conversations (the gateway's `ConversationIndex`) with
activity in the last **7 days**, most recent first, at most **200** (a daily default conversation
adds one key per day, so the map is bounded on purpose). A `sessionKey` that is not in it gets no
Fogar tools. This is a convenience filter: the gateway checks every call again, with the level of
the tool and the agent's ceiling (`operate`: a `sensitive` or `manage` tool is never served to the
agent, whoever speaks), so a plugin that offers a tool above `operate` only gets `not_allowed`.

**What the plugin does with it** (the contract the gateway expects; written in task 11, not
observed against a real run of the final plugin yet). Its tool factory runs every turn with the
`sessionKey` and returns only the tools that are `online` and whose `visibility` is `household`
or equals `audiences[sessionKey]`, and nothing if the key is not in `audiences` or if no
`fogar.nextCall` reached it for more than 60 s (the gateway is gone). `execute` queues the call
and waits; it gives up at `timeout_s` + 5 s with `{"error": "timeout"}`, answers
`{"error": "fogar_unavailable"}` without a gateway and removes its call from the queue when the
agent's `signal` aborts. `waitMs` is capped at 25 000 since plugin 0.3.0 (55 000 before): an open
wait is admitted work, and OpenClaw drains a plugin within 60 s when it reloads it (`openclaw
plugins install --force`, `reload.turnHandover`).

**The long wait (observed 2026-12-02, server 2026.11.13, green-house, a throwaway spike plugin).**
A call from an `e2e` turn arrived in ~7 s with `sessionKey`, `agentId` and `runId`; an idle
`fogar.nextCall` of 45 s was not cut; the plugin was applied without restarting OpenClaw.
On 2026-12-03 the same was repeated with the gateway's own device identity at `operator.write`
(call in 9.1 s, `sessionKey` and `agentId` present), which is what allowed the design to go on.
The gateway therefore keeps **two** waits open (so a slow call never blocks the next), each with
`waitMs: 25000` and a 30 s deadline for the answer (`POLL_WAIT_MS`, `POLL_TIMEOUT_S`; 55 000 and
60 s before plugin 0.3.0, see above), and renews
each as it returns; every call it receives is served in its own task. The waits travel on the same
multiplexed connection as turns, outside the turn path. Not recorded: which `profileAccess` the
spike plugin declared for these methods (the plan asked to check `profileAccess: "required"` with
the gateway's identity); until that is tried, do not assume a plugin registered with another
value is callable.

**Unknown method → `INVALID_REQUEST` (server 2026.11.13).** `fogar.hello` takes no params, so an
`INVALID_REQUEST` answer to it can only mean that no plugin registered the method. The gateway
(`OrchestratorRequestError.upstream_code`, sanitised, never OpenClaw's message) then sets the
status `missing`, says it once in the log, empties `known()` (so every `PUT /tools/catalog` is
`422 unknown_tool`) and tries again after every reconnect and with a growing wait: 5 s, doubled
up to 5 min, back to 5 s after a good hello (a freshly started OpenClaw loads the plugin seconds
after the gateway's first hello). Nothing else degrades.
It shows in `/system/state` `tools`, `fogar-gw status` and `doctor` as "plugin no instalado".

**Timeouts and drops** (`OrchestratorRequestError`: `orchestrator_unavailable`,
`orchestrator_disconnected`, `orchestrator_error`; `timed_out` is only set when the wait ran out
with the connection alive):

- A `fogar.nextCall` that times out with the connection alive is not a drop: the wait is reopened
  at once. A `fogar.hello` that does is status `error` until the retry (30 s, or the next
  reconnect).
- When the connection drops (`_listen` now fails every pending `request()`, `ping()` and
  `abort_run()` future with `orchestrator_disconnected`; before this, a long wait hung until its
  deadline), `ToolCalls.fail_all("orchestrator_disconnected")` closes the calls in flight
  once per drop: each is recorded with that outcome and **no `fogar.result` is sent** (there is
  nobody to answer; the plugin gives up at `timeout_s` + 5 s). A call still waiting to be sent
  (in the 3 s grace, or looking up a profile) ends the same way before it reaches a device. The
  waits stop until `on_reconnected()` (or the 30 s fallback), then `fogar.hello`, `fogar.catalog`
  and the waits start again; the gateway re-sends the whole catalog and audiences.
- A `fogar.result` that does not arrive (rejected or timed out) is logged as a warning with the
  tool name and codes only; the plugin's own deadline closes the call.
- At shutdown (`PluginLink.aclose`, before OpenClaw is closed) calls in flight are failed the same
  way and given 2 s to be recorded.
- A `fogar.nextCall` rejected for any other reason (not `INVALID_REQUEST`) is retried after 1 s;
  only the first of a streak is a warning.

Never in a log: call arguments, results, profile labels or descriptions (types, codes, tool names
and lengths at DEBUG only).

## Session groups: `category` and `sessions.groups.*` (2026-12-21, read in package 2026.11.6)

**Read** in the 2026.11.6 package source (`dist/sessions-groups-*.mjs`, `session-groups-*.mjs`,
`sessions-*.mjs` schemas, `core-method-policy-*.mjs`) and `docs/gateway/protocol/rpc-session-control.md`.
2026.12.14 was read later by another session (docs and dist). **Checked live** on green-house
(2026.12.17, read-only `openclaw gateway call`, 2026-12-21): `sessions.list` rows and
`sessions.groups.list`; the patch error and method scopes read in its dist.

- **Membership** is each session's `category` (`SessionLabelString`: 1–512, JS length). The
  stored entry omits it when ungrouped (`session-row-projection`: `category` only if not null);
  `sessions.list` rows carry it as `category` (a string) only when the session is grouped
  (seen live, 2026.12.17).
- **`sessions.patch`** `{key, category: string | null}` (`operator.write`: "session organization
  fields"); `null` clears it. `expectedSessionId` is required only for archive/restore/snooze/wake,
  **not** for `category`. A category not in the catalog is registered by the server
  (`ensureSessionGroupRegistered`). Patching a key with no session yet is rejected
  (`Session not found.`, `sessions-mutations-*.mjs`, 2026.12.17); the gateway answers 502
  `orchestrator_error`, so a Fogar conversation can only be grouped after its first message.
- **Catalog** (gateway-wide, not per user): `sessions.groups.list {}` (`operator.read`) →
  `{groups: [{name, position}], sectionOrder?}`; `.rename {name, to}` and `.delete {name}`
  (`operator.write`) → `{ok: true, groups, sectionOrder?, updatedSessions?}`, rewriting (or
  clearing) the `category` of every member session server-side; unknown name → `INVALID_REQUEST`.
  `.put {names, sectionOrder?}` replaces the list (refuses to drop a non-empty group);
  `.defaults`/`.update` hold per-group working directories. All since ≤ 2026.7 in the core method table
  (`core-method-policy-*.mjs`, 2026.12.17), which also lists `.create` since 2026.10.
- **`sessions.groups.create {name}`** (2026.12.x; not in 2026.11.6): appends without overwriting;
  closed params `{name}`, result `{ok: true, groups: [{name, position}], sectionOrder?}` (read in
  the 2026.12.14 docs and dist, 2026-12-21). The gateway still re-reads `sessions.groups.list`.
- Every change emits `sessions.changed` with `reason: "groups"` (rename/delete also per session).

**How the gateway uses them (5.18):** `request()` allows `GROUP_METHODS` =
`sessions.groups.list|create|rename|delete` and `sessions.patch`, never `.put`, `.defaults` or
`.update`, and refuses (`ValueError`) a `sessions.patch` whose params are not exactly
`{key, category}`, so no client field (model, archive, admin overrides) can ride along. The
conversation's `category` comes from the same `sessions.list` read as its title. `sessions.changed`
reaches `/events` since 5.19 (below).

**`sessions.changed` and groups (2026.12.17, read in its dist and docs, 2026-12-21).** Sent only to
connections that called `sessions.subscribe` (the gateway does), with `dropIfSlow`. Payload: `reason`,
`sessionKey` and `agentId` when keyed, `ts`; nothing says which field changed. A catalog change
(`.create`, `.put`) is `{reason: "groups"}` without a key; `.rename`/`.delete` send it once more in a
`finally`, plus keyed ones for the member sessions. `sessions.patch` is `reason: "patch"` with the
key, whatever field it touched (`category`, snooze, title…). Since 5.19 the gateway turns `groups`
(any) and `patch` (only for an indexed Fogar conversation) into one `conversation_groups` per 0.5 s
on `/events` (`services/events.py` `GroupChanges`), dropping the cached groups first; any other
reason is ignored.

## Conversation titles: `sessions.title.prepare` and `autoLabel` (2026-12-22, read in package 2026.12.17)

**Read** in `dist/sessions-title-*.mjs`, `dashboard-session-title-*.mjs`,
`session-row-projection-record-*.mjs` and `SessionsTitlePrepareParamsSchema`. Nothing was called
against a real OpenClaw (it writes to real sessions); the fake in `tests/fakes/openclaw.py` follows
what was read.

- **Why the gateway titles:** OpenClaw auto-titles only the session keys `dashboard:*`, `ios-*` and
  `node-*` (`autoTitleSessionKind`). The gateway's are `fogar-*`, so `derivedTitle` stays empty.
- **`sessions.title.prepare`** `{agentId, message}` (closed params; `message` ≤ 1000 characters;
  `model`, `catalogId` and `incognito` exist and are not used) → `{title: string | null}`.
  `operator.write`, **writes nothing**: it asks the agent's utility model (only the utility model,
  never the primary) for a title. `title` is `null` without a utility model, for an empty message
  or a slash command, or when the model fails. It is rate limited.
- **`sessions.patch` `{key, autoLabel: string}`**: the automatic title. Row projection resolves
  the displayed name as `displayName ?? … ?? autoLabel`, and the row also carries `autoLabel`
  itself. Unlike `label` it need not be unique and never overwrites a name someone set by hand.
  The gateway never writes `label`.

**How the gateway uses them (#451):** `request()` allows `TITLE_METHODS` =
`sessions.title.prepare` and, for `sessions.patch`, exactly one of three key sets (`PATCH_SHAPES`):
`{key, category}` (groups), `{key, autoLabel}` (titles) or `{key, archived: false, expectedSessionId}`
(see "Archived and deleted sessions"); anything else, or two mixed, is a `ValueError`. `ConversationTitler` (`services/conversations.py`) runs when the
turn of the first user message of a conversation opens, never on the ack (see "First message of a new session"): it skips one that already has a title in `sessions.list`
(`session_title` reads `derivedTitle` → `displayName` → `label` → `autoLabel`), asks
`sessions.title.prepare`, falls back to the message's first sentence (60 characters at most), stores
it with `sessions.patch {key, autoLabel}` and drops the title cache. Failures are logged by type
only: the message text never reaches a log. **Not checked live:** that the gateway's token may call
both methods and that `autoLabel` reaches `displayName` in `sessions.list` of a `fogar-*` row.

## Isolation between agents, and between people (2026-12-25, server 2026.12.18, issue #611)

**Run** against a real, throwaway OpenClaw 2026.12.18 with a scripted model that forces each tool
call: agents `ana`, `bea` and `comun` (shared, one conversation per person), one secret per
conversation. "Reached" = the secret, the other session's row or the message got through.

| Path | Defaults | `visibility: agent` | `visibility: self`, `agentToAgent` off | The same, denying `group:runtime` and `group:fs` |
|---|---|---|---|---|
| Another agent: `sessions_list`, `_history`, `_search`, `session_status` | reached | closed | closed | closed |
| Another agent: `sessions_send` (by key or by `agentId`) | reached | closed | closed | closed |
| Another agent: `sessions_spawn` with its `agentId` | closed | closed | closed | closed |
| **Shared agent**, another person's conversation: list, history, search, status, send | reached | **reached** | closed | closed |
| `exec` on OpenClaw's state directory | reached | reached | **reached** | closed (not offered) |
| `read` of another agent's workspace | not run | not run | **reached** | closed (not offered) |

- `tools.sessions.visibility` is gateway-wide: it cannot be set per agent. `self` also stops an agent
  from reading its other conversations with the same person.
- An empty `tools.agentToAgent.allow` means everyone, not nobody (official docs): use
  `enabled: false`.
- The session settings do not bind a tool that reads the disk. An agent with a terminal or file
  access needs a sandbox, or none of those tools.
- **How the gateway uses it:** it shows and sets the three settings on request (`/system/orchestrator/isolation`),
  and it serves the household conversation only while `config.get` shows `tools.sessions.visibility: "self"`
  (`services/home_isolation.py`; `self` is stricter than `agent`, which already closed every row about another
  agent). Unset counts as open; a configuration it cannot read stops the house too, unless an earlier read
  said isolated or not (a failed read keeps that answer and reads again on the next turn), and no
  `config.changed` came after the last good read. Two more cases count as
  open, read in the code of 2026.12.5: with `tools.agentToAgent.enabled` not `false`, an agent's own
  `agents.entries.<id>.tools.agentToAgent.send` (or the same in `agents.list`) lets `sessions_send` reach
  other agents' sessions despite `self`; and a `self` saved but not applied yet (`configRevisionHash` ≠
  `appliedConfigHash`, both present in 2026.12.5; `config.changed` fires when the file is committed, before
  the reload) when the house was not isolated already: that only holds back the step to isolated, and an
  isolated house whose saved file still says `self` stays served. It is read again 2 s later (one pending
  read at a time).
- **Not checked:** the `claude-cli` runtime (the run used OpenClaw's own), a sandboxed agent,
  `memory_search` with a working index (it returned nothing in every configuration) and the
  `openclaw` tool, still offered in the last column.

## Where an agent runs its commands: `config.get` and sandboxes (2026-12-26, server 2026.12.18)

`config.get {}` (`operator.read`) answers `{config, hash, …}` with the secrets redacted. The gateway
reads it for `GET /system/orchestrator/agents` and returns only two places per agent
(`services/openclaw/execution.py`); the configuration never reaches a log or a client. What it
writes is in "Creating an agent already closed".

**Run** with a throwaway OpenClaw, `claude-cli` and rootless Podman 4.9.3, `sandbox: {mode: "all",
backend: "podman", network: "none"}`:

- `exec` and `read` run in the container. The host's files are out of reach, also through a symlink;
  `elevated`, `host: "gateway"` and the network are refused, and Claude's own shell is not offered.
- **In a sandbox `exec` is denied by default** (`exec denied: host=sandbox security=deny`) until
  `tools.exec.security` (or `mode`) allows it.
- Without a working Podman the whole turn fails (`sandbox_provisioning`); nothing falls back to the host.
- `config.patch` puts an agent in a sandbox, or takes its terminal away, from the next message on,
  without a restart. New limits do **not** reach a container already running, and
  `openclaw sandbox recreate` needs the Gateway stopped.

**How the gateway reads it.** It names the most exposed place the configuration allows: `sandbox.mode`
other than `all` counts as no sandbox (`non-main` leaves the main session out), and so does one with
extra host folders (`docker.binds`); `tools.exec.host:
"gateway"` or a usable `tools.elevated.allowFrom` take the terminal back to the server, and an unknown
profile counts as full. `tools.byProvider` and per-session overrides are not read. Two tools
are left out on purpose: `terminal`, which cannot open a terminal, only use one an operator opened for
that session and under the `exec` policy; and `ls`, which lists names without opening files.
An agent with a `multi-clawd` model, also as a fallback, counts as opening files of the server whatever
its `allow` and `deny` say, unless it has a sandbox or `tools.fs.workspaceOnly` ("Creating an agent
already closed"). Its terminal needs nothing more: the plugin always blocks Claude Code's `Bash` (`hostOwnedTools`). An
agent's own `model` with a primary replaces the default chain whole (read in the code of 2026.12.18). Not
seen: a model chosen for one session, one written as an alias, and `agentRuntime`.

`tools.effective` agreed for the five green-house agents that had a session. It is not used: without a
session it has no answer, so it would say nothing of a new agent.

**Not checked:** the third-party `clawd` CLI backend in a sandbox, and a sandbox with network.

## Creating an agent already closed (2026-12-26, server 2026.12.18)

**Run** against a throwaway OpenClaw with `claude-cli` and a scripted model. The gateway does it in
`services/agent_setup.py`, with the changes of `services/openclaw/closed_agents.py`.

- `config.get` answers in full to a client with `operator.write`/`admin`; with `operator.read` alone (what
  `openclaw gateway call` asks for) `sessions`, `agentToAgent`, `elevated` and `sandbox` are missing.
- `agents.create` rejects `tools`, so the agent is born open. One `config.patch {raw, baseHash}` with
  `agents.entries.<id>` creates it closed, in about 5 s and without a restart.
- `config.patch` **merges** into an agent that already exists: check that the id is free first. A stale
  `baseHash` is `INVALID_REQUEST`. Shortening a list needs its exact path in `replacePaths`.
- `UNAVAILABLE` may mean saved but not applied: read again. Limit: 30 writes per 60 s.
- The default workspace falls inside the default agent's folder: give one explicitly.
- `sessions.create` + `tools.effective {agentId, sessionKey}` checks an agent without sending a message. It
  listed 61 tools where the model was offered 68: good to confirm an absence, not as the exact list.
- Denying terminal and files left it with web search and fetch only; every forced call failed, native
  Claude tools included.
- `config.get` has `configRevisionHash` and `appliedConfigHash`: equal once the change is applied. Every
  change also sends the event `config.changed`.
- `config.patch` with `null` removes a key; `allow` and `alsoAllow` in the same block are refused.
  Adding an agent does not change `defaultId`. With `ownership: "explicit"`, an OpenClaw without
  `agents.entries` does not start; a fresh install with only the implicit agent was not tried.
- **Taking an agent out and back (2026-12-30, run on 2026.12.22).** `config.patch` with
  `agents.entries.<id>: null` takes out only the entry, in about 1 s: `chat.send` answers «Unknown agent id»
  and the workspace and sessions stay. Creating it again with the same workspace brings the history back.
  Every list inside the entry (also one added by hand, `skills`) must be in `replacePaths`, or it is
  `INVALID_REQUEST`.
- **`agents.delete` (same date).** With `deleteFiles: false` it still retires the conversations, so it is no
  way to keep an agent. With `true` it answers `{ok, agentId, removedBindings, removed: [{path, method:
  "trash"|"missing"}], failed: []}` after 3.5 s, waits up to 15 s for active runs and moves the files to the
  `~/.Trash` of OpenClaw's user, which nothing empties. It takes the folder from the entry, so
  put that back first. Either way it leaves a tombstone: that id cannot be created again.
  The entry goes first; if cleaning up fails after that it answers `UNAVAILABLE` and sending `agents.delete`
  again resumes it, until «not found» (`INVALID_REQUEST`) once done. OpenClaw also resumes it by itself when it starts. **Run** with a
  folder that could not be moved and with OpenClaw killed right after the entry went: nothing was left.
- **How the gateway uses it:** an agent removed in Fogar loses only its entry for 30 days; then
  `AgentSetup.erase` puts it back, closed, and calls `agents.delete` with its files. The id is never reused.
- Right after starting, `sessions.create` and `tools.effective` answer `UNAVAILABLE` for some seconds.
  Repeating `sessions.create` with the same key is fine.
- **Run** through the gateway itself: signup, repeated name, OpenClaw stopped and back, an agent opened by
  hand and closed again, and the three settings.
- **Another CLI backend needs one more key.** `allow` and `deny` only cover OpenClaw's own tools. Claude
  Code's (`Read`, `Write`, `Agent`, `Workflow`…) are taken away on every turn only for `claude-cli`; for
  any other backend, only if something asks for an exact tool list. `tools.fs.workspaceOnly: true` on the
  agent asks for it. **Seen live** with `multi-clawd` 2.7.4 (`clawd/…`): a closed agent without it kept 19
  native tools and could read its own folder; with it, a forced `Read` or `Write` is «No such tool
  available», in subagents too. `tools.effective` shows neither, so it cannot tell.
- **Changing one that exists** (2026-12-28, 2026.12.18 and 2026.12.22, through the gateway, with `claude-cli` and `clawd`):
  a shorter `tools.allow` reaches the next message of a conversation already open (`claude-cli` logs `cli
  session reset: … prompt-tools`), in 2–6 s. A list where nothing is installed (`["ha_*"]` without the Fogar
  plugin) offers **no** tool, not all of them. `name` and `model` alone are a hot reload too: the open
  conversation goes on with the new model, also from one backend to the other.
  On 2026.12.22 the model change was only seen from `clawd` to `claude-cli`.
- **Not checked:** the Fogar tools in such an agent, memory with an index, and an
  OpenClaw on another machine.

## Archived and deleted sessions (2026-12-28, server 2026.12.22)

**Run** against a throwaway OpenClaw with a scripted model; the automatic archiving was provoked with
`session.maintenance.pruneAfter: "15s"`.

- **OpenClaw archives on its own** a session unused for `session.maintenance.pruneAfter` (30 days by
  default): the row gets `archived: true`, `archivedAt` and `archiveReason: "age-retention"`, without
  `archivedBy`. By hand it is `"manual"`; over `maxEntries`, `"active-session-cap"` (read, not run).
- **`chat.send` to it is refused**, whatever the reason, and OpenClaw does not restore it:
  `{"code": "INVALID_REQUEST", "message": "Session \"<key>\" is archived. Restore it before starting new work."}`.
  No `details`: only the prose says why. The refusal is not stored: the same `idempotencyKey` is accepted
  once the session is restored.
- **`chat.history` still works** and leaves it archived: `sessionInfo.archived` is `true` and `sessionId` is
  the one the restore needs.
- **Restore:** `sessions.patch {key, archived: false, expectedSessionId}`. Without the id, `INVALID_REQUEST`
  («expectedSessionId required…»); with another one, `INVALID_REQUEST` and
  `details.reason: "session-changed"`. On an active session it is `ok`. The history is kept.
- **How the gateway reacts:** on `orchestrator_error` from a `chat.send`, the channel reads `chat.history`
  (`limit: 1`); if the session is archived it restores it and sends once more, with a new
  `idempotencyKey` (`ConversationChannel._send_restoring`). Whatever fails, the client gets the usual
  stable code.
- **`sessions.delete {key}`** removes the session but keeps a copy of its transcript on disk. With
  `purge: true` nothing is kept: it needs the exact `expectedSessionId`, refuses `deleteTranscript`, and
  answers `purgeStatus` `purged`, or `already-absent` if repeated.
- Deleting with a turn running stops it: `chat` `aborted` with `stopReason: "delete"`, then
  `sessions.changed` with `reason: "delete"`.
- A `chat.send` to a purged key creates the session again, empty.
- **Purging, in detail.** A key with no session answers `{ok, deleted: false, purgeStatus: "already-absent"}`
  with any `expectedSessionId`. A wrong id is `INVALID_REQUEST` with `details.reason: "session-changed"` and
  deletes nothing. Without `operator.admin`, `FORBIDDEN` with `details.code: "MISSING_SCOPE"`. An archived
  session is purged too. The params schema is closed: a server without `purge` refuses the request instead
  of deleting with a copy (read, not run).
- **A running run and a queued one** stop with the purge and did not come back in 8 s. A purge right after a
  first `chat.send`'s ack is `session-changed` (the session is created in between); aborting that run first
  gives `already-absent`.
- **A command the agent left in the background** (`exec` answers "still running… its exit wakes this
  conversation") is stopped by the purge too: it never finished and the session was not back 36 s later.
- **`chat.history` of a missing key** is `ok`, with `messages: []`, no `sessionId` and
  `sessionInfo.sessionId: null`, and does not create it. Right after a first message's ack it can fail.
- **A session of an agent that no longer exists** (`agents.delete`, without its files): `chat.history` is `ok`
  too, but `sessionInfo` has no `sessionId` field at all, and the purge answers `already-absent`. The text is
  still there: deleting the agent moved it to `session_transcript_archives` in that agent's own
  `openclaw-agent.sqlite`, out of reach of `sessions.delete`.
- **`/new` and `sessions.reset`** kept the same `sessionId`; after the purge no live row had the earlier text.
- **What is left on disk:** the text in free pages and the WAL of `openclaw-agent.sqlite`, and Claude Code's
  own copy in `~/.claude/projects` with the `claude-cli` runtime. Agent memory and `media/inbound` are not
  part of a session.
- **How the gateway reacts:** `services/conversation_deletion.py` (docs/architecture/conversations.md,
  "Deleting a conversation").

## First message of a new session, and `sessions.patch` at the same time (2026-12-28, server 2026.12.22)

**Run** against a throwaway OpenClaw with a scripted model, timing every request.

- **Breaking change:** a `chat.send` to a key with no session is acked before the session exists; it is
  created between the ack and the run's first event (`agent` lifecycle `start`, 50–300 ms later). A
  `sessions.patch` to that key in between creates it first and **the accepted run fails**: `chat`
  `state: "error"`, only prose («The original absent session no longer has its prepared creation source»),
  and usually the user message is not in the history either.
- Direct RPC, new keys, `claude-cli`: nothing after the ack 5/5 fine; `sessions.list` 4/4 fine;
  `sessions.title.prepare` 4/4 fine; `sessions.patch` right after the ack 0/4. Patching before the
  `chat.send` (already answered), on lifecycle `start` or later is fine (6/6 each; on the first event, also
  with `clawd`).
- **Patch and `chat.send` in flight together:** the send itself is refused, without an ack, as one of
  - `INVALID_REQUEST` with `details: {code: "SESSION_MUTATION_AUTHORIZATION_CHANGED", method, sessionKey}`;
  - `INVALID_REQUEST` with the same prose and no `details`;
  - `UNAVAILABLE` (`SessionMutationFactsUnavailableError…`), no `details`.

  Nothing was accepted: sent again, with the same `idempotencyKey` or a new one, it went out and the
  history had the message once (every time, both ways).
- **How the gateway reacts:** the automatic title was that patch, so the first message of every new
  conversation failed. It is now asked for when the run's turn opens (`ConversationChannel._open_run`). As a
  safety net, a send refused with that `details.code` is sent once more (`_send_restoring`); the two
  refusals without it, and a run that fails after its ack, are not retried.

## Files in a message (2026-12-28, server 2026.12.22)

Seen live with a fake model behind `clawd` and the embedded engine.

- **Sending:** `chat.send` takes `attachments: [{type?, mimeType, fileName, content: <base64>}]`. A misspelled
  field is dropped **without an error**. `message: ""` works if there is an attachment. An
  `INVALID_REQUEST` about one carries the **file name** in its message: never log or relay it.
- **Size:** `hello.policy.maxPayload` is 26 214 400. A larger frame closes the WebSocket (1009), shared by
  every conversation, so the gateway measures the frame before sending it.
- **Reading back:** the user row of `chat.history` has the clean text and `__openclaw.media:
  [{url: "media://inbound/…", contentType, kind, fileName, sizeBytes, width, height}]`, in the order they
  were sent. `fileName` comes back **unsanitised**. `idempotencyKey: "<runId>:user"`, at the top and in
  `__openclaw`, links the send to its row. `session.message` carries the same.
- **While it waits:** `pendingInputs.items[]` is `{id, runId, acceptedAt, state, message}`, whose message has the
  same `media`, `__openclaw.id` `"pending:<id>"` and **no** `idempotencyKey`: match it by `runId`.
- **Download:** `GET http(s)://<openclaw>/__openclaw__/assistant-media?source=…&sessionKey=…&messageId=…` with the
  shared token as Bearer. It does **not** check the session: whoever holds the token reads any file, so
  the gateway authorizes and only passes a `source` it has just read from that conversation's history.
- **What the model gets:** `clawd` loses images over 256 KiB **without a word**; OpenClaw recompresses (and may
  grow) those over 1200 px on their longer side; HEIC is lost; a scanned PDF may be too; docx cannot be
  read. Hence the gateway's limits.
- **PDF needs the bundled plugin `document-extract`.** With a `plugins.allow` that does not list it, the
  PDF is accepted, stored and downloadable, but the model gets nothing of it and the turn ends `done`
  **without a word** (seen on `clawd` and the embedded engine); with it, its text arrives. txt, csv and
  json arrive either way.
- **Steer:** a message with only an image, absorbed into a running turn (embedded engine), keeps its
  `media` and `idempotencyKey` in the history, next to `steerTargetRunId`, and its image reaches the model.
- `sessions.list` derives no title from a first message without text.

## Files in a reply (2026-12-31, server 2026.12.22)

Seen live on a throwaway OpenClaw with a fake model: the embedded engine and, where it says so, `claude-cli`.
Not checked with `clawd` nor with a real account. Real shapes, cleaned: `tests/fixtures/openclaw_reply_files.json`.

The agent delivers a file with a line `MEDIA:<path>` in its text, or with the `message` tool
(`action: "send"`, `media` or `attachments: [{media}]`). OpenClaw copies it to its managed media and puts a
block in the assistant row of `chat.history`, where the line was. **Not always in the agent's order:** a file that
does not exist goes last (3 of 3), and the same file twice gives one block, where it was first (2 of 2):

| Block | Fields |
|---|---|
| `image` | `artifactId`, `alt` (the name), `mimeType`, `width`, `height`, `sizeBytes`, `url`, `openUrl` |
| `attachment` | `attachment: {artifactId, kind: "document", label (the name), mimeType, sizeBytes, url}` |
| `audio` | `artifactId`, `fileName`, `mimeType`, `sizeBytes`, `playback`, `url`, `openUrl`, plus a text block «Audio reply» OpenClaw adds |
| `attachment_error` | `attachment: {code, kind, label, mimeType?}`: that file was not delivered |

- **`attachment_error` codes seen:** `file-not-found`, `unsupported-format` (svg, html, unknown binary, no
  extension, content that is not what the name says), `file-too-large`, `delivery-failed` (an https address
  that did not answer), `invalid-reference` (an http or loopback address; its label is «Media not attached»).
  It can be the whole reply.
- **A cron that hands over a document with the line** (2026.12.22, live) leaves its name in the text and an
  `attachment` without `artifactId`, `url` or size, the same whether the file exists or not: there is nothing to
  read it with, and it goes as not delivered. Audio, the same; an image comes whole. All of it is already in its
  `session.message`. A reply being saved never shows that block: 25,568 reads of `chat.history` over 48 turns
  (image, documents, audio; `claude-cli` too) went from the line to the block with its `artifactId`.
- **Text around a file** comes in separate text blocks: joined with nothing they lose the line break the live text has.
- **One turn, several rows.** A file sent before a tool call stays in that row (`stopReason: "toolUse"`), and a
  steered message has its own: the last row of the turn may have none.
- `MEDIA:` inside a sentence or a code fence is ordinary text.

**When it arrives.** Never in the `final`, and never in a second `session.message`:

| | Before `final` | `final` | After |
|---|---|---|---|
| Embedded engine | `agent` stream `assistant` with `data.mediaUrls` (local paths), 9–55 ms before; `session.message` with the raw text, `MEDIA:` line included | clean text; **no `message`** if there was none | the block, 34–430 ms later (35 runs, up to 40 MB; one read at 845 ms; once about 2.3 s, with the machine overloaded) |
| `claude-cli` | no `mediaUrls`; the `MEDIA:` line comes in the deltas, cut anywhere, and in `session.message` | the text **with** the line | the block, 117–258 ms later (3 runs) |
| `message` tool | its `tool` events; the file and its text go to a row of their own (`model: "delivery-mirror"`), without `session.message` or deltas | no `message` | nothing: the row is already there |

- The only sign that the block is in is `sessions.changed` with `phase: "message"` and the `sessionKey`: no
  message id, no run id. Until then the history has the raw text, line included. A file named before a long tool
  call also waits for the end of the run: its row was still raw 16 s later.
- `__openclaw.recordTimestampMs` is when a row was saved; `timestamp` can be seconds earlier.
- **The `message` tool through `claude-cli`** (`mcp__…__message`): the `result` of its `session.tool` has no `details` (no `sourceReply`),
  only the text «Sent visible reply to the current source conversation via internal-ui.» and the call's `args`; its text does come
  after, as a `chat` delta (`replace`) and in the `final`.
- **The `message` tool with a bad file** (missing, or a type it refuses) sends nothing, not even its text or the good files:
  the tool result is an error that the agent reads, and there is no row and no `attachment_error`.
- **A run that a background command wakes up does not deliver a `MEDIA:` line** (embedded engine, 2 of 2): the
  history keeps the raw line for good. The `message` tool does deliver from such a run (1 of 1).
- `messages.visibleReplies: "message_tool"`: a `MEDIA:` line in the final text is not delivered either, and stays raw;
  the turn then runs once more.
- **Cancelled:** with `chat.abort` after the line, the row keeps the partial text without it and no file.
  Aborting right after the `final` answers `aborted: false` and the file arrives.
- Another connected client gets the same frames and the same blocks.

**Limits.** `agents.defaults.mediaMaxMb` (default 5 MiB) caps a document: 5 242 677 bytes pass, 5 243 077 give
`file-too-large`. A larger image is recompressed without a word: 6.3 MB of PNG became 2.9 MB of JPEG that is
still called `.png`, and 5000×50 became 2000×20. So `mimeType` may not match the name's extension. The name
comes as it is: accents, emoji and 180 characters kept, `<` and `>` lost. An empty file has `sizeBytes: 0`.

**Download: `artifacts.download {sessionKey, artifactId}`** (`operator.read`). It never gave base64: always
`{artifact: {…, download: {mode: "url"}}, url, expiresAt}`, a path on OpenClaw's own HTTP with a ticket that lasts
5 minutes. Up to 41 943 235 bytes came back identical (sha256). `url` and `openUrl` of a block are never for a client.

| What happens | Answer |
|---|---|
| Another conversation's file, unknown id, deleted from the disk, conversation reset or purged | `INVALID_REQUEST`, `details.type: "artifact_not_found"` |
| No `operator.read` | `FORBIDDEN`, `details.code: "MISSING_SCOPE"` |
| An OpenClaw without the method | `INVALID_REQUEST`, `unknown method: …`, without `details` |
| A temporary file OpenClaw no longer keeps (**read in its build, not seen**) | `details.type: "artifact_file_expired"` |
| A source it does not hand out (**read in its build, not seen**) | `details.type: "artifact_download_unsupported"` |

**What lasts.** The block and its bytes survive a restart and archiving. If the file is deleted from the disk the
block stays and the download fails. `sessions.reset` and `sessions.delete` with `purge` take the block away, and the
file cannot be downloaded, although it may stay on the disk for a while. `attachments.ttlHours` skips these files (read in its
build), so an ordinary delivered file does not expire with time.

## Change log of this file

- **2026-12-31**: "Files in a reply": blocks, when they arrive, limits, download and what lasts, on 2026.12.22.
- **2026-12-28**: "Files in a message": sending, history, `pendingInputs`, download and what is lost on the
  way to the model, on 2026.12.22.
- **2026-12-28**: "Archived and deleted sessions": purging in detail (absent, wrong id, scope, running and
  queued runs, what stays on disk), on 2026.12.22.
- **2026-12-28**: "First message of a new session": a `sessions.patch` between the ack and the run's start
  makes it fail, on 2026.12.22.
- **2026-12-28**: "Archived and deleted sessions": automatic archiving, the refused `chat.send`, how to
  restore, and deleting with and without `purge`, on 2026.12.22.
- **2026-12-28**: a closed agent that exists changes its tools, name or model in place, seen on 2026.12.18 and 2026.12.22;
  creating one closed works the same on 2026.12.22.
- **2026-12-30**: "Creating an agent already closed": taking one out and back, and `agents.delete`, on 2026.12.22.
- **2026-12-27**: "How the gateway reads it": agents on `multi-clawd` keep Claude Code's file tools.
- **2026-12-26**: a closed agent also needs `tools.fs.workspaceOnly` for CLI backends other than
  `claude-cli` (seen live with `clawd`).
- **2026-12-26**: the gateway creates closed agents with `config.patch`; applied hashes, `null`, start-up
  `UNAVAILABLE` and `config.changed`, seen on 2026.12.18.
- **2026-12-26**: "Creating an agent already closed": `config.patch`, `agents.create` and
  `tools.effective`, tried on 2026.12.18.
- **2026-12-26**: "Where an agent runs its commands": `config.get`, sandboxes with `claude-cli` tried on
  2026.12.18, and how the gateway reads them.
- **2026-12-25**: "Isolation between agents, and between people": what one agent reaches of another
  with each `tools.sessions.visibility`, tested on 2026.12.18.
- **2026-12-22**: "Conversation titles": `sessions.title.prepare`, `sessions.patch` `autoLabel` and how
  the gateway uses them.
- **2026-12-21**: "Session groups": `category`, `sessions.groups.*` and how the gateway uses them.
- **2026-12-08**: the `ha` family (`ha_overview`, `ha_search`, `ha_act`), the first gateway-served
  tools.

- **2026-12-08**: gateway-served tools, the `call_check` capability, `"check": true` in
  `fogar.catalog` and the `kind: "check"` message of `fogar.nextCall` (plugin 0.6.0). Documented
  `capabilities` of `fogar.hello` and `toolCallId` in `fogar.nextCall`, which were missing.

- **2026-12-03**: "The Fogar plugin": the four `fogar.*` methods (`operator.write`; `request()` now
  allows `READ_METHODS | PLUGIN_METHODS`), the long wait observed 2026-12-02 on 2026.11.13 and
  repeated with the gateway's device identity, unknown method = `INVALID_REQUEST`, audiences of 7
  days / 200, and what happens on timeouts and drops. `profileAccess` not recorded.

- **2026-12-01**: how the gateway reacts, #465 (no server change): an `assistant`
  `session.message` with text names its run's open turn (`RunInfo.turn`, or the push waiting for
  a cron's reply when it has no `runId`) by its `messageId` (= `chat.history` `__openclaw.id`,
  "Stable message ids"); the last one wins, and `turn_end` carries it as `message_id`. The
  gateway never waits for it: if it comes after the run's `final` the field is left out. **Not
  observed live yet:** whether, in a normal run, the assistant `session.message` arrives before
  or after the `chat` `final` (a cron's comes before its push ends, by construction).

- **2026-11-30**: «Review against the official docs» (server 2026.11.7, #456): the events the
  gateway now ignores on purpose, and where the official docs differ (titles, `caps`, crash
  resume, `chat.send`/`chat.abort` fields, `errorDetail`, auth codes). `tick`, `update.available`
  and `sessions.changed` join «Events seen and not handled». The `queueMode` notes from 2026-11-24
  («untested live») are superseded by the 2026-11-25 live try; the gateway still sends none.
  Also what changed up to release 2026.11.12 and upstream `main` (`0977b96`): nothing breaks the
  gateway; server capability markers, input receipts and new `sessions.changed` reasons.

- **2026-11-28**: a push run launched from outside (`openclaw agent --session-key …`, server
  2026.11.7) ended live with half its text: its lifecycle `end` comes before its last deltas and
  its `final` (as already written for a drained run in "mode `followup`"), and the push closed at
  the `end`. Now a push ends on its answer being complete (its `chat` terminal, or for a cron its
  `assistant` `session.message`), never on lifecycle `end` nor on a fixed wait
  (`PUSH_REPLY_GRACE_S` is gone); only `TURN_TIMEOUT_S` stays as a safety net. DEBUG lines
  (`push: fin de su run awaits_reply=…`, `push: chat … tras el fin de su run tail_len=…`, `push:
  final sin texto, espera su session.message`, `push: respuesta por session.message tail_len=…`)
  show the order live. A user turn ends only on its `chat` terminal, so it never lost this tail.

- **2026-11-28**: "mode `steer`": the deltas of the absorbing run's first message stop at the
  absorption (seen live, every time); the gateway completes that message from its `assistant`
  `session.message` if it comes before the steer mark (assumption, not captured).

- **2026-11-28**: "mode `steer`" gains the text of the absorbing run: two assistant messages in
  one run, a `final` that joins them with `"\n\n"`, and how `ChatTextTracker` separates them
  without repeating text (deduced from the panel, not captured).

- **2026-11-28**: "Aborts while OpenClaw is down": owed aborts (at the reconnection and on the
  run's first frame), a push ends with the drop, a `chat.send` without ack is aborted by its
  `idempotencyKey`, and the closed-push memory survives a dropped channel.

- **2026-11-25**: "Live check of 5.0" gains a second restart and how the gateway now reacts:
  - `pendingInputs` is empty at the reconnection and lists the queued message again ~13 s
    later;
  - a recovery input's `runId` is not its run's;
  - `RECONNECT_GRACE_S` goes to 45 s;
  - unlisted runs are re-read for up to `RECOVERY_WINDOW_S` (30 s);
  - `aborted` with `stopReason: "restart"` no longer withdraws.
- **2026-11-25**: added "Live check of 5.0" (server 2026.11.7 `e31bbf0`, observed live on
  mi-servidor against the `next/5.0` gateway).
  - Confirmed:
    - `runId` == `idempotencyKey`;
    - the shape of `inFlightRun` (only while a run is active);
    - `pendingInputs` items (their `id` = the later `session.message` `messageId`;
      `queuedCount` stays 0);
    - `steer` absorbs only at a model-call boundary.
  - First live try: the per-message `queueMode: "followup"` works.
  - Cron runs bound to a session send no deltas; their reply comes only as an `assistant`
    `session.message` after the `final`. The gateway showed an empty push; it now waits for that
    message and sends its text (until 2026-11-28 for at most `PUSH_REPLY_GRACE_S`, 3 s).
  - On restart, OpenClaw:
    - aborts queued runs with `stopReason: "restart"`;
    - then re-runs them with their original `runId`;
    - re-runs the interrupted run under a new `runId`.

  The gateway reports the queued message `withdrawn` and drops its answer.
- **2026-11-25**: "C3 queue behaviour" gains the final review of 5.0 PR 2b (#406): stopping
  between turns takes the next run, finished own runs are remembered against ghost pushes,
  `TURN_QUEUE_MAX` overflow fails the run, and the untested `runId == idempotencyKey` idea.

- **2026-11-24**: "C3 queue behaviour" gains how the gateway reacts in 5.0 PR 2b.3 (#406): `/v1`
  goes through the conversation's channel and waits for calm instead of sending `queueMode`
  (untested live); no whole-key `chat.abort` left; `turn_in_progress` no longer sent. Review
  fixes: `turn_absorbed`, the calm wait capped at `TURN_TIMEOUT_S`, a `chat.send` whose sender
  left is aborted by `runId` once acked.

- **2026-11-24**: "C3 queue behaviour" gains how the gateway reacts in 5.0 PR 2b.2 (#406): a
  `user` `session.message` is read (ids and `steerTargetRunId`, updated by `messageId`), absorbed
  runs, the exact terminals of a run that never opened, a push opens on its first event,
  `pendingInputs` re-read on reconnect (the `inFlightRun` shape is unverified).

- **2026-11-24**: "C3 queue behaviour" gains how the gateway reacts in 5.0 PR 2b.1 (#406): no
  abort before `chat.send`, `chat.abort` by `runId`, a run opens on its first event, frames
  held until the ack.

- **2026-11-23**: "Failure fields over the WebSocket" gains how the gateway classifies them (#397).

- **2026-11-23**: added "C3 queue behaviour and failure fields" (server 2026.11.7, observed live
  on mi-servidor with agent `e2e` (no `main` agent there) and read in the package source; #406,
  #397). **Breaking change — 2026.11.7:** a run drained from the queue gets no lifecycle `start`
  (a `seq gap` `agent` `stream:"error"` instead), the `final` of a queued or absorbed run carries
  no `message`, and `activeRunIds` includes queued runs. Also: `steer` is the default and folds a
  concurrent `chat.send` into the active run (`steerTargetRunId`, an empty `final` for the absorbed
  run), `followup` runs queued messages as their own turns, `chat.abort` with a queued `runId`
  cancels only that message, `chat.history` `pendingInputs` lists pending messages,
  `sessions.list` `effectiveQueueMode`, history ids = `session.message` ids, and the `errorKind`/
  `errorDetail` failure fields.
- **2026-11-23**: added "`session.message`" (server 2026.11.7): known and ignored, no longer
  logged as drift. Pre-M19 keys are no longer imported and an unindexed push key reaches no
  client (gateway 4.0.1).
- **2026-11-17**: lone surrogates: a frame whose `id` or `payload.runIds` would change by cleaning,
  or whose `payload` would stop being an object, is dropped; a rejected device token is deleted
  only if it is still the stored one (audit 3.0 r6, B-r6-1..3).
- **2026-11-16**: lone surrogates: the halves of an emoji split between two `chat` deltas are
  joined before cleaning; binary frames are always cleaned (audit 3.0 r4, B-r4-1, C-r4-1).
- **2026-11-16**: "Frame size, malformed frames and connection end" gains lone surrogates
  (audit 3.0 r3, G-r3-1): dropped on parse, without a replacement character.
- **2026-11-15**: "Discovering Available Agents" no longer says the gateway does not request
  `operator.admin` (it does since 2026-11-13; audit 3.0, B-3) and gives `config.get`'s scope from
  the "Method → scope" table (`operator.read`).
- **2026-11-15**: "Session key carries the conversation" gains "The whole key is lower-cased by
  OpenClaw" (server 2026.10.5, audit 3.0, C-1): events come back with the lower-case key and the
  `chat.send` ack lists the key as sent in `sessionKeyAliases`; the gateway lower-cases agent ids
  and keys before sending.

- **2026-11-13**: added "Device identity, pairing and `operator.admin`" (server 2026.10.5, read in
  the package source; the local admin path probed live): the gateway asks for `operator.admin`,
  signs every `connect` (device auth v3), stores and prefers the device token issued after a
  remote pairing, falls back to the shared token when it is refused, and reports
  `PAIRING_REQUIRED` with the approval command. The token hint is `openclaw gateway auth-token --show`.
  Review the same day: onboard always tests the shared token, a missing device proof is its own
  error (`orchestrator_device_identity_required`), the access resets on failure/drop/close,
  unannounced scopes are unknown (`None`), broader scopes on the same token are stored, and the
  identity file is locked (`flock`) and copied by `migrate`. Signature verified live against a
  2026.10.5 on loopback (hello-ok read/write/admin, `shared_token`/`not_required`).

- **2026-11-14**: added "Reading sessions: `sessions.list` and `chat.history`" (server 2026.10.5,
  observed live on loopback and read in the package source); "Session key carries the
  conversation" replaces "…per-client identity": the key is now `agent:{agent}:fogar-{conversation}`,
  pre-M19 keys are imported as `legacy` conversations, push is routed by an in-memory index.
- **2026-11-14**: added "`agent` events of streams other than `lifecycle`" (server 2026.10.5,
  read in the package source): only `stream:"lifecycle"` opens or ends a push now; an `item`
  `end` used to close the open push. Startup phases of a push that arrive before its
  `agent start` are kept and sent when it opens.
- **2026-11-14**: added "Startup phases and tool progress" (server 2026.10.5, read in the package
  source, issue #254): the full `chat` `state:"status"` phase set, where it comes from, retries;
  the gateway now forwards them and the tool names as `turn_progress`.
- **2026-11-14**: added "How the gateway uses `runId`" (M19, issues #285/#286): `runId`
  correlation of turns, tombstones for every aborted run, push turn budget. No server change.
- **2026-11-06**: added "Connect deadline and `chat.send` session keys" (server 2026.11.1, read in
  the package source): the handshake deadline is now 30 s and `chat.send` rejects session keys
  that do not identify an agent; no gateway change needed.
- **2026-11-06**: added "Token rejected on `connect`, and `/healthz`" (server 2026.11.1, read in
  the package source); the spent startup budget now raises `OrchestratorStartingError`, and an
  `ok:false` answer to `connect` raises `OrchestratorRejectedError` (both keep the stable code).
- **2026-11-06**: added "OpenClaw still starting: `UNAVAILABLE` / `startup-sidecars`" (server
  2026.11.1): `connect()` retries that rejection on a new socket for up to 30 s; the `connect`
  frame carries `client.displayName: "fogar-gateway"`.
- **2026-11-01**: added "Agent failure after the turn was accepted" (issue #300): `chat`
  `state: "error"` and `agent` `phase: "error"` are terminal.
- **2026-10-28**: minimum supported server is now **2026.6.11** (issue #262). Removed the
  pre-2026.6.11 compatibility: a `res` with `ok:true` + `status: "done"` no longer ends a turn
  (only `chat` `state: "final"` or a `res` with `ok:false` does), and `hello-ok`'s
  `snapshot.agents[]` / `snapshot.defaultAgentId` are no longer read (roster only from
  `agents.list`, default agent from `agents.list`'s `defaultId` when present, else
  `snapshot.sessionDefaults.defaultAgentId`). Also dropped the unused frame builders `chat.history`,
  `chat.inject`, `sessions.steer`, `sessions.list`, `agent.identity.get`, `models.list` and
  `models.authStatus` (the methods themselves are unchanged server-side).
- **2026-10-23**: added "`runId`, `chat.abort` and a concurrent `chat.send`" (issue #219).
- **2026-10-20**: documented the official delta/replace/snapshot semantics (issue #243).
- **2026-10-20**: added "Breaking change — OpenClaw 2026.10.5" (issue #241): `final` carries the full text without `deltaText`.
- **2026-10-19**: added "Errors toward clients and handshake failures" (issue #228).
- **2026-10-18**: added "Frame size, malformed frames and connection end" (issue #213).

- **2026-10-08**: added "Session key carries the per-client identity" — documents the
  `agent:{agent}:{client.id}` convention introduced by #52/#105 (issue #119). No server-side
  protocol change; this records how the gateway uses `sessionKey`.
- **2026-07-18**: added "No per-session/per-message system-prompt hook exists" — researched
  while resolving issue #100. Confirmed against OpenClaw's own source (`chat.send`'s strict
  TypeBox schema, `chat.inject`'s assistant-role transcript-write behavior, `sessions.patch`'s
  full field list) that there is no wire-level way to set a per-client system prompt today.
- **2026-07-10**: added the issue #84 mitigation note — `FogarBridge` now collapses multiple
  OpenClaw agent start/end pairs into a single client-facing turn_start/turn_end. Previously
  the bridge was emitting one pair per agent event, causing the voice client (and any other client)
  to log 2–4 duplicate `turn_start`/`turn_end` frames per user message during tool use.
- **2026-07-03**: created. Documents the v2026.6.11 breaking changes (agents.list, chat
  completion signal), the `session.tool` event shape, and the multi-turn-per-message nuance —
  all discovered live while implementing PRs #70, #71, and the `tests/e2e/` suite (#74).
