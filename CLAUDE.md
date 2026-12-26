# CLAUDE.md

Guidance for Claude Code in this repository. Reference docs live elsewhere; link to them, don't copy them here:

- [`README.md`](README.md) — endpoints (`/ws/stream`, `/auth`, `/conversations`, `/home`, `/system`, `/v1/*`, `/healthz`, `/ready`), `/v1` auth, configuration summary.
- [`docs/client-protocol.md`](docs/client-protocol.md) — the WebSocket protocol clients implement (handshake, `ready`, messages, close codes, error codes, timeouts).
- [`docs/openclaw-protocol.md`](docs/openclaw-protocol.md) — OpenClaw wire protocol as observed (minimum server 2026.6.11).
- [`docs/architecture/`](docs/architecture/) — how each module behaves and why, by area (table below).
- [`.env.sample`](.env.sample) — every `Settings` field with its default (`tests/unit/test_env_sample.py` keeps them in sync with `src/fogar_gateway/core/config.py`).

Roadmap, specs, plans, decisions and audits live **only in Obsidian** (see [`docs/obsidian-sync.md`](docs/obsidian-sync.md) for how to find them); issues, milestones and releases live in GitHub.

## Commands

```bash
# Dev server. Config and DB live in <base> (FOGAR_GATEWAY_HOME or ~/.fogar-gateway), never the cwd;
# the gateway refuses to start without a DB, so run `fogar-gw init` once per base.
fogar-gw init
uvicorn fogar_gateway.main:app --port 8004 --reload    # or `fogar-gw serve` (production settings)
sh scripts/build-web.sh                               # web/ → src/fogar_gateway/web/ (what `/` serves; `pnpm build` alone leaves it in web/dist)

# New migration (Alembic lives inside the package)
alembic -c src/fogar_gateway/alembic.ini revision --autogenerate -m "…"

# Use the repo venv (.venv, `uv sync --extra dev`: exact versions from uv.lock), never the system python
# Changed a dependency in pyproject.toml? Run `uv lock` and commit uv.lock too (CI uses `uv sync --locked`)
PYTHONPATH=. pytest                                   # pytest.ini adds -m "not e2e_real and not live"
PYTHONPATH=. pytest tests/integration/test_admin_clients.py
PYTHONPATH=. pytest -k "test_create_client_minimal"
ruff check src/ tests/
mypy                                                  # [tool.mypy] files = ["src"]

docker compose up

# Admin CLI (talks to /home and /system, never writes the DB; doctor/config also work with the gateway stopped)
fogar-gw                                               # interactive menu on a TTY, help otherwise
fogar-gw [--home DIR] init | serve [--create-db]      # new install; start the gateway
fogar-gw onboard [--answers FILE] [--no-service]      # setup wizard: OpenClaw, voice, service, dashboard handoff; refuses a unit of another base
fogar-gw token                                         # machine token (ADMIN_TOKEN: CLI and recovery), only to a terminal
fogar-gw doctor | config show|get|validate|set|unset | status | version
fogar-gw plugin check | update [VERSION] [--yes]       # the Fogar plugin of OpenClaw: published versions; install one (OpenClaw on this machine) and wait
fogar-gw install [--exe PATH] | uninstall | start | stop | restart   # systemd user service; install/start/stop/restart refuse a unit of another base
fogar-gw migrate --from-docker DIR                    # copy a Docker install (.env + DB) to native; see README
fogar-gw logs [-f] [-n N] [--level L] [--session ID]
fogar-gw clients list | show <ref> | add --name … | edit <ref> | enable|disable|rotate-key|remove <ref>
fogar-gw pair [--type …] [--set …] [--no-wait]        # pairing code for a client to self-register
fogar-gw roles list | permissions | add NAME [--from ROLE] [--allow P…] [--deny P…] | edit | remove   # custom roles; remove on a built-in = back to default
fogar-gw users list | add NAME [--role owner|admin|member|ROLE] [--agent A] (--allow-agent A… | --all-agents) | edit | enable | disable | reset-password | remove   # people (M20); passwords hidden or on stdin
docker exec fogar_gateway fogar-gw …                    # inside the container
```

CI (`.github/workflows/test.yml`, installs from `uv.lock`) runs ruff, mypy and pytest over `tests/unit`, `tests/contract` and `tests/integration`: run all three locally before opening a PR. `tests/e2e` (marker `e2e_real`, real OpenClaw) and `tests/live` (marker `live`, real ElevenLabs, `FOGAR_GW_LIVE=1`) only run on demand; see the README. The `installer-smoke` job runs `install.sh` (native installer at the repo root, published as a release asset) and `fogar-gw onboard --answers` against fake OpenClaw/TTS under a real systemd user session.

## What this is

Fogar's front door at home: every device (Fogar TV, the voice client for Mac and Android/Termux, the iPhone app, Home Assistant; an ESP32 client is planned, not built) discovers it, pairs with a code and talks to it; it bridges them to OpenClaw and to speech, and it is administered from its own web panel (`/`) and the `fogar-gw` CLI, installed by `install.sh` + `fogar-gw onboard`. Client identity and per-client config live in a local SQLite DB (`<base>/data/gateway.db`, Alembic migrations applied at startup). One `FogarBridge` per WebSocket session talks to OpenClaw (orchestrator, the only fatal dependency), an STT provider and a TTS provider. One process per DB: `SINGLE_PROCESS_LOCK` takes a `flock` on `gateway.lock` next to the DB; multi-worker is not supported.

## Where things are (`src/fogar_gateway/`)

Before you change a module, read its entry in the area document: it holds the ordering, privacy and compatibility details that the code alone does not show. Read only the area you touch.

| You touch | Read first |
|---|---|
| `/ws/stream`, `/conversations`, `/events`, `/v1`; `services/` `bridge`, `channel`, `turns`, `turn_progress`, `conversations`, `events`, `outbound`, `pacing`, `openclaw/` | [`conversations.md`](docs/architecture/conversations.md) |
| `api/deps.py`, `/auth`, `/pair`, scopes, roles, agents a person may use, `services/authz/`, `audit`, `db_client`, `pairing` | [`identity-and-permissions.md`](docs/architecture/identity-and-permissions.md) |
| `/ws/ha`, `/home/ha*`, `services/ha_link.py`, `services/ha/` | [`home-assistant.md`](docs/architecture/home-assistant.md) |
| `services/speech/`, dictation, voice settings and restart (`config_routes`, `supervisor`), vocabulary and its learning | [`voice.md`](docs/architecture/voice.md) |
| Notify device, mDNS, presence, `/say`, reminders, timers, notices, home time | [`devices-and-notices.md`](docs/architecture/devices-and-notices.md) |
| `services/tools/`, `/tools`, the plugin's updates, link previews | [`tools.md`](docs/architecture/tools.md) |
| `main.py`, `paths.py`, `access.py`, `core/`, `db/`, `models/`, `/home`, `/system`, health, the web's server side, reconnection, stats | [`platform.md`](docs/architecture/platform.md) |
| `cli/` | [`cli.md`](docs/architecture/cli.md) |

The hot path of a turn is `api/routes.py` → `services/bridge.py` → `services/turns.py` → `services/channel.py` → `services/openclaw/`, and back out through `services/outbound.py`. The panel is `web/` (Vue + TypeScript).

## Hard invariants

Breaking any of these is a bug, whatever the change is for. These are summaries: **read the full rule in [`invariants.md`](docs/architecture/invariants.md) before touching what it covers.**

- **Secrets never reach logs or Obsidian**, not even as a prefix: device tokens, `client_key`, the OpenClaw device identity, pairing codes. The API returns a device key only when it creates, rotates or pairs it, and the OpenClaw identity never. Correlate with `fp=` (`fingerprint_key`). Log validation errors as field + error type only.
- **No personal content in logs at INFO or above, tracker `meta`, stats or errors**: user text, tool arguments and results, Home Assistant names/states/`entity_id`. Vocabulary, reminder and notice texts: at no level. Record lengths. Never turn on SQLAlchemy's engine logging.
- **Every route needs a scope** (`require_scope`) except the listed public ones; visibility (`Conversation.visible_to`) applies on top. A private conversation, turn or push never reaches a home device or another person.
- **Clients only see stable error codes**, never exception text or OpenClaw's raw error.
- **One channel per conversation** owns its OpenClaw runs. Opening a conversation closes nobody, speaking never cuts, only an explicit `cancel`/interrupt/withdraw aborts, always by `runId`.
- **Exactly one `turn_end` per `turn_start` on each socket**, on every path; all client output goes through the session's `QueuedSender`, in order.
- **`/events` follows the channel's delivery rules**; its snapshot and `as_of` are read with no await in between.
- **Only OpenClaw is fatal.** Speech failures degrade the session; Home Assistant failures never close the bridge.
- **No lost errors, no swallowed foreign cancellation**: catch broadly only at boundaries (with the `noqa` reason), teardown through `Teardown`.
- **Close codes are the contract** (`models/close_codes.py`, `send_close`): a new or retired one also changes `docs/client-protocol.md` §13 and `web/src/lib/closeCodes.ts`.
- **Home Assistant**: closed attribute list and action catalog, the policy fails closed, never a `code`.
- **Device tools**: the gateway decides every call again; `say` and presence never touch a conversation or the DB.
- **Addresses in settings are `host:port`** without protocol (only `PUBLIC_URLS` are URLs).
- **Nothing resolves against the working directory, and no DB is created silently.** New clients only through `create_client_record`.
- **OpenClaw drift** is written, dated, in `docs/openclaw-protocol.md`.
- `.env.sample` lists every `Settings` field; `/home` and `/system` input is validated in `admin_schemas.py`.

## Testing notes

- `tests/unit` (bridge and services with light fakes), `tests/contract` (the same battery against every networked speech adapter, fakes in `tests/fakes/`; `off` has no upstream and is covered by `tests/unit/test_speech_off.py`), `tests/integration` (`TestClient`, fake upstreams; a few use real uvicorn).
- `tests/integration/conftest.py`: `db_engine` (autouse) puts a file-backed SQLite in `tmp_path` into `fogar_gateway.db.database._engine`; `_skip_lifespan_migrations` and `_noop_dispose_engine` (autouse) keep the lifespan off that DB; `seed_client` (not autouse — admin tests need an empty DB) inserts `VALID_KEY`/`CLIENT_ID`; `client` is a full `TestClient` with a mock orchestrator.
- `tests/conftest.py` points `FOGAR_GATEWAY_HOME` at a temp dir **before** the first `fogar_gateway` import (so the suite never reads or writes the real `~/.fogar-gateway`; subprocesses inherit it), disables the single-process lock, resets `gateway_stats` and forces `ELEVENLABS_API_KEY=None` for every test.
- If imports of `src`/`tests` fail oddly, check the Python environment for stray `.pth` files or a foreign `tests` package before assuming the code is broken.

## Working with subagents

- Give each subagent one objective, its own files, what is out of scope, how to check it is done and what to return. Name the area document it must read.
- Fan out reading, measuring and reviewing freely. Two agents never edit the same file at once: `channel.py`, `turns.py` and `bridge.py` count as one unit.
- Whoever writes a change never reviews it. Project agents (`.claude/agents/`): `perf-investigator` (measures, edits nothing in `src/`), `implementer` (own worktree), `change-reviewer` (tries to refute the change and its numbers).
- A performance change needs a before and an after from the same script, machine and load, and the behaviour tests green. No measurable gain, no change.
- Measure against fakes and a temporary `FOGAR_GATEWAY_HOME`. Never against the installed gateway, its DB or the real OpenClaw.

## Obsidian

GitHub and the Obsidian vault must agree. Before starting an issue read its note, and on every change of state of an issue, PR or release update both, following [`docs/obsidian-sync.md`](docs/obsidian-sync.md). End the session with one line in `Actividad IA` of the daily note. If Obsidian is unavailable, do not retry in a loop: say in the PR that it is left unsynced.

## Keeping this file small

It loads in every session and every subagent, so it holds only what everyone needs. Module detail goes in `docs/architecture/`; `tests/unit/test_claude_md.py` fails above 16 KB.

<!-- BEGIN:fogar-skills -->
Shared agent skills and when to use them:
@AGENTS.md
<!-- END:fogar-skills -->
