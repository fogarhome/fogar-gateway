# Process, home and system API, storage

How each module of `src/fogar_gateway/` in this area behaves, and why. Update the entry in the same PR that changes the behaviour. Rules that must never break: [invariants.md](invariants.md).

## `access.py`

Stdlib only at top level (imported by `core/config.py`, so never import `core.config` here): `parse_public_urls()` validates/normalizes `PUBLIC_URLS`; `verify` checks a route against `/.well-known/fogar-gateway` `instance_id`; detects LAN, Tailscale and Docker (shells out to `tailscale` with timeouts, never raises); `collect`/`recommend` build the route list with one recommended; a `tailscale` route gets status `conflict` only for a real conflict on the gateway's own port (`serve_port_conflict`, #470; `serve` read in background or `Foreground.*` by `serve_https_port`/`serve_port_owner`): a foreign serve there, or ours when `listening` is not known (`collect`/`tailscale_routes` take `listening`: `/system/access` passes True, it is this process; the CLI passes `instance_id is not None`, the gateway answered). Our serve on the gateway port with the gateway listening is a normal `tailscale_https` route (5.2.1: tailscaled only holds the tailnet IP, the gateway on 0.0.0.0 starts fine)

## `paths.py`

Stdlib only, shared by gateway and CLI: `home()` (`FOGAR_GATEWAY_HOME`/`--home` or `~/.fogar-gateway`), `config_file()`, `openclaw_device_file()`, `absolute_database_url()`/`sqlite_file()` (a relative SQLite path hangs from the base, URL-encoded), `LOCK_FILENAME`

## `main.py`

App + lifespan: logs the resolved paths, lock and startup checks, migrations, builds OpenClaw and speech providers into `app.state` (after OpenClaw's first connect, the STT and TTS providers' `start()` run concurrently, `start_speech_providers`: with ElevenLabs each is a network probe and uvicorn only listens once the lifespan is done, so startup waits for the slower one, not both; one that raises is logged by type and only degrades, #110, and a cancellation is re-raised once both have finished), wires state-change broadcasts (after those starts, so a first success broadcasts no «restored»), ordered shutdown under `Teardown` (unhook broadcasts → close speech providers → conversation channels (`ChannelHub.aclose`) → OpenClaw → dispose DB engine; uvicorn has already closed every session with 1012). uvicorn waits for every open response before that shutdown, so the `server-exit-watch` task (`core/server_exit.py`: polls the serving `Server`'s `should_exit`, found through its signal handlers like `uvicorn_listen`; does nothing without one, e.g. uvicorn in a thread) ends the long-lived streams the moment it starts stopping, and every 0.2 s until the lifespan cancels it: `/system/state/stream` (`close_all_state_streams`), `/events` (`EventHub.end_streams`: like its own 25 s end, the device and its buffer stay) and `/home/ha/stream` (`cut_listeners`). Without it a panel open held SIGTERM ~25 s (D1)

## `api/home_routes.py`

The home (5.0, #411; was `/admin/home`, `/admin/users`, `/admin/clients`), one router: reads `home:read`, every write `require(<manage action>)` (`home:admin` on the device + admin/owner role) with its row in the transaction of the change (`add_audit`; owner rules by `check` with a `person`/`device` resource; a change of role or scopes also cuts `/system/state/stream`, `close_state_streams`); `GET /home/audit` (`audit.read`, `manage`); `GET /users` also needs `home.users.list` and `GET /devices[/{id}]` hides the personal devices from whoever cannot read them (`home.devices.personal.read`; a 404 as if missing; admin/owner with `home:admin` and the machine can), see `services/authz/`. `/home` (name, the common agent, the home's notify device: any active device of the home, else 422 `invalid_notify_device`, #407) and `/home/users` (M20; the list carries each `effective_agent` and `agent_shared`, the web's shared-memory warning): list, create (scrypt), patch (name, role, agent, active), `PUT …/password` (the CLI recovery), delete (cascades its private conversations and personal devices, reloads the push index). Always one active owner (409 `last_owner`); only an owner or the machine touches an owner or grants owner (403 `owner_only`); nor demotes, deactivates or deletes an admin; nobody touches a person or device that may use an agent they may not, including both devices of a family assignment and both people of a profile link, #612 (403 `beyond_you`, `Resource.beyond`, computed by `_beyond`), nor changes their own role (`own_role`), nor creates a device or code with more agents than theirs (`agents_not_yours`; unsaid, it gets theirs: `with_creator_agents`); deactivating or deleting cuts its devices' live sessions at once; deactivating also retires its personal devices in the same transaction (`retire_client` with `keep`, as a logout: their notify choice and tool settings stay and come back if the person logs in again from the same installation), so reactivating the person does not bring their old keys back. `db_client` refuses a personal device whose user is inactive. `/home/devices` (was `/admin/clients`): device CRUD with scopes, `create_client_record` (the single creation path), `retire_client`, `close_client_sessions` (bridges 4200, dictation 4200, `/events`; also on deactivate and rotate-key; any other PATCH only cuts `/events`, `close_client_events`, so it rebuilds with the new config), rotate-key

## `api/system_routes.py`

`/system/*` (5.0, #411; was `/admin/*`; `home:read` as the channel gate and an action per route: `system.state.read`, `system.services.read`, reconnect `system.orchestrator.reconnect` (`manage`, audited just before it runs); `state/stream` closes when the role or the device's scopes change (`close_state_streams`, from `close_client_events`); `sessions[/{id}]` and `access` also need a sensitive read (`system.sessions.read`, `system.access.read`: admin/owner with `home:admin`) and `state[/stream]` drop `sessions` for whoever lacks it, `totals.sessions_active` stays): `state` (+ SSE `state/stream`), `sessions`, `services/{orchestrator,transcriber,tts}` and `POST services/orchestrator/reconnect`, `speech`, `access` (routes to the gateway), and the Fogar plugin: `GET orchestrator/plugin` and `POST orchestrator/plugin/check` (`system.orchestrator.plugin.read`, `manage` read-only) and `POST orchestrator/plugin/install` (`system.orchestrator.plugin.install`, `manage`; strict body `{version, confirm}`: no `confirm: true` = 409 `confirmation_required`, then `PluginUpdates.install` = 503 `cannot_install`, 409 `install_in_progress`, 422 `unknown_version`, and `audit_required` just before it starts = 503 `audit_unavailable`; 202 `{job}`); `state`'s `tools` block adds `latest` and `job` (`PluginUpdates.summary()`, never GitHub). `/admin` no longer exists (still in the web's `API_PREFIXES`, so an old client gets a JSON 404)

`GET /system/orchestrator/agents`: where each agent runs its terminal and opens files (`services/openclaw/execution.py`, pure, over `config.get`; the configuration itself is never returned; in doubt, `server`). `GET`/`POST /system/orchestrator/isolation`: the three settings that keep all agents apart, now and proposed, and `home` (whether the household conversation is served: `closed_agents.home_isolation` on the saved configuration, weighed by `HomeIsolationGuard.set` while not applied); the `POST` needs `confirm: true` and an audit row first (`services/agent_setup.py`); both hand `home` to `HomeIsolationGuard` (`services/home_isolation.py`), so the next turn uses it. `/system/state` carries it as `services.orchestrator.home_isolation`.

## `api/health_routes.py`

`/healthz` (liveness), `/ready` (503 only if OpenClaw is down; an `off` speech provider reports `unavailable` but does not degrade `status`)

## `api/web_routes.py`

The web panel (`web/` build) at `/`, from `fogar_gateway/web/` inside the package (never the cwd): `assets/*` immutable, `index.html` no-cache, CSP and security headers only on web responses, any non-API GET falls back to `index.html`; API prefixes keep their JSON 404. Mounted last in `main.py`; without a build `/` is 404 and the lifespan warns once

## `core/config.py`

`Settings` (pydantic-settings, env → `<base>/config.env`); `DATABASE_URL` made absolute against the base, default included

## `core/network.py`

`resolve_client_ip()`/`client_ip_for_log()`: the real IP for logs; `X-Real-IP` trusted only from `TRUSTED_PROXIES` (no IP exempts from a credential since 5.0)

## `core/logging.py`

`fingerprint_key()`, text/JSON formatters, the uvicorn access-log filters: `HealthzAccessFilter` and `HaEntityAccessFilter` (#464: masks whatever follows `/home/ha/entities/` and `/home/ha/policies/`, query included, since the `entity_id` is HA content; never drops the record)

## `core/transport.py`

Captures the uvicorn transport so a slow client can be aborted (`drop_slow_client`)

## `core/startup_checks.py`

Single-process lock, token/speech settings checks

## `db/`

`HomeRecord`, `UserRecord`, `MembershipRecord`, `ClientRecord`, `ConversationRecord`, `HaEntityPolicyRecord`, `HomeActionRecord`, `AuditEventRecord` (`audit_events`, see `services/audit.py`), `PersonalAgentRecord` (`personal_agents`, migrations 50a0e1f00012 and 50a0e1f00013, see `services/personal_agents.py`), `DisabledToolRecord` (`device_disabled_tools`) and `ToolFamilyRecord` (`tool_families`, PK `home_id` + `family`, `assigned`; `client_id` NULL = vacant: it lost its owner and nobody claims it until an admin assigns it, no row = never owned, the first household device to declare it takes it), the first `ON DELETE CASCADE` on the device, the second `SET NULL` (migration 50a0e1f0000a, see `services/tools/store.py`), `GatewayIdentityRecord` (`models.py`, M20: one home, `DEFAULT_HOME_ID`; `gateway_identity` (#472): one row (`id` = 1, CHECK) with `gateway_id`, a UUID created by migration 50a0e1f00007 and read at startup by `services/gateway_identity.load_gateway_id` (creates the row if missing) into `app.state.gateway_id`; I3 (#464): `ha_entity_policies` (PK `home_id` + `entity_id`, `mode`, `updated_by_actor` `machine`/`device` never NULL, `updated_by_client_id` NULL for the machine or a deleted device) and `home_actions` (the control audit log: `actor` `machine`/`device` never NULL, device, user, `entity_id`, `action`, `outcome`, `reason`; no params; device and user are NULL for the machine and after their person is deleted, so only `actor` says «the machine»), both through `services/ha/store.py`; `homes.notify_client_id`/`memberships.notify_client_id`, the notify device, FK `ON DELETE SET NULL`, #407; conversations hold no text and always keep their home and device, composite FK `(client_id, home_id)`; a device is retired (`retired_at`), never deleted; `clients.installation_id`, unique per `user_id`, migration 50a0e1f0000d; deleting a user deletes its private conversations and personal devices; `database.py` sets `busy_timeout` (`BUSY_TIMEOUT_S`, 30 s), WAL, `synchronous=NORMAL` and `foreign_keys` on every SQLite connection (WAL: a read never waits for a write, so a reconnect burst waits instead of `database is locked`), `migrations/env.py` off for migrations), engine and `run_migrations()` (`database.py`, raises `DatabaseMissing` unless the DB exists or `CREATE_DB` is set by `init`/`serve --create-db`, `DatabaseFromOldVersion` for a 3.x DB: 4.0 started a new schema, no data migration); Alembic in `alembic.ini` + `migrations/` inside the package (`script_location = fogar_gateway:migrations`)

## `models/`

Handshake/`ClientConfig` (`schemas.py`), admin input validation (`admin_schemas.py`), `/ws/stream` close codes (`close_codes.py`: `Close`, the single table, `RETIRED_CODES` (4102, retired in 5.0, never reused), and `send_close`, the only way to close a client socket)

## `services/reconnection.py`

Shared `ConnectionState`, `ServiceHealth`, backoff loop, `describe_error()`

`reconnect_with_backoff` retries with capped exponential backoff; after a connection that died younger than `STABLE_CONNECTION_S` it first waits the flap backoff (E-r2-1, E-r3-1). Two events cut a wait short: `wake` (OpenClaw: the panel's manual reconnect and a direct `connect()`) ends the backoff wait and the flap wait and resets the backoff; `demand` ends only the backoff wait and neither doubles nor resets the backoff: after that extra attempt the same backoff wait starts over; a `demand` that arrives during an attempt is dropped when that attempt fails (it already answered it). There is never more than one attempt at once, but with attempts slower than `DEMAND_WAKE_S` (an OpenClaw that accepts TCP and does not answer) the next device's demand can start the next one as soon as the last fails, so they can follow each other. OpenClaw's `demand` (CI2) is set when a device needs it and it is down, at most once per `DEMAND_WAKE_S` (2 s, `openclaw/reconnecting.py`): a session's health check (`ping(wake=True)`, `FogarBridge.health_check`) and a `send()` with no connection. The attempt that wakes the loop still gets its 1011 / `orchestrator_unavailable`; the next one (or the `restored` already sent to open sessions) finds OpenClaw back, instead of waiting up to `max_backoff` (60 s) with OpenClaw already up. The public `/ready` calls plain `ping()` and never wakes it; devices that insist add at most one attempt per `DEMAND_WAKE_S` to the normal schedule and cannot turn a server that accepts and closes into a reconnect storm, since `demand` never cuts the flap wait.

## `services/pipeline_tracker.py`, `session_registry.py`, `stats.py`

Per-session events/latencies, `/system/sessions`, in-process counters
