# Speed work

Requirements, not roles: whoever leads decides how to split the work.

## Measure

- Use fakes (`tests/fakes/`, `tests/integration/conftest.py`), a temporary `FOGAR_GATEWAY_HOME` and your own port. Never the installed gateway, its DB or the real OpenClaw.
- Time the real code path. Report median, p95, spread and machine load. A script takes about a minute; nothing heavy runs alongside it.
- What a person notices: time to the first text and the first audio, cost per message with several sessions attached, start-up, memory over time, weight and load of the panel.
- Usual suspects: work repeated per token, audio frame or request; blocking calls on the event loop; N+1 queries; unneeded serialisation; growth over time.

## A finding

File and line, what happens and how often, measured cost, proposed change, expected gain, which invariant it touches and the command that reproduces the number. Without a measurement it is a hypothesis. "Nothing worth changing here" is a valid result.

## A change

- Before and after with the same script, machine and load. If the gain is not larger than the noise, drop the change.
- Smallest change that solves the cause; no new dependency, wire, scope or log change along the way. One commit each, with both numbers in the body.
- `ruff`, `mypy` and `pytest` green (in `web/`: `pnpm typecheck`, `pnpm test`, `pnpm build`), and its entry in `docs/architecture/` updated if the behaviour changed.

## The review

Someone who did not write it repeats the measurement and looks for what speed changes usually break: order of messages, one `turn_end` per `turn_start`, cancellation, stale caches after a permission or role change, privacy between people, text in logs, slow clients, reconnection.
