# Fogar Gateway

La puerta de entrada de Fogar en casa. Un solo servicio que reconoce cada aparato del hogar, lo conecta con el asistente y con la voz, y se administra desde el navegador o la terminal.

- **Aparatos**: Fogar TV, el cliente de voz (Mac y Android), la app de iPhone y Home Assistant. Un aparato nuevo **descubre el gateway y se empareja con un código de 6 cifras**, sin copiar claves.
- **Asistente**: los turnos de voz y texto van a [OpenClaw](docs/openclaw-protocol.md), que elige el agente y sus herramientas. El gateway lleva el turno de principio a fin: streaming, cola de mensajes, «parar» y «enviar ahora», y avisos que llegan sin preguntar (push). Hablar encima no corta nada: pausar o callar la voz lo decide el cliente (5.0).
- **Home control by the agent**: the OpenClaw agent sees and acts on the Home Assistant house only through the gateway, with three tools it serves itself (`ha_overview`, `ha_search`, `ha_act`): it sees what the person speaking may see (people, trackers, cameras and the phone integration never), and a delicate act (unlocking, disarming, opening the garage) runs only after a person approves it. See [`docs/openclaw-protocol.md`](docs/openclaw-protocol.md) («The `ha` family»).
- **Voz**: transcripción (STT) y síntesis (TTS) con los servicios de Fogar (fogar-transcriber y fogar-speaker; otros no son compatibles), con ElevenLabs o desactivadas. Sin voz, el texto sigue funcionando.
- **Personas** (4.0): cada persona de casa entra con su cuenta. Lo que habla desde sus dispositivos es suyo; lo que se habla desde la tele o los altavoces es del hogar. Dueño, administradores y miembros, como en Home Assistant.
- **Administración**: un panel web en `/` (estado en vivo, conversaciones y chat con Fogar, sesiones, clientes y personas) y la CLI `fogar-gw` (diagnóstico, configuración, servicio, logs, emparejamiento y personas).
- **Instalación**: un comando instala, verifica OpenClaw y la voz contra los servicios reales, lo deja como servicio de usuario y te dice cómo llegar al panel: desde casa, por Tailscale o por tu propio dominio.

```
  Aparatos de casa                    Fogar Gateway  :8004                     Servicios
  ────────────────                    ────────────────────                     ─────────
  Fogar TV           ──┐          ┌── /ws/stream      voz y texto en vivo  ──┐
  Voz (Mac, Android) ──┤ descubren│   /.well-known    descubrimiento        │──► OpenClaw (agentes)
  App iPhone         ──┤ y se     │   /pair           emparejamiento        │──► STT: fogar-transcriber · ElevenLabs · off
  Home Assistant     ──┘ emparejan└── /v1/*           API compatible OpenAI ┘──► TTS: fogar-speaker · ElevenLabs · off

  Tú, desde casa, Tailscale o tu dominio:
    navegador ──► /           panel web, con tu cuenta (/auth): conversaciones y, si cuidas del hogar, el resto
    terminal  ──► fogar-gw    CLI sobre /home y /system con ADMIN_TOKEN (doctor, config, servicio, logs, pair, users)
```

La identidad y la configuración de cada aparato viven en una base de datos SQLite local (`<base>/data/gateway.db`, con `<base>` = `~/.fogar-gateway` por defecto). Requiere OpenClaw **2026.6.11 o posterior**.

```bash
curl -fsSL https://github.com/fogarhome/fogar-gateway/releases/latest/download/install.sh | sh
```

Detalles en [Instalación](#instalación). Si integras un aparato nuevo, el protocolo está en [`docs/client-protocol.md`](docs/client-protocol.md).

---

## Endpoints

### Web

`http://<host>:8004/` es el panel de Fogar: cada persona entra con su usuario y contraseña, y desde ahí se ve el estado en vivo (también con qué acceso está el gateway en OpenClaw), las conversaciones que puede ver y las sesiones, se habla con Fogar por texto en cualquiera de ellas (5.0: la misma conversación puede estar abierta en varios aparatos a la vez), con fotos y archivos, se archivan o se eliminan, y se emparejan, crean, editan, rotan y retiran aparatos. Lo sirve el propio gateway desde su paquete, sin Node en la máquina; las rutas de la API de abajo tienen siempre prioridad. Si el paquete no lleva la web compilada (un clon sin build), `/` da 404, el gateway funciona igual y lo avisa una vez en el log. **Desde un clon**, `sh scripts/build-web.sh` (en la raíz; necesita Node y pnpm) la compila y la copia a `src/fogar_gateway/web/`, que es lo que sirve el gateway (con `uv sync` el paquete es editable: basta con reiniciarlo). `pnpm build` solo la deja en `web/dist`, que el gateway no mira. Es el mismo script que usan la release, la CI y el Dockerfile. Para desarrollarla, [`web/README.md`](web/README.md).

### WebSocket

| Endpoint | Auth | Descripción |
|----------|------|-------------|
| `ws://<host>:8004/ws/stream` | `token` en handshake JSON (permiso `conversations:write`) | Sesión interactiva de voz/texto |
| `ws://<host>:8004/speech/dictation` | `token` en handshake JSON (permiso `conversations:write`) | Solo dictado (5.0): audio → transcripciones; no inicia turnos |
| `ws://<host>:8004/ws/ha` | `token` en handshake JSON (permiso `homeassistant:bridge`, solo aparatos del hogar de tipo `ha`) | Puente de Home Assistant: una conexión por gateway: la nueva del mismo aparato sustituye a la vieja y la de otro aparato se rechaza (cierre 4201). Ver [`docs/client-protocol.md` §17](docs/client-protocol.md#17-puente-de-home-assistant-wsha) |

Ver [`docs/client-protocol.md`](docs/client-protocol.md) para la guía completa de integración. Para chatear sin WebSocket (`/events` y `POST`), su §16.

### Health

| Endpoint | Método | Auth | Descripción |
|----------|--------|------|-------------|
| `/healthz` | GET | ninguna | Liveness — siempre 200 si el proceso vive |
| `/ready` | GET | ninguna | Readiness — 200 ok/degraded, 503 si OpenClaw no responde. El resultado se cachea 3 s. Un proveedor de voz en `off` sale `unavailable` en `services` pero no degrada `status` |

```json
// GET /ready — ejemplo degradado
{
  "status": "degraded",
  "services": {
    "orchestrator": "ok",
    "transcriber": "unavailable",
    "tts": "ok"
  }
}
```

### Descubrimiento y emparejamiento (públicos)

| Endpoint | Método | Auth | Descripción |
|----------|--------|------|-------------|
| `/.well-known/fogar-gateway` | GET | ninguna | Identifica al gateway: `{"service": "fogar-gateway", "version", "gateway_id", "instance_id"}` (sin nombre: privacidad; `gateway_id` = identificador fijo del gateway, guardado en su BD, desde la 5.2; `instance_id` = identificador aleatorio por arranque del proceso). El nombre (`GATEWAY_NAME`) llega al canjear un código en `POST /pair`, en `gateway.name` |
| `/pair` | POST | un código de `fogar-gw pair` | El cliente canjea el código (y pide sus `scopes`) y recibe su `token`, la única vez que se ve, y los `scopes` concedidos. Ver [Emparejar un cliente](#emparejar-un-cliente) |

Los dos son públicos: detrás de un proxy o un túnel también llegan desde internet. `/pair` solo acepta un código abierto por el administrador, y 5 códigos erróneos seguidos anulan todos los abiertos. El protocolo para clientes está en [`docs/client-protocol.md` §0](docs/client-protocol.md#0-descubrir-el-gateway-y-emparejarse).

### Personas y sesiones (`/auth`)

**El hogar y sus personas.** Una instalación es un hogar. Cada persona tiene una cuenta con un rol: **dueño** (siempre hay al menos uno activo), **administrador** (el hogar entero, salvo tocar a un dueño o dar ese rol) o **miembro** (lo suyo y lo común). Hay dos clases de dispositivo:

- **Del hogar**: los que se emparejan con un código (la tele, los altavoces, Home Assistant). No se sabe quién habla: lo que se dice desde ellos es **del hogar**, y desde ellos solo se ven las conversaciones del hogar.
- **Personales**: cada inicio de sesión (la web, una app). Lo que se dice desde ellos es **privado** de su persona, y desde ellos se ven las suyas y las del hogar. Nadie lee las privadas de otro, tampoco un dueño; solo la CLI con `ADMIN_TOKEN`, que es la máquina.

La privacidad es **dentro de Fogar**: OpenClaw, su panel y sus otros canales (Telegram…) ven todas las sesiones. Cada persona habla con su agente o, si no tiene, con el de lo común (`/home`); si varias comparten agente, comparten su memoria aunque las conversaciones sean privadas, y la web lo avisa.

| Endpoint | Método | Auth | Descripción |
|----------|--------|------|-------------|
| `/auth/login` | POST | usuario y contraseña | `{"username", "password", "device_name", "client_type"?, "capabilities"?, "scopes"?, "installation_id"?}` → `201 {"client_id", "token", "scopes", "levels", "permissions", "user", "home"}`: este aparato pasa a ser un dispositivo personal y `token` es su credencial, la única vez que se ve; con `installation_id` (aleatorio, 32-128 caracteres `A-Za-z0-9_-`), volver a entrar reutiliza su aparato en vez de crear otro ([detalles](docs/client-protocol.md#iniciar-sesión-cliente-personal-40)); `scopes`, lo pedido ∩ el tope del rol de hoy (sin pedir, `conversations:write`; se guarda lo pedido, así que un ascenso lo activa sin volver a entrar); `levels`, los niveles (`read`, `operate`, `sensitive`, `manage`) que esta persona puede usar. Con `"new_password"`, la que elige si la contraseña la puso otra persona. Errores: `401 invalid_credentials` (siempre el mismo), `403 insecure_transport`, `403 password_change_required` (la puso otra persona: vuelve a mandarla con `new_password`), `403 password_change_on_device` (de antes de 5.40 en una cuenta ya usada: se cambia con `PUT /auth/me/password` desde un aparato suyo, o la máquina pone una provisional), `422 password_unchanged`, `429 too_many_attempts` con `Retry-After` |
| `/auth/me` | GET | Bearer | `{"user": {id, username, display_name, role, role_id}, "home", "device", "scopes", "levels", "permissions", "notify_client_id", "features", "attachment_limits"}`; `scopes`, los efectivos de este aparato; `levels`, los niveles que puede usar (para los roles de serie; un rol propio se mira en `permissions`, los permisos que tiene de verdad en este aparato, que es lo que obedece el panel); `notify_client_id` es su dispositivo de avisos (`null` = ninguno); `features`, lo que admite este gateway ([lista](docs/client-protocol.md#qué-admite-este-gateway-features)) |
| `/auth/me` | PATCH | Bearer | `{"notify_client_id": id \| null}`: elige su dispositivo de avisos, solo uno de sus aparatos personales activos (un aviso privado nunca suena en un aparato del hogar ni de otra persona); `null` lo quita. Responde como `GET`. `422 invalid_notify_device` si no vale |
| `/auth/me/password` | PUT | Bearer | `{"current_password", "new_password"}` (la nueva, de 8 a 1024 caracteres) → `204`: cambia mi contraseña (también la provisional o una de antes de 5.40). Ningún aparato pierde la sesión, ni este ni los demás, **salvo si era provisional**: entonces solo sigue este. Para echar a uno, `DELETE /auth/devices/{id}`. Errores: los de `current_password` de `DELETE /auth/devices/{id}` (con el mismo freno que el login, también el guardado en la cuenta), `422 password_unchanged` si es la misma y `422` si la nueva no vale |
| `/auth/devices` | GET | Bearer | Mis dispositivos con sesión (`current` marca este; `is_active` falso si un administrador lo desactivó; `push_enabled` y `output_mode`, lo que necesita para sonar un aviso) |
| `/auth/devices/{id}` | DELETE | Bearer | Retira uno de los míos: su token deja de valer y sus sesiones se cierran ya (4200). Retirar **otro** aparato (no el de esta petición) exige `{"current_password"}` en el cuerpo: `422 current_password_required`, `403 invalid_current_password`, `403 insecure_transport` (solo por HTTPS o desde la propia máquina/tailnet, como el login) y `429 too_many_attempts` (el mismo limitador que el login) |
| `/auth/logout` | POST | Bearer | Retira el dispositivo de esta petición; si entró con `installation_id`, vuelve a ser el mismo (y su elección para los avisos) al iniciar sesión otra vez |

El token va como `Authorization: Bearer <token>` por HTTP y como `token` en el WebSocket: una sola credencial por aparato, personal o del hogar (la clave de un emparejado también vale como Bearer). **Permisos (5.0):** cada aparato tiene `scopes` (`conversations:read`, `conversations:write`, `home:read`, `home:control`, `home:admin`, `tools:provide` (ofrecer herramientas al agente), `home:announce` (hablar por un aparato de la casa: un aparato `ha` o el de una persona cuyo rol lo permita) y, solo para un aparato del hogar de tipo `ha`, `homeassistant:bridge` para el puente de Home Assistant; `write` y `admin` incluyen su `read`, y `home:admin` también `home:control`, que permite actuar sobre la casa de Home Assistant); vale lo concedido ∩ su tope, que es el rol de su persona (miembro: `conversations:*` y `home:control`) o, en uno del hogar, como mucho `home:read`, `home:control` y `tools:provide` (más `homeassistant:bridge` y `home:announce` si es de tipo `ha`). Falta uno → `403 missing_scope` con `WWW-Authenticate: Bearer error="insufficient_scope", scope="…"`; en `/ws/stream`, cierre 4011. Detalle: [`docs/client-protocol.md` §0](docs/client-protocol.md#permisos-scopes-50). Es opaco, se guarda solo su SHA-256 y se busca en la base de datos en cada petición: no caduca ni se refresca, y retirar el dispositivo o desactivar a la persona lo corta al momento. **La contraseña solo viaja cifrada**: el login se acepta por HTTPS (también detrás de `tailscale serve` o `cloudflared` en esta máquina), y por HTTP solo desde esta misma máquina o la tailnet; desde la LAN por HTTP responde `403 insecure_transport` (pon HTTPS con `fogar-gw access setup`). Tras 5 fallos seguidos, por IP o por cuenta, la espera se dobla con cada uno (hasta 5 min). Quitar un dispositivo o cerrar sesión lo **retira**, no lo borra: sus conversaciones conservan su hogar y su dispositivo.

Las personas se gestionan desde la web (Personas) o con `fogar-gw users`. **Cada persona elige su contraseña**: la que pone otra (al darla de alta, o la máquina) solo sirve para entrar la primera vez, y ahí elige la suya; después la cambia en «Mis dispositivos». Nadie, tampoco el dueño, pone la de otra persona ni recibe la llave de un aparato suyo desde la web o la API. Quien conoce la provisional (quien dio de alta a la persona) podría usarla antes que ella: entonces a ella no le sirve; la solución es `reset-password` en la máquina y que la elija, lo que retira los demás aparatos de su cuenta. **Si alguien pierde la contraseña**, la recuperación es en la máquina del gateway: `fogar-gw users reset-password USUARIO` (provisional). **Al actualizar a 5.40**, quien ya usaba su cuenta cambia su contraseña desde un aparato donde ya entró (o la máquina le pone una provisional): la de antes la puso otra persona.

### Speech vocabulary (`/me/vocabulary`, `/homes/{id}/vocabulary`)

The words the transcriber should expect (names, technical terms) and the replacement rules it applies to its text (`from` → `to`, whole words, case-insensitive), of one person or of the household. **Only with the `fogar` STT provider**: the gateway sends them in the transcriber's `start` (`vocabulary`, at most 100: manual first, then the most used, the person's before the household's on a tie; `replacements`, at most 200, ids `r<id>`, the person's first); ElevenLabs and `off` ignore them. A personal device sends its person's plus the household's; a household device, only the household's. They are personal data: never in logs or `audit_events` (a write leaves only its kind, row id and outcome), and no error echoes what was submitted.

Limits (the transcriber's own): a term 1–40 bytes, a rule's `from`/`to` 1–60 bytes, trimmed, no control, invisible or bidi characters (`422`, never echoing the text; text is NFC-normalized, so a decomposed `e` + accent is the same word as `é`); a duplicate (case-insensitive term, same `from`) is not added twice (`200` with the existing one); at most 200 terms and 200 rules per person (and per household, softly under concurrent adds): an add at the cap forgets the least used *learned* row, and is `409 vocabulary_full` only when every row is manual. A person's writes are limited to 30 a minute (`429 too_many_writes` with `Retry-After`). If the transcriber rejects a `start` that carries the lists (`INVALID_CONFIG`), the gateway retries once without them: voice works, unpersonalised.

| Endpoint | Method | Auth | Description |
|----------|--------|------|-------------|
| `/me/vocabulary` | GET | personal device, `conversations:read` | The person's own terms: `[{id, term, source, hits, created_at, last_used_at}]` (`source`: `manual` or `learned`) |
| `/me/vocabulary` | POST | personal device, `conversations:write` | `{"term"}` → `201` with the entry (`200` if it already existed); `409 vocabulary_full`, `422`, `429 too_many_writes` |
| `/me/vocabulary/{id}` | DELETE | personal device, `conversations:write` | `204`; another person's id (or the household's) is `404` |
| `/me/vocabulary/replacements` | GET | personal device, `conversations:read` | The person's rules: `[{id, from, to, source, created_at, last_used_at}]` |
| `/me/vocabulary/replacements` | POST | personal device, `conversations:write` | `{"from", "to"}` → `201` (`200` if the same rule exists); `409 rule_exists` (same `from`, another `to`: delete it first), `409 vocabulary_full`, `422` |
| `/me/vocabulary/replacements/{id}` | DELETE | personal device, `conversations:write` | `204`; not yours is `404` |
| `/homes/{home_id}/vocabulary[/replacements[/{id}]]` | GET, POST, DELETE | admin/owner (`home:read` + `home:admin`) or the machine | The household's own terms and rules, same bodies as above; a home that is not yours is `404`; the audit row of a write is in the transaction of the change |

**Learning (no endpoint: the gateway pairs a dictation with its message).** Each final of a fogar session that took the vocabulary waits **in memory** (at most 10 minutes, once, per device; a restart forgets it) for the message that person sends (`POST /conversations/{id}/messages`, `send` on `/ws/stream`, `/v1/chat/completions`; a client may send back the final's optional `dictation_id`); then, in the background, the gateway resolves the applied rule ids to the person's own and the household's rules and asks the transcriber's `POST /v1/vocabulary/candidates` (bearer `TRANSCRIBER_TOKEN`, 3 s, off by default on the transcriber: a `404` is remembered for 10 minutes; the call is plain `http://`, like the WebSocket to the same host, so the transcriber belongs on the loopback or the LAN; it ignores the environment's proxy settings and a person has one call at a time), then counts in `vocabulary_candidates`: a term is learned the 2nd time the same `heard` → `term` is proposed, a replacement rule the 3rd (`source: learned`, same validation and caps). A learned rule the person undoes twice in a row is deleted (`retired`) and its pair is not counted for 60 days, and so is a learned term or rule the person deletes (a manual rule is never deleted by undoing it, and deleting a manual row blocks nothing); a candidate only counts when its words are in the two texts; a person keeps at most 500 candidates; a learned term does not expire while it keeps showing up in what the person dictates (being merely sent to the transcriber does not count); learned rows and candidates unused for 60 days are pruned daily (manual rows never). **Only a final that came from the fogar provider with vocabulary support is kept** (ElevenLabs, a fallback to it, an older transcriber and a household device with no person teach nothing and are not even asked), and nothing is learned from a text over 2048 bytes; a transcriber failure, a `404` or an answer that does not fit the contract learns nothing. What is learned reaches the person as a `vocabulary_learned` event on their `/events`. **The dictation and the message are never written to disk, a log or `audit_events`**: only the changed words (the candidates' counters) and what is learned are stored.

A household device or the machine has no person: every `/me/vocabulary` route answers `403 {"code": "person_required"}`. A database that cannot take a write is `503 database_busy`, and a write that keeps failing a constraint `409 vocabulary_conflict`. The rules the transcriber applied to a dictated final come back to the client as `applied_replacements` in `transcription` ([`docs/client-protocol.md` §12](docs/client-protocol.md)).

### Hogar, sistema y conversaciones (5.0)

`/admin` ya no existe: cada cosa va bajo su competencia (`/home`, `/system`, `/conversations`). Quien llama: la máquina (`X-Admin-Token`, puede todo) o un aparato con su Bearer y el scope de la columna. En `/home` y `/system` leer es `home:read` y escribir, `home:admin`; `/home/pairing` es todo `home:admin`. Toda escritura `manage` deja su fila de auditoría en la misma transacción: si no se puede auditar, `503 audit_unavailable` y no hay cambio. La casa de Home Assistant (`/home/ha*`) se ve con `home:read` o `home:control` y se maneja con `home:control`. Las conversaciones piden `conversations:read` (leer) o `conversations:write` (crear), y además cada aparato solo ve las que le tocan (las del hogar y, si es personal, las de su persona).

| Antes (4.x) | Ahora |
|---|---|
| `/admin/clients…` | `/home/devices…` |
| `/admin/users…`, `/admin/home` | `/home/users…`, `/home` |
| `/admin/pairing…` | `/home/pairing…` |
| `/admin/state…`, `/admin/sessions…`, `/admin/access`, `/admin/speech` | `/system/state…`, `/system/sessions…`, `/system/access`, `/system/speech` |
| `/admin/orchestrator/status`, `/admin/transcriber/status`, `/admin/tts/status`, `/admin/orchestrator/reconnect` | `/system/services/orchestrator`, `…/transcriber`, `…/tts`, `POST /system/services/orchestrator/reconnect` |
| `/admin/conversations…` | `/conversations…` |


| Endpoint | Método | Descripción |
|----------|--------|-------------|
| `/system/sessions` | GET | Sesiones activas y recientes en memoria. Exige rol admin/owner con `home:admin` (si no, `403 missing_scope`) |
| `/system/sessions/{id}` | GET | Detalle con eventos y latencias por turno. Mismo requisito que el listado |
| `/system/services/orchestrator` | GET | Estado del orquestador (CONNECTED / RECONNECTING) |
| `/system/services/orchestrator/reconnect` | POST | Reintenta ya (corta la espera del backoff) — responde 202 con `{"accepted": true}`; `{"accepted": false}` si ya está CONNECTED |
| `/system/orchestrator/agents` | GET | Con `home:read` y ver el estado: dónde ejecuta comandos (`terminal`: `none`, `sandbox`, `server` o `node`) y abre archivos (`files`: `none`, `sandbox` o `server`) cada agente de OpenClaw. Sale de su configuración, que no se devuelve; ante la duda dice `server`. `503`/`502` con el código `orchestrator_*` si OpenClaw no responde |
| `/system/orchestrator/isolation` | GET, POST | Con `home:admin` y cambiar ajustes: los tres ajustes de todo OpenClaw que separan a los agentes entre sí (`tools.sessions.visibility`, `tools.agentToAgent.enabled`, `tools.elevated.enabled`), `current` y `proposed`, y si lo guardado ya está aplicado (`applied`). `POST {"confirm": true}` los pone (`409 confirmation_required` sin él, `503 audit_unavailable`) |
| `/system/orchestrator/plugin` | GET | Con `home:admin` y rol admin/owner (`manage`): el plugin Fogar de OpenClaw, versión instalada y publicadas (GitHub Releases de `fogarhome/fogar-openclaw`, caché 6 h) con sus notas, `can_install` (+ `reason`), el trabajo de instalación y `checked_at`/`warning` |
| `/system/orchestrator/plugin/check` | POST | Lo mismo preguntando ya a GitHub (como mucho 1 vez por minuto) |
| `/system/orchestrator/plugin/install` | POST | `{"version", "confirm": true, "accept_capabilities"?}` (acepta los permisos nuevos que enseñó un `consent_required`) → `202 {"job"}`: instala en segundo plano una versión de la lista oficial (comprueba su sha256; solo con OpenClaw en esta máquina). `409 confirmation_required`/`install_in_progress`, `422 unknown_version`, `503 cannot_install`/`audit_unavailable`. Ver [`docs/client-protocol.md` §19](docs/client-protocol.md#actualizar-el-plugin-fogar) |
| `/system/config/voice` | GET | With `home:admin` and the admin/owner role (`manage`, `system.config.read`): the saved voice settings from `config.env`, never a secret: `{"stt": {"provider", "url", "token_set", "partials"}, "tts": {"provider", "url", "token_set"}, "stt_fallback", "stt_endpointing_ms", "elevenlabs": {"api_key_set", "tts_voice"}, "pending_restart", "etag"}`. `etag` = sha256 of `config.env` (also the `ETag` header); `pending_restart` = `config.env` is not the file this process started with. `409 config_invalid` if `config.env` does not validate |
| `/system/config/voice/verify` | POST | Checks a proposed change against the real services (the wizard's verifiers) and writes nothing: `{"stt"?: {"provider": "fogar", "url"?, "token"?} \| {"provider": "elevenlabs"} \| {"provider": "off"}, "tts"?, "stt_fallback"?, "stt_endpointing_ms"?, "transcriber_partials"?, "elevenlabs"?: {"api_key"?, "tts_voice"?}}` (what is omitted, a secret included, stays as saved) → `{"ok", "results": [{"part", "ok", "reason", "detail"}]}`. One per 5 s per actor (`429 rate_limited`, `Retry-After`). Changing a provider (`stt`/`tts`/`stt_fallback`) or an address (`url`) needs the owner (or the machine token): an admin gets `403 owner_required`, an admin may change secrets, `elevenlabs.tts_voice`, `stt_endpointing_ms` and `transcriber_partials` (`TRANSCRIBER_PARTIALS`, a strict boolean shown by `GET` as `stt.partials`; it needs no probe and only means something with the `fogar` STT: set while the proposed STT is not `fogar`, it is `invalid` for the part `transcriber_partials`). A body with a secret needs a secure transport (`403 insecure_transport`, the `/auth/login` rule). A new `url` needs its own `token` (`reason: token_required_for_new_url`: a saved secret only goes to the address it was saved for); link-local and metadata addresses are `invalid`. Every probe leaves an audit row with `part:host:port` |
| `/system/config/voice` | PUT | Same body, with `If-Match: <etag>` (`428 precondition_required` without it, `409 config_changed` if `config.env` changed since the `GET`, `409 config_file_missing` in Docker): verifies, and only if every part passes writes `config.env` (the validation and the atomic write of `fogar-gw config set`) → `200` with the `GET` body plus `changed` (the keys) and `pending_restart: true`; otherwise `422 {"ok": false, "results"}` and nothing is written. Audited (`system.config.write`) with the keys that changed, never a value. `STT_FALLBACK` goes `off` when the STT stops being `fogar`. Same owner and transport rules as verify. **`422` has two shapes**: FastAPI's validation error `{"detail": [...]}` for a malformed body (no value echoed), and `{"ok": false, "results": [...]}` for a rule or a verification that failed. `500 write_failed` (no text) if the file cannot be written. **In Docker the API cannot save** (there is no `config.env`: the config lives in compose's `.env`), and restarting the container does not re-read compose's `.env` either |
| `/system/restart` | POST | `system.restart` (`manage`): `202 {"restarting", "supervisor"}` and, after the answer, asks the supervisor (systemd user unit `fogar-gateway.service`: `systemctl --user --no-block restart`; Docker: SIGTERM to itself, compose restarts it). `409 restart_unsupported` for a hand-started `serve`, `409 config_invalid` if the gateway would not start with the saved config, `409 restart_in_progress` for a second call while one is accepted, `429` (`Retry-After`) for a restart less than 15 s after the previous accepted one (global, not per actor). Cuts every open session for a few seconds |
| `/system/services/transcriber` | GET | Estado del proveedor STT activo (`provider`; con fogar, reachability en vivo; con ElevenLabs, salud cacheada + `counters`) |
| `/system/services/tts` | GET | Estado del proveedor TTS activo (`provider`, breaker, último error; con ElevenLabs, `counters`) |
| `/system/speech` | GET | Proveedores de voz activos (`stt`, `tts`) y puerta de audio efectiva |
| `/home/devices` | GET | Lista clientes (sin `client_key`; la huella `key_fp`), con `user_id` (`null` = del hogar), `capabilities`, `last_seen_at`, los permisos guardados (`scopes`) y los que valen hoy (`effective_scopes`). Un inicio de sesión también es un cliente |
| `/home/devices` | POST | Crear cliente; la respuesta trae su `client_key`, la única vez que se ve (se genera, o se importa una existente de ≥ 32 caracteres). `scopes` (por defecto `conversations:write`; un aparato del hogar como mucho `home:read` y `home:control`, si no `422 scope_not_allowed`); `PATCH` los cambia (a uno personal solo se le pueden quitar) |
| `/home/devices/{id}` | GET | Detalle de un cliente |
| `/home/devices/{id}` | PATCH | Actualizar cliente (campos parciales) |
| `/home/devices/{id}` | DELETE | Retirar cliente: su clave deja de valer y sus sesiones se cierran ya (4200); sigue en la BD con sus conversaciones y no sale en la lista |
| `/home/devices/{id}/rotate-key` | POST | Rotar `client_key` (la respuesta trae la nueva). La de un aparato personal de otra persona, solo la `X-Admin-Token` (`403 others_credential`); la de un aparato del hogar con el perfil enlazado de otra persona, solo un dueño o la máquina (`403 owner_only`) |
| `/home/devices/{id}/say` | POST | Con `home:announce` (un aparato `ha`, #471, o el de una persona con el permiso «Hablar por los altavoces», #617): `{"text"}` → el aparato del hogar lo dice (por su `/events?audio=1` o su sesión de voz), sin pasar por el agente ni quedar en una conversación; `202 {"ok": true}`, o `404 device_not_found`, `403 device_not_allowed` (el de una persona), `409 push_disabled`/`device_offline`/`device_no_audio`, `503 tts_unavailable`, `422 invalid_params`. Ver [`docs/client-protocol.md` §18](docs/client-protocol.md#18-aparatos-quién-está-conectado-y-hablar-por-ellos-471-473) |
| `/tools/catalog` | PUT | Con `tools:provide` (solo un aparato, #480): el catálogo de herramientas que ofrece al agente y sus perfiles personales; `200 {"warnings"}`, `422 invalid_catalog`, `409 events_not_open`. Ver [`docs/client-protocol.md` §19](docs/client-protocol.md#19-herramientas-para-el-agente-480) |
| `/tools/calls/{call_id}` | POST | Con `tools:provide` (solo el aparato al que se mandó la llamada): su resultado, `{"ok": true, "result"}` o `{"ok": false, "error"}`; `204`, o `404 call_not_found`. La llamada le llega por `/events` como `tool_call` |
| `/home/devices/{id}/profiles` | GET | Con `home:admin`: los perfiles personales que declaró el aparato y a qué persona enlaza cada uno |
| `/home/devices/{id}/profiles/{profile_id}` | PUT, DELETE | Con `home:admin`: enlaza el perfil a una persona (`PUT {"user_id"}`; `404 profile_not_found`, `409 profile_conflict`, `422 invalid_user`) o lo borra (`DELETE`). `403 beyond_you`, `409 user_changed` |
| `/home/devices/{id}/tools/{tool}` | PUT | Con `home:admin`: activa o desactiva una herramienta del aparato (`{"enabled": bool}` → `204`); desactivada, el agente no la ve ni la puede usar. `422 invalid_tool`; `404`/`403 owner_only` como los perfiles |
| `/home/tools/families[/{family}]` | GET, PUT | Con `home:admin`: qué aparato del hogar tiene cada familia del hogar (`tv`) y, con `PUT {"device_id"}`, dársela a otro (`null` = libre). `404 family_not_found`, `422 family_not_allowed` (aparato personal), `422 device_cannot_provide` (inactivo o sin `tools:provide`), `403 beyond_you`, `409 device_changed` |
| `/home/audit` | GET | Con `home:admin` y rol admin/owner (`manage`): la auditoría, lo más nuevo primero, `?limit=` (1–200, 50 por defecto) y `?before=<id>`; el id de una conversación privada de otra persona, o de una común con un agente que quien mira no puede usar, sale `null` con `masked: true` |
| `/home/tools/calls` | GET | Con `home:admin`: el registro de llamadas a herramientas (herramienta, aparato, persona, resultado y `ms`; sin argumentos ni resultados), lo más reciente primero, `?limit=` (1–200, 50 por defecto) y `?before=<id>`. Se guarda 90 días o 10 000 filas |
| `/home/pairing` | POST | Abrir un código de emparejamiento con la plantilla del cliente (los campos de `POST /home/devices`, nombre opcional y sin clave). La respuesta trae el código, la única vez que se ve. Como mucho 5 abiertos (409) |
| `/home/pairing` | GET | Códigos abiertos (sin el código) |
| `/home/pairing/{id}` | GET | State of a code: `open`, `used` (with `client_id` and `client_name`), `expired` or `cancelled`; `burned` is `true` when failed attempts at `/pair` cancelled it, not an admin (#340) |
| `/home/pairing/{id}` | DELETE | Anular un código abierto |
| `/system/state` | GET | Instantánea viva: versión, uptime, flujos `/system/state/stream` abiertos (`gateway.dashboards`), estado de servicios (el de OpenClaw, con su acceso: `scopes`, `admin`, `auth_method`, `pairing`, `pairing_request_id`, `identity_error`, `device_id` y, para el panel, `approve_command` con el emparejamiento pendiente e `identity_error_text` con `identity_required`; nunca secretos), contadores, una fila por sesión y el anuncio mDNS (`mdns`: `state`, `name`, `addresses`, `port`, `https`, `error`; #472) |
| `/system/state/stream` | GET | La misma instantánea por SSE cada segundo; cada stream termina solo a los 25 s, el cliente debe reconectar (`EventSource` lo hace solo) |
| `/conversations` | GET | Cualquier aparato con `conversations:read`: las que puede ver, las del hogar y las suyas; la máquina, todas (filtro `?client_id=`), la última en hablarse primero: `id`, `client_id`, `client_name`, `agent`, `kind` (`default`, `created`), `day`, `created_at`, `last_turn_at`, `turn_count`, `owner_user_id` (`null` = del hogar) y `title`, que se lee de OpenClaw (`sessions.list`, en caché 20 s, y un fallo, 5 s; `null` si no lo tiene o no responde; la lista nunca falla por eso). No salen las del día en las que nunca se habló (un cliente que conectó y calló) ni las archivadas (`?archived=true` trae solo esas) |
| `/conversations/{id}/archive` | PUT, DELETE | Con `conversations:write`, de una en la que pueda escribir: la saca de la lista o la devuelve (`204`). Solo en Fogar; vuelve sola cuando una persona escribe en ella (protocolo de cliente, §14) |
| `/conversations/{id}` | DELETE | Con `conversations:write`: la elimina del todo, en OpenClaw y aquí (`204`). Una privada, solo su persona; una de la casa, quien tenga «Eliminar conversaciones de la casa». Necesita `operator.admin` en OpenClaw; si no se confirma, `503` y repetir. No borra la memoria del agente, los adjuntos, la copia de Claude Code ni las copias de seguridad (protocolo de cliente, §14) |
| `/conversations/{id}/messages` | GET | Con `conversations:read`, de una que pueda ver (si no, 404). Lo dicho, de OpenClaw (`chat.history`), normalizado a `{id, role, text, timestamp}` (solo `user` y `assistant`; cada respuesta, con sus pasos `steps: [{name, state}]`, sin duraciones; un mensaje con archivos, con `attachments: [{index, name, mime, size}]`); `?limit=` 1–1000 (200). `503 orchestrator_unavailable` con OpenClaw caído, `502 orchestrator_error` si lo rechaza |
| `/conversations` | POST | Con `conversations:write`: conversación nueva de su dispositivo (privada si es personal; `{"agent"?}`; sin agente, el de la cascada). El agente se valida como en el handshake (`422 agent_not_permitted`/`agent_not_available`). La máquina no tiene dispositivo: `403 user_required` |
| `/conversations/agents` | GET | Con `conversations:read`, para el selector de la web: `{"agents", "default"}`, los agentes del roster de OpenClaw que su dispositivo puede usar (su `allowed_agents`; sin roster, esa lista o `[]`) y el que le tocaría sin elegir (`null` si ese no le está permitido). La máquina, sin política de ningún dispositivo |
| `/conversations/groups` | GET | Con `conversations:read`: `{"groups"}`, el catálogo de grupos de OpenClaw (de todo OpenClaw, no de cada persona), en su orden. Cada conversación de la lista trae su `group` (su `category` en OpenClaw, o `null`) |
| `/conversations/groups` | POST | Con `conversations:write`: `{"name"}` añade un grupo vacío → `201 {"groups"}` |
| `/conversations/groups/{name}` | PATCH, DELETE | `manage` (owner/admin con `home:admin`): renombrar (`{"name"}`) o borrar; OpenClaw actualiza todas sus sesiones (`404 group_not_found`, `409 group_exists`) |
| `/conversations/{id}/group` | PUT | Con `conversations:write`, de una que pueda ver: `{"group": "x" \| null}` (protocolo de cliente, §14) |
| `/conversations/{id}` | GET | Con `conversations:read`: la conversación, su turno en curso (con el texto que lleva), sus mensajes pendientes y `as_of`, el último id de `/events` que incluye (5.0); `?messages=` 1–1000 añade sus últimos mensajes (`messages`, `has_more`), leídos después de `as_of` |
| `/conversations/{id}/messages` | POST | Con `conversations:write`: `{"text"?, "attachments"?, "interrupt"?}` → `202 {"message_id"}`; lo demás llega por `/events`. Archivos: imágenes, PDF y texto, con [topes](docs/client-protocol.md#archivos-en-un-mensaje). **Para que el agente lea los PDF**, si tu OpenClaw tiene `plugins.allow`, incluye en ella `document-extract`: sin él se pierden sin aviso |
| `/conversations/{id}/messages/{mid}/attachments/{n}` | GET | Con `conversations:read`, de una que pueda ver: un archivo de un mensaje. `404 attachment_not_found` si OpenClaw ya no lo tiene |
| `/conversations/{id}/messages/{message_id}` | DELETE | Quita un mensaje pendiente (`204`; `404 not_pending`) |
| `/conversations/{id}/cancel` | POST | Para el turno en curso para todos (`{"cancelled": bool}`) |
| `/events` | GET | SSE del aparato (`conversations:read`): `ready`, luego todo lo de sus conversaciones visibles y sus avisos, con `id` y reanudación por `Last-Event-ID` (o `resync`). Ver [`docs/client-protocol.md` §16](docs/client-protocol.md#16-chat-por-http-events-y-mensajes-50) |
| `/links/preview?url=` | GET | Con `conversations:read`: la tarjeta de un enlace del chat. Hoy solo PR e issues de repos **públicos** de GitHub (`https://github.com/<owner>/<repo>/(pull\|issues)/<n>`), sin token y en caché 5 min: `200 {kind: "pr"\|"issue", repo, number, title, state: "open"\|"draft"\|"merged"\|"closed"}`. `204` = sin tarjeta (otro dominio o forma, sin salir a la red; repo privado, límite de GitHub o error); el cliente pinta el enlace normal |
| `/conversations/{id}/messages/{message_id}/speech` | POST | Voz de una respuesta ya terminada (`conversations:write`): PCM16 24 kHz en streaming; `503 tts_unavailable` sin TTS (5.0) |
| `/automations` | GET, POST | Temporizadores y recordatorios activos que ve el aparato (los del hogar y los de su persona), con `conversations:read`; crear, con `conversations:write`: `{"request_id", "kind": "timer"\|"reminder", "text"?, "in_s"?, "at"?, "days"?, "conversation"?}`. Los guarda y los dispara el propio gateway, sin OpenClaw. Ver [`docs/client-protocol.md` §21](docs/client-protocol.md#21-timers-reminders-and-notices) |
| `/automations/{id}` | DELETE | Cancela (`204`; `404 automation_not_found` si no existe, no la ve o ya terminó) |
| `/notices` | GET | Los avisos sin ver, con `ring` (si debe sonar en este aparato) y `late` |
| `/notices/{id}/seen`, `/notices/{id}/snooze`, `/notices/{id}/speech` | POST | Marcarlo visto para todos (`204`); posponerlo (`{"in_s", "request_id"}` → `201` con la automatización nueva; `409 notice_seen` si ya se atendió); su voz en streaming (`503 tts_unavailable` sin TTS) |
| `/speech/dictation` | WS | Dictado (`conversations:write`): `{"protocol": 5, "token"}`, audio PCM float32 16 kHz y `{"type":"end"}` → `transcription_partial`/`transcription`; no inicia turnos. Con `speak: true` en un mensaje, la voz de su respuesta llega por `/events` (y la de los avisos con `/events?audio=1`). Ver [`docs/client-protocol.md` §16](docs/client-protocol.md#voz-sin-el-websocket-de-conversación-50) |
| `/home/users` | GET | Personas del hogar: `id`, `username`, `display_name`, `role`, `agent` (el suyo; `null`, el de lo común), `allowed_agents` (los que puede usar; `null`, todos), `is_active`, `created_at`, `effective_agent`, `agent_shared` y `own_agent` (`{id, state, reason, model}` o `null`; `state` `pending`/`ready`, y `reason` dice por qué está parado) |
| `/home/users` | POST | Alta: `{"username", "display_name", "password" (8+, provisional: la persona elige la suya al entrar), "allowed_agents", "role"?, "agent"?}`. `allowed_agents` es obligatorio: una lista o `null` (todos); sin él, `422`. En su lugar, `"own_agent": {"id"?, "name"?, "model"?, "tools"?}` le crea uno propio sin terminal, que nace `pending` (pide también «Crear y cambiar agentes», como `POST /home/users/{id}/agent`). `409 username_taken`/`agent_name_taken`, `422 model_not_found` |
| `/home/users/agent-models` | GET | Los modelos que OpenClaw ya usa y el de por defecto, para `own_agent` |
| `/home/users/{id}/agent` | POST | Un agente propio para quien ya existe: `{"id"?, "name"?, "model"?, "tools"?}`. Deja los que tenía (salvo los comunes de Fogar) y no habla hasta que esté `ready`; sus conversaciones con otros agentes quedan de solo lectura. `409 own_agent_exists`/`agent_name_taken`, `422 owner_has_all_agents`, `503` sin OpenClaw |
| `/home/agents` | GET | Todos los agentes de OpenClaw: `id`, `name`, `default`, `model`, `terminal` y `files` (dónde ejecuta), `kind` (`own`, `common`, `unmanaged`: los que no creó Fogar), `user_id`, `state`, `reason`, `tools`, `people` (quién puede usarlo), `household` y, eliminado, `left_at`, `purge_at` y `with_person` |
| `/home/agents` | POST | Uno común, sin terminal: `{"id", "name", "model"?, "tools"?}`. `tools`: al menos uno de `web`, `tv`, `home`, `reminders`; sin él, todos. Lo usa quien tenga «todos» o lo tenga en su lista. `409 agent_name_taken`, `422 model_not_found`, `503` sin OpenClaw |
| `/home/agents/{id}` | PATCH | `name` y `model` (sin parar a nadie) y `tools` (`pending` hasta comprobarlo). Solo los que creó Fogar (`404 agent_not_managed`) y están listos (`409 agent_not_ready`). Ampliar `tools` de uno común pide tener «todos» (`403 agents_not_yours`); el propio de alguien, poder con esa persona (`403 beyond_you`, y `409 user_changed` si cambia entre medias) |
| `/home/agents/{id}/retry` | POST | `202`: vuelve a intentar crearlo, cerrarlo o, si está eliminado, quitarlo de OpenClaw |
| `/home/agents/{id}` | DELETE | Elimina uno que creó Fogar: deja de contestar ya y se guarda 30 días. Ese día se borra con su carpeta y **todas** las conversaciones con él, también las privadas de otros; su `id` no se puede volver a usar. Uno común pide tener «todos» (`403 agents_not_yours`). `409` si alguien depende de él: `agent_of_home`, `agent_default`, `agent_only_of_person`, `agent_only_of_device` (la lista lo dice antes, en `stays`). `503` sin OpenClaw. Mientras se guarda no se le puede dar a nadie (`422 agent_leaving`) |
| `/home/agents/{id}/recover` | POST | `202`: lo recupera antes de `purge_at` (`409 too_late`), cerrado y con su memoria. Uno propio que se fue con su persona se recupera con ella (`409 user_leaving`); si ella ya tiene otro, `409 own_agent_exists` |
| `/home/users/{id}/agent/retry` | POST | `202`: vuelve a intentar crear su agente propio o, si ya no está cerrado (`agent_changed`: alguien lo abrió, o esta versión pide un límite más), lo vuelve a cerrar. `404 no_own_agent` |
| `/home/users/{id}` | PATCH | `display_name`, `role`, `agent` (`null` vuelve al de lo común), `allowed_agents` (`null`, todos), `is_active`. Desactivar corta ya sus dispositivos |
| `/home/users/{id}/password` | PUT | Contraseña provisional (`{"password"}`), solo con la `X-Admin-Token`: la recuperación de la CLI (pone a cero el freno de intentos; cuando la persona elige la suya se cierran sus otros aparatos). Cualquier otro, también sobre su propia cuenta, recibe `403 others_credential`: la propia se cambia con la actual (`PUT /auth/me/password`) |
| `/home/users/{id}` | DELETE | La da de baja: deja de poder entrar ya y se para lo que tenga en marcha, responda OpenClaw o no. Su cuenta, su agente propio (fuera de OpenClaw, con su memoria y su carpeta) y sus conversaciones se guardan 30 días; ese día se borran, también en OpenClaw. Repetirlo no cambia la fecha. En `GET /home/users` sale con `left_at`, `purge_at` y `private_conversations`, y mientras tanto lo único que se le puede hacer es recuperarla (`409 user_leaving`) |
| `/home/users/{id}/recover` | POST | Deshace la baja antes de `purge_at` (`409 too_late` después): vuelve con su agente y sus conversaciones, y tiene que iniciar sesión otra vez |
| `/home/roles` | GET | Los permisos que existen (`permissions`: `id`, `group`, `label`, `hint`, `requires`) y los roles (`roles`: `id`, `name`, `builtin`, `adjusted`, `permissions`, `people`). Los de serie tienen por `id` `owner`, `admin` y `member` |
| `/home/roles` | POST | Rol propio: `{"name", "permissions"}`. `409 role_name_taken`, `422 invalid_permissions`, `409 too_many_roles` |
| `/home/roles/{id}` | PATCH | `name`, `permissions`. También ajusta Administrador y Miembro (solo sus permisos); el Dueño no se toca (`role_fixed`). Se nota en la siguiente petición de quien lo tiene |
| `/home/roles/{id}` | DELETE | Borra un rol propio que no tenga nadie (`409 role_in_use`); en uno de serie, lo deja como venía |
| `/home` | GET, PATCH | El hogar: `name`, `agent`, el de lo común (`null` = la cascada de siempre), y `notify_client_id`, su dispositivo de avisos: cualquier aparato activo del hogar, del hogar o personal (`null` = ninguno; `422 invalid_notify_device` si no vale). Retirar un aparato lo quita de donde estuviera elegido; desactivarlo, no |
| `/system/access` | GET | Vías para llegar al gateway (`public`, `tailscale_https`, `tailscale`, `lan`), cada una con su estado (`ok`, `protected`, `other_gateway`, `unreachable`, `unverified`, y `conflict` solo si un `tailscale serve` ajeno ocupa el puerto del gateway, o uno nuestro cuando no se puede comprobar que el gateway escucha; con la causa en `detail`; nunca se recomienda. Un serve nuestro en el 8004 con el gateway escuchando (5.2.1) es una vía `tailscale_https` normal, buena solo si su verificación da `ok`; si da `unreachable (tls)` u otra cosa, `status` avisa) y la recomendada; `{"docker": bool, "routes": [...]}`, en caché 15 s |
| `/home/ha`, `/home/ha/home`, `/home/ha/stream` | GET | Con `home:read` o `home:control`: la casa de Home Assistant que Fogar ve por el túnel de `/ws/ha` (solo lectura, copia en memoria, nunca en la BD): estado y recuentos (siempre 200), la casa entera (`503 ha_unavailable` si no está sincronizada) y un SSE en vivo. Es lo que enseña la vista «Casa» del panel. Ver [`docs/client-protocol.md` §17](docs/client-protocol.md#17-puente-de-home-assistant-wsha) |
| `/home/ha/entities/{entity_id}/actions` | POST | Con `home:control`: una acción sobre una entidad de la casa (`{"action", "params"?, "confirm"?}`), solo las del catálogo cerrado del gateway. Una política decide: un admin (o la máquina) puede todo y las acciones delicadas (abrir una cerradura, desarmar la alarma…) le piden `confirm: true` (`409 confirmation_required`); un miembro o un aparato del hogar, solo acciones cotidianas sobre entidades expuestas a Assist (`403 action_not_allowed` + `reason`). También `404 entity_not_found`, `422 unsupported_action`/`invalid_params`, `503 ha_unavailable`, `504 ha_timeout`, `502 ha_action_failed`; `200 {"ok": true}`. Tabla completa en [`docs/client-protocol.md` §17](docs/client-protocol.md#control-de-la-casa-i3) |
| `/home/ha/controls` | GET | Con `home:read` o `home:control`: por entidad, las acciones que quien llama puede hacer y si piden confirmación (lo que pinta la vista «Casa») |
| `/home/ha/policies`, `/home/ha/policies/{entity_id}` | GET, PUT, DELETE | Con `home:admin`: el ajuste por entidad, `{"mode": "all_delicate" \| "blocked" \| "everyday"}` (todo delicado, no se toca desde Fogar, o cotidiana: deja de pedir permiso lo que lo pedía solo porque Fogar no sabe qué hace, como un enchufe o un botón). El `GET` lista también lo que queda sin clasificar. Se guarda en la BD |
| `/home/ha/rules`, `/home/ha/rules/{id}` | GET, POST, DELETE | Con el permiso «Roles»: qué no puede tocar cada persona o cada rol. `{"user_id" \| "role", "target": "entity" \| "device" \| "area_domain" \| "area" \| "domain" \| "all", "entity_id"?, "device_id"?, "area_id"?, "domain"?, "effect": "deny" \| "allow"}`. El `GET` dice además a quién alcanza hoy (`people`, `household`). Ver «Reglas de la casa» |
| `/home/ha/rules/reach` | GET | Con «Roles» y ver la casa: qué puede tocar hoy una persona (`?user_id=`) o un rol (`?role=`), con todo contado (su rol, sus reglas, lo bloqueado y lo que no está expuesto): `{"can", "cannot", "restricted", "speaks"}` |
| `/home/ha/actions` | GET | Con `home:admin`: el registro de órdenes a la casa (quién, qué entidad, qué acción y cómo acabó; sin parámetros), lo más reciente primero, `?limit=` (1–200, por defecto 50) y `?before=<id>`. Se guarda 90 días o 10 000 filas |

**Aparatos conectados (#473).** Cada aparato de `/home/devices` lleva `connected` y `connected_since`: si tiene ahora una sesión de `/ws/stream`, el puente `/ws/ha` o un `/events` abierto (con 10 s de margen entre reconexiones), según la memoria del gateway. Por `/events`, quien tiene `home:read` recibe `device_added`, `device_updated`, `device_removed`, `device_connected` y `device_disconnected`, para no tener que sondear la lista. Ver [`docs/client-protocol.md` §18](docs/client-protocol.md#18-aparatos-quién-está-conectado-y-hablar-por-ellos-471-473).

En `/home/users`, siempre queda un dueño activo (`409 last_owner`) y solo un dueño o la máquina tocan a un dueño o dan ese rol (`403 owner_only`); lo mismo vale en `/home/devices` para editar, retirar o rotar la clave de un dispositivo personal de un dueño. Un administrador nombra a otro, pero solo un dueño (o la máquina) lo degrada, lo desactiva o lo borra (`403 owner_only`), y nadie cambia su propio rol (`403 own_role`).

**Nadie toca a quien puede algo que él no puede** (`403 beyond_you`): un administrador con los agentes limitados no edita, borra ni da contraseña a una persona que tenga alguno que él no tiene, ni cambia, retira o rota la clave de un aparato (personal o del hogar) que lo tenga. Tampoco le da o le quita una familia de herramientas a un aparato así, ni un perfil a una persona así. Tampoco crea un aparato o un código con más agentes que él (`403 agents_not_yours`): si no los dice, el aparato nace con los suyos.

**Roles propios.** Además de Dueño, Administrador y Miembro, un hogar crea los suyos con catorce permisos (ver, controlar y abrir la casa, y hablar por sus altavoces; hablar, aprobar y ordenar conversaciones; personas, roles, agentes, aparatos, estado, registro y ajustes) y los da con `role_id` en `/home/users` (`null`, vuelve a su rol de serie). En «Personas», en `fogar-gw roles` o por la API. Quien tiene uno sale con `role: "member"` y su `role_id` y `role_name`, para que un cliente antiguo no le dé de más. Reglas:

- Nadie da, crea ni edita un rol con permisos que no tiene (`403 permissions_not_yours`), ni toca a quien puede más que él (`403 beyond_you`), ni cambia su propio rol (`403 own_role`).
- Un aparato del hogar habla como un miembro y el agente toca la casa por él: para crear uno hacen falta los permisos de lo que hará, no solo «Aparatos». Un código de emparejamiento deja de valer si quien lo abrió ya no podría abrirlo.
- En una conversación **del hogar** el agente actúa como un miembro, también cuando ya nadie está hablando (una tarea programada). Quien no puede hablar, ver y controlar la casa la lee, pero no escribe en ella (`403 role_not_allowed`, cierre 4011). Las suyas, privadas, funcionan con lo que su rol permite.
- **Reglas de la casa.** Una regla prohíbe a una persona o a un rol tocar algo de la casa (una entidad, un aparato, una habitación, un tipo o todo); lo sigue viendo. Solo recortan: `allow` es la excepción a una prohibición más amplia. La de la persona gana a la de su rol, y luego la más concreta; en un empate, prohibido. Valen igual desde la app, por el agente y al aprobar (cuentan las de quien habla y las de quien aprueba). Un dueño no tiene; los aparatos y las conversaciones del hogar siguen las del rol Miembro. Quien tiene alguna prohibición no usa escenas, scripts, grupos ni lo que Fogar no sabe qué hace (enchufes, botones) sin un `allow` para esa entidad, no da permisos sobre la casa (un administrador con una sola prohibición no gestiona a quien pueda controlarla, ni da de alta miembros, ni crea aparatos del hogar o códigos que conversen) y, si tiene más que un miembro, lee las conversaciones del hogar sin escribir en ellas. Un grupo hecho fuera de Home Assistant (en Hue, por ejemplo) parece una luz normal: hay que prohibirlo aparte.
- Los ajustes de una entidad (bloquearla o hacerla delicada) piden «Ajustes» y además «Abrir puertas».
- Un aparato que inició sesión antes de esta versión guardó sus permisos recortados por su rol de entonces: si a su persona le dan más, tiene que volver a entrar una vez.

**Qué agentes usa cada persona** (`allowed_agents` en `/home/users`; `--allow-agent` y `--all-agents` en `fogar-gw users`; «Agentes» en Personas). Valen los que estén a la vez en su lista y en la de su aparato: un aparato puede tener menos agentes que su persona, nunca más. Un cambio se nota en la siguiente petición y, en una sesión abierta, en la siguiente revalidación (`4020`). Una conversación común con un agente que no puede usar no existe para ella (`404`, `4100`, fuera de la lista y de `/events`); las suyas las sigue leyendo aunque pierda el agente, pero no las continúa (`403 agent_not_permitted`, `4020`). Lo mismo vale para un aparato del hogar con `allowed_agents`. Una lista ilegible en la BD no concede nada. Reglas: un dueño los tiene todos (`422 owner_has_all_agents`); con una lista, el agente que atiende a la persona es obligatorio y uno de ella (`422 agent_required`, `422 agent_not_allowed`); un administrador no da agentes que él no tenga (`403 agents_not_yours`) ni cambia su propia lista (`403 own_agents`); si otra petición le cambia el rol o los agentes a la vez, `409 user_changed`. Quitarle a alguien el rol de dueño exige decir a la vez sus agentes (una lista o `null`; si no, `422 choose_agents`). **Un agente propio es de una sola persona**: nadie más lo usa ni lo ve en las listas, aunque tenga «todos», sea dueño o hable desde un aparato del hogar, y no se le puede dar a otro (`422 agent_is_personal`); mientras el suyo no está listo, esa persona no habla con ninguno. Fogar lo crea al dar de alta a alguien con `own_agent` (`--own-agent`; «Uno propio, sin terminal» en Personas): un agente nuevo en OpenClaw con búsqueda en Internet, la casa, la tele y los recordatorios, sin terminal ni archivos. Quien lo tiene solo puede usar además los comunes que creó Fogar (`422 own_agent_only`). Fogar comprueba que está cerrado antes de activarlo; si alguien lo abre en OpenClaw, su persona deja de poder hablar hasta que se vuelva a limitar desde Personas o desde Agentes, la pantalla donde se crean, se cambian y se dan los agentes. Con un nombre que OpenClaw ya tiene, el alta falla (`409 agent_name_taken`). Al borrar a la persona, su agente se queda en OpenClaw. Hace falta que OpenClaw dé a Fogar `operator.admin`. No limita lo que un agente pide a otro dentro de OpenClaw: eso se configura allí.

Los tres de `/system/services/*` comparten la forma `{"name", "state", "connected_at", "reconnect_attempts", "last_error"}`; los de transcriber y TTS añaden `provider` y, con ElevenLabs, `counters`.

**Conversaciones (M19).** Cada sesión habla en una conversación, que es una sesión de OpenClaw (`agent:{agente}:fogar-{id}`). Quien no elige cae en la del día (una por cliente, agente y día; el día empieza a las `CONVERSATION_DAY_START_HOUR`, y una sesión abierta días pasa a la nueva en su primer turno tras el corte); un cliente puede elegir una de las suyas o crear una (`conversation` en el handshake). El gateway solo guarda el índice (tabla `conversations`, sin texto): lo dicho y el título viven en OpenClaw. Cada conversación es del hogar o privada de una persona, según el dispositivo que la crea (4.0): un dispositivo del hogar abre solo las del hogar; uno personal, también las de su usuario. La web inicia sesión (`/auth/login`) y entra en el WebSocket con su `token`, como cualquier dispositivo. Quitar un cliente lo **retira** (4.0): su clave deja de valer y sus conversaciones se conservan, siempre con su hogar y su dispositivo; la base de datos lo garantiza con claves foráneas (el gateway activa `PRAGMA foreign_keys` en cada conexión). Protocolo: [`docs/client-protocol.md` §14](docs/client-protocol.md#14-conversaciones).

Los campos de un cliente (`POST`/`PATCH /home/devices`) están en `src/fogar_gateway/models/admin_schemas.py` y sus defaults en `src/fogar_gateway/db/models.py`. Desde la terminal, `fogar-gw`. Los comandos de clientes y de estado necesitan el gateway en marcha y pasan por esta API (la CLI nunca escribe en la BD); `doctor` y `config` funcionan también con el gateway parado:

```bash
fogar-gw                        # en una terminal: menú interactivo; en un script: la ayuda
fogar-gw init                   # instalación nueva: <base>, config.env con ADMIN_TOKEN aleatorio y la BD
fogar-gw onboard [--answers FILE] [--no-service]   # asistente: OpenClaw, voz, servicio y dashboard
fogar-gw configure [--no-service]   # menú: cambia una parte (voz, OpenClaw, acceso); reinicia solo si cambió algo
fogar-gw token                  # el token de la máquina (ADMIN_TOKEN: la CLI y la recuperación), solo en una terminal
fogar-gw access                 # por dónde entrar: la URL del panel, verificada, con la vía recomendada
fogar-gw access setup           # activa HTTPS (Tailscale en el primer puerto libre de 8444, 8445, 9443, 10443, 18443, o tu dominio) y después lista las vías
fogar-gw serve [--create-db]    # arranca el gateway (puerto 8004, host GATEWAY_HOST); lo usa el servicio, no hace falta lanzarlo a mano y no sale en `--help`
fogar-gw doctor                 # diagnóstico: configuración, BD, permisos, candado, gateway y servicios
fogar-gw plugin check           # el plugin Fogar de OpenClaw: instalado, publicadas y sus notas
fogar-gw plugin update [VERSIÓN] [--yes]   # instala la última (o VERSIÓN) y espera; sin OpenClaw aquí, dice cómo hacerlo a mano
fogar-gw config show            # ajustes efectivos y su origen (entorno, config.env o por defecto)
fogar-gw config get <AJUSTE> | validate
fogar-gw config set <AJUSTE> [VALOR|-]   # escribe en config.env; unset <AJUSTE> lo quita
fogar-gw install [--exe RUTA]   # servicio de usuario de systemd: lo instala y lo arranca
fogar-gw start|stop|restart     # restart pregunta; en scripts: fogar-gw --yes restart
fogar-gw uninstall              # quita el servicio (pregunta); no toca los datos
fogar-gw migrate --from-docker DIR   # copia una instalación Docker (.env y BD) a la nativa
fogar-gw logs [-f] [-n N] [--level NIVEL] [--session ID]
fogar-gw status                 # gateway, servicio, por dónde entrar, orquestador, voz, personas, dispositivos, datos y el siguiente paso
fogar-gw version
fogar-gw clients list           # nombre, id corto, tipo, activo, agente y huella fp
fogar-gw clients show <ref>     # <ref>: id, prefijo de id (≥ 4) o nombre
fogar-gw clients add --name … [--type ha|esp32|web|app|screen] [--agent …] [--allowed-agent …] [--import-key]
fogar-gw clients edit <ref> [--name …] [--set tts_speed=1.2 …] [--set output_mode:='["text"]']
fogar-gw clients enable|disable <ref>
fogar-gw clients rotate-key|remove <ref>    # preguntan; en scripts: fogar-gw --yes clients remove <ref>
fogar-gw pair [--name …] [--type …] [--agent …] [--set …] [--no-wait]   # código para que un cliente se dé de alta solo
fogar-gw users list             # personas: rol, agente (* si lo comparte) y si está activa
fogar-gw roles list | permissions               # roles y permisos que existen
fogar-gw roles add NOMBRE [--from ROL] [--allow PERMISO …] [--deny PERMISO …]   # uno propio
fogar-gw roles edit ROL … | remove ROL          # remove en uno de serie: como venía
fogar-gw users add USUARIO [--name …] [--role owner|admin|member|ROL] [--agent …] (--allow-agent … | --all-agents)   # la contraseña, oculta o por stdin
fogar-gw users edit USUARIO [--name …] [--role …] [--agent …|--common-agent] [--allow-agent …|--all-agents]
fogar-gw users enable|disable|remove|recover USUARIO
fogar-gw users reset-password USUARIO   # la recuperación, en la máquina del gateway: una provisional
```

Opciones globales: van **antes** del subcomando (`fogar-gw --yes clients remove X`; después, click no las reconoce): `--home` (`FOGAR_GATEWAY_HOME`, por defecto `~/.fogar-gateway`), `--url` (`FOGAR_GW_URL`, por defecto `http://127.0.0.1:8004`, o el puerto 8004 de `GATEWAY_HOST` si es una IP literal de esta máquina; con un nombre, usa `--url`/`FOGAR_GW_URL`: la CLI manda el token por HTTP y no sigue a un nombre que podría resolver a otra máquina), `FOGAR_GW_TOKEN` (o `--token`, que avisa por stderr porque queda en el historial de la shell y en `ps`; si no, `ADMIN_TOKEN` o `config.env`), `--json` y `--yes`. `FOGAR_GATEWAY_HOME` la leen el gateway y la CLI; `FOGAR_GW_URL` y `FOGAR_GW_TOKEN`, solo la CLI. Códigos de salida: 0 bien, 1 error, 2 uso incorrecto, 3 gateway inalcanzable, 4 el servicio sigue arrancando (`install`, `start`, `restart` y `config set`: vivo pero sin responder en 120 s).

- **Configuración que leen la CLI y el gateway:** variables del proceso → `<base>/config.env` → valores por defecto, con `<base>` = `--home`, `FOGAR_GATEWAY_HOME` o `~/.fogar-gateway`. Nunca el `.env` del directorio actual. Una `DATABASE_URL` relativa se resuelve contra `<base>`. Los secretos (`*_TOKEN`, `*_KEY`) salen siempre enmascarados, también en `--json`.
- **`--set`:** `campo=valor` manda texto (el servidor convierte números y booleanos); `campo:=json` manda JSON (listas, `null`). Un campo desconocido sale con 2 y lista los editables.
- **`config set`:** valida el valor de ese ajuste antes de escribir y rechaza saltos de línea (también `\f`, `\v` y los separadores de línea Unicode) y caracteres nulos; si después la configuración tiene fallos (en ese u otro ajuste), los avisa sin deshacer el cambio, antes de ofrecer el reinicio (`problems` en `--json`, y el aviso en stderr). Los fallos se juzgan como los verá el servicio: solo `config.env`, sin las variables de tu shell (p. ej. una `ELEVENLABS_API_KEY` exportada no cuenta). Los secretos (`*_TOKEN`, `*_KEY`) nunca van como argumento, para que no queden en el historial: se piden por prompt oculto (`fogar-gw config set ADMIN_TOKEN`) o, en scripts, se leen de un fichero por stdin (`fogar-gw config set ADMIN_TOKEN - < fichero`); un `echo` dejaría el secreto en el historial. Si el servicio de esta base está activo, ofrece reiniciarlo (como `fogar-gw restart`: espera a `/healthz` y sale con 1 si no arranca o con 4 si sigue en marcha sin responder aún, con el cambio ya guardado); si no, el cambio se aplica al reiniciar (`fogar-gw restart`). Con un fallo que impediría arrancar (un ajuste inválido, o la voz elegida sin su clave o su voz) no lo reinicia, ni con `--yes`: corrígelo y reinicia después. Un `ADMIN_TOKEN` corto o redes de confianza demasiado amplias se avisan pero no lo impiden. `config unset` también quita ajustes retirados que el log pide borrar (p. ej. `ORCHESTRATOR_RECONNECT_MAX_DURATION`). Avisa si la variable está también en el entorno, porque esa manda sobre `config.env`.
- **`--import-key`** lee la clave de stdin, nunca de un argumento.
- **En Docker:** `docker exec fogar_gateway fogar-gw …`. La imagen fija `FOGAR_GATEWAY_HOME=/app`, así que `doctor` encuentra la BD del volumen. Sin `-t` no hay terminal: no se abre el menú y `rotate-key`/`remove` necesitan `--yes` (o usa `docker exec -it`).

Auth: `X-Admin-Token` = `ADMIN_TOKEN` (la CLI, en la máquina del gateway) o `Authorization: Bearer <token>` de un aparato con `home:admin` (solo puede tenerlo uno personal de un **dueño o administrador** que lo pidió); sin él, `403 missing_scope`. `/conversations` pide `conversations:read` (listar, historial, agentes) o `conversations:write` (crear). Sin credenciales o con un token que no vale → `401`. Si llega `X-Admin-Token`, manda él aunque haya Bearer. `ADMIN_TOKEN` vacío y `X-Admin-Token` presente → 503.

**Límites de toda la API HTTP:** un cuerpo de más de 1 MiB recibe `413 {"detail": "request body too large"}` antes de cualquier validación o autenticación (cuenta los bytes recibidos, también sin `Content-Length`). La excepción es `POST /conversations/{id}/messages`, que puede llevar archivos: 9 MiB, y no se lee nada hasta saber quién llama y que ve esa conversación. Un `422` lista campo, tipo y mensaje de cada error, nunca el valor recibido. No hay `/docs`, `/redoc` ni `/openapi.json`: la referencia es esta página.

### OpenAI-compatible (`/v1/*`, la puerta estándar)

Cualquier herramienta que hable la API de OpenAI (Home Assistant, un script, otra app) entra por `/v1` con la clave de un aparato y habla en una conversación de Fogar que los demás aparatos ven.

**Autenticación (5.0, `resolve_v1_caller` en `src/fogar_gateway/api/openai_routes.py`):** siempre `Authorization: Bearer <token>` de un aparato con `conversations:write`, el mismo token que su handshake WebSocket. Sin Bearer, o con uno que no vale → `401`; sin el permiso → `403 missing_scope`; con la configuración del aparato ilegible en la BD (`allowed_agents` corrupto, solo editándola a mano) → `500 internal_error`. **Ninguna IP exime** (fuera `TRUST_LOOPBACK` y `TRUSTED_NETWORKS`): da igual que llegue de loopback, de la LAN o tras un proxy. Para Home Assistant, crea un aparato con `fogar-gw clients add --name "Home Assistant" --type ha` y pega el `token` que enseña como API key en la integración (Home Assistant no puede canjear un código de `fogar-gw pair`). La clave de Home Assistant de la 4.x sigue valiendo.

- **Conversación:** la cabecera `X-Fogar-Conversation: <id>` elige una que el aparato pueda ver (si no, `404 {"error": "conversation_not_found"}`), y fija el agente: un `model` que pide otro es `409 {"error": "conversation_agent_mismatch"}`. Sin la cabecera, la **conversación por defecto del día** del aparato para ese agente (M19), como un cliente WebSocket que no elige.
- `model` selecciona el agente (sin distinguir mayúsculas) y se aplican `default_agent`/`allowed_agents` del aparato (violación → `403`; un `model` que no es un id de agente válido, con `:` o espacios, es `403 agent_not_available` aunque OpenClaw no esté conectado). Sin `model`, o con el alias `fogar-gateway`, la cascada: `default_agent` del aparato, `DEFAULT_AGENT`, el agente por defecto de OpenClaw y `main`.
- `TRUSTED_PROXIES` (por defecto `127.0.0.1,::1`) ya solo decide qué IP sale en los logs: la de `X-Real-IP` si el peer es uno de esos proxies, y ninguna (con el peer entre paréntesis) si el proxy no la manda bien o hay cabeceras de túnel. Una entrada inválida o demasiado amplia sale como WARNING al arrancar y en `fogar-gw config validate`/`doctor`.
- Host de escucha de `fogar-gw serve` (también en Docker): `GATEWAY_HOST` (default `0.0.0.0`); detrás de un proxy en el mismo host usa `GATEWAY_HOST=127.0.0.1`.
- `HANDSHAKE_MAX_BYTES` mide **caracteres**, no bytes (con caracteres multibyte el tope real puede ser hasta 4x mayor). El tope de 1 MiB por mensaje WebSocket lo pone `fogar-gw serve`: con `uvicorn` a mano rige el de uvicorn (16 MiB).
- **`/v1` pasa por el canal de su conversación** (como un mensaje del WebSocket): las sesiones que tengan abierta esa conversación ven su mensaje y su turno (con el aparato como origen, sin audio). Su respuesta es siempre la de su propio run: si hay un turno en marcha en la conversación, la petición espera a que termine (y lo que llegue mientras corre el suyo espera detrás), así que dos peticiones a la vez ya no reciben `409 turn_in_progress`: la segunda espera a la primera. Esa espera tiene tope: si en `TURN_TIMEOUT_S` la conversación no queda libre, `502 turn_timeout` sin enviar nada. Si otro aparato para su turno (`cancel` o un `send` con `interrupt`, que se atienden en el acto aunque ese aparato tenga envíos esperando), `502 turn_cancelled`; si OpenClaw incorpora su mensaje a un turno que empezó a la vez (un push), `502 turn_absorbed`, nunca una respuesta vacía.

| Endpoint | Método | Descripción |
|----------|--------|-------------|
| `/v1/models` | GET | Devuelve el alias `fogar-gateway` y los agentes del roster de OpenClaw que el aparato puede usar (filtrados por `allowed_agents`); sin roster, solo el alias |
| `/v1/chat/completions` | POST | Chat completion; soporta `stream: true/false`. Si el último mensaje `user` falta o solo tiene espacios → `400 empty_message`, sin llamar a OpenClaw. Si el cliente corta antes de la respuesta (con o sin stream), su run (solo ese) se aborta en OpenClaw; si su aparato se retira, se desactiva o cambia de clave a mitad, también, y la respuesta acaba en `401` (sin stream) o en un error `session_revoked` dentro del flujo |

---

## Protocolo WebSocket — resumen rápido

El cliente envía un handshake JSON como primer mensaje. Si es válido, el gateway responde con `ready` y la sesión comienza.

**Cada mensaje y su turno de respuesta (5.0):**
```
→ {"type":"send","text":"Hola"}
← {"type":"message","id":"<runId>","conversation":"<id>","text":"Hola","from":{"source":"device","device_id":"<id>","name":"<nombre>","self":true},"state":"delivered"}
← {"type":"turn_start","turn_id":"t-1","turn_seq":1,"conversation":"<id>","origin":"user","by":{"device_id":"<id>","name":"<nombre>","self":true}}
← {"type":"token","turn_id":"t-1","text":"Hola,"}
← [0xA1][0x00][0x01][PCM16 24kHz...]   ← audio binario con header
← {"type":"turn_end","turn_id":"t-1","reason":"done"}
```

Un `send` con un turno en curso no lo corta: queda `pending` en la cola de OpenClaw (`"interrupt": true` corta y envía; `withdraw` quita un pendiente; `cancel` para el turno para todas las sesiones de la conversación). Hablar encima no corta nada: el barge-in lo decide el cliente. Un aviso (push) se lee en todas las sesiones que tienen abierta su conversación y suena solo en su dispositivo de avisos (el de su dueña si es privada, el del hogar si es común; si no tiene ninguna sesión en ella, le llega igual, en cola detrás de su turno); sin dispositivo de avisos elegido, no suena en ningún sitio. Ver [`docs/client-protocol.md`](docs/client-protocol.md) para la referencia completa incluyendo interrupciones, transcripción, push turns y manejo de errores.

**Dónde suenan los avisos.** Se elige en la web: cada persona, el suyo en «Mis dispositivos» («Avisos en…», uno de sus aparatos personales activos); un dueño o administrador, el del hogar en «Personas» («Avisos del hogar en…», cualquier aparato activo del hogar). Mientras no hay uno elegido, la web avisa «Elige dónde suenan los avisos». Al actualizar a la 5.0 no hay ninguno: hasta elegirlo, los recordatorios solo se leen en las sesiones que tienen abierta su conversación (y siguen en el historial de OpenClaw). También por la API: `PATCH /auth/me` y `PATCH /home`.

---

## Instalación

La vía recomendada es la **instalación nativa** (servicio de usuario de systemd, solo Linux). Docker queda como [alternativa](#docker-alternativa). `<base>` es `~/.fogar-gateway` (o `--home` / `FOGAR_GATEWAY_HOME`).

### Instalación nativa

**Requisitos:** Linux (x86_64 o aarch64) con systemd de usuario y un OpenClaw en este mismo equipo (o accesible por túnel SSH), 2026.6.11 o posterior. Lo demás lo comprueba el instalador. Ejecútalo con tu usuario, no como root: el servicio es de tu usuario.

```bash
curl -fsSL https://github.com/fogarhome/fogar-gateway/releases/latest/download/install.sh | sh
```

Qué hace `install.sh`:

1. Comprueba Linux, la arquitectura y `systemctl --user`. Si falta `git` (`sudo apt-get install -y git`) o linger (`sudo loginctl enable-linger $(id -un)`; sin él, el servicio se para al cerrar tu sesión), enseña el comando y pregunta «¿lo ejecuto yo? [s/N]» (en inglés, «shall I run it? [y/N]»; acepta `s`, `si`, `sí`, `y` o `yes`, sin distinguir mayúsculas): nada con `sudo` sin un sí. Los mensajes salen en español si `LC_ALL`, `LC_MESSAGES` o `LANG` (el primero definido) empieza por `es`, y en inglés en cualquier otro caso. Sin terminal, o con otra respuesta, sale y te dice qué ejecutar. El asistente (`fogar-gw onboard`) y la CLI siguen solo en español.
2. Instala [uv](https://docs.astral.sh/uv/) si falta, y `fogar-gw` con `uv tool install` en la versión de la release, con su `constraints.txt` (las mismas versiones que la imagen Docker). Antes de instalar descarga el wheel, `constraints.txt` y `SHA256SUMS` de la release y no instala nada si los dos primeros no coinciden con el tercero; las releases anteriores a la v5.4.3 no tienen `SHA256SUMS` y se instalan como en [Sin el instalador](#sin-el-instalador). Eso detecta una descarga rota o un fichero cambiado suelto, no una release cambiada entera: para eso, comprueba antes su procedencia con `gh attestation verify fogar_gateway-X.Y.Z-py3-none-any.whl --repo fogarhome/fogar-gateway --signer-repo fogarhome/.github`. Las dependencias de PyPI se fijan por versión, no por hash (uv no los comprueba en constraints). `uv tool update-shell` deja `~/.local/bin` en el PATH de las terminales nuevas; si la tuya aún no lo tiene, el instalador acaba diciéndolo (abre otra terminal o usa `~/.local/bin/fogar-gw`).
3. La primera vez lanza el asistente, `fogar-gw onboard` (abajo). Sin terminal (p. ej. `ssh host 'curl … | sh'`) se para ahí: «Instalado. Configúralo con `fogar-gw onboard` o, si vienes de Docker, `fogar-gw migrate --from-docker DIR` y `fogar-gw install`.»

**Volver a ejecutarlo actualiza:** con el servicio ya instalado, reinstala `fogar-gw`, reinicia el servicio (corta las sesiones abiertas) y pasa `fogar-gw doctor`, sin preguntar nada y sin tocar `config.env`.

**Versión:** el `install.sh` de `releases/latest` instala la última release, y el de una release concreta (`…/releases/download/vX.Y.Z/install.sh`), la suya. Para elegir otra: `curl -fsSL … | FOGAR_VERSION=X.Y.Z sh`. Con `sh -s -- --no-onboard` solo instala `fogar-gw`, sin el asistente (es el primer paso para [pasar de Docker a nativo](#pasar-de-docker-a-nativo)); las versiones anteriores a `fogar-gw onboard` (desde la v1.26.0, la primera con `constraints.txt`) solo se instalan con `--no-onboard` o sin terminal. Este `install.sh` instala desde la v5.4.3 (la primera con `SHA256SUMS`); las anteriores, [sin el instalador](#sin-el-instalador).

#### El asistente: `fogar-gw onboard`

`fogar-gw onboard` pregunta lo mínimo y **verifica cada proveedor contra el servicio real antes de guardarlo** en `config.env`.

En una terminal con color empieza con la línea viva de Fogar escribiendo su nombre (con `FOGAR_REDUCED_MOTION=1`, quieta; en una terminal de menos de 60 columnas, no sale). Cada paso se abre con «● Paso» y lo resuelto queda en «■ …». Los colores dicen siempre lo mismo: naranja es lo que pasa ahora, azul lo resuelto, amarillo ◆ un aviso y rosa ▲ un error; el resto va sin color. Con `NO_COLOR`, `--json` o `--answers`, la salida es texto plano.

1. Si falta `config.env` o la BD, prepara `<base>` como `fogar-gw init` (no toca lo que ya exista).
2. OpenClaw: lo busca en este equipo y, si lo encuentra, lee su token él solo con `openclaw gateway auth-token --show` (busca el binario en el `PATH`, en `~/.npm-global/bin` y en `~/.openclaw/bin`; el token no se muestra). Si no encuentra OpenClaw en este equipo, pregunta host y puerto. Si no puede leer el token o el token no pasa la verificación, lo pide: ejecuta `openclaw gateway auth-token --show` en una terminal de la máquina de OpenClaw y pega el resultado (`openclaw config get gateway.auth.token` lo enseña siempre redactado). Con `--answers` el token va siempre en el fichero. Verifica siempre el token, sea leído o pegado (aunque el gateway ya tenga un token de dispositivo) y dice con qué acceso queda («Conectado a OpenClaw … con permisos de administración»). Solo en loopback: para un OpenClaw de otra máquina, un túnel SSH (`ssh -L 18789:127.0.0.1:18789 …`) o, a mano, `fogar-gw config set OPENCLAW_HOST` y aprobar el gateway en OpenClaw (ver [Conexión con OpenClaw](#conexión-con-openclaw)). Sin OpenClaw verificado no sigue.
3. STT y TTS: Fogar Transcriber / Fogar Speaker (`fogar`: los servicios fogar-transcriber y fogar-speaker, `host:puerto` y su clave; otros servicios no son compatibles, el gateway solo habla sus protocolos), ElevenLabs (una sola clave para los dos) o «ahora no» (`off`: sin STT no hay transcripción y sin TTS las respuestas llegan solo en texto). Para Fogar Transcriber la clave se pide siempre (es el `AUTH_TOKEN` de fogar-transcriber); vacía, solo si confirmas que no usa. Con Fogar Transcriber y una clave de ElevenLabs (la de este paso o la ya guardada) pregunta si usarla de reserva (`STT_FALLBACK`). Si una verificación falla y el paso ya estaba configurado, la salida (y la opción por defecto) es «Dejar como está»: nunca lo apaga sin que lo elijas.
4. «¿Desde dónde vas a entrar a Fogar?»: una sola elección entre «Desde casa», «Casa y Tailscale», «Casa y mi dominio» y «Casa, Tailscale y mi dominio». El paso acaba diciendo qué ha quedado listo:
   - **Con Tailscale:** activa HTTPS con `tailscale serve` en el **primer puerto libre** de 8444, 8445, 9443, 10443 y 18443 (`https://<equipo>.ts.net:8444/`; nunca el 443, que suele ser de OpenClaw, ni el 8443, del mando de la TV, ni el del gateway); si todos están ocupados, lo explica y no toca nada. El gateway sigue en el 8004, así que su HTTP sigue respondiendo por la tailnet (si `GATEWAY_HOST` escucha en todas las interfaces). Si `tailscale serve` ya lleva al gateway, en el puerto que sea (443, 8443, uno de la lista o el 8004), te da su `https://…` («Ya está») y no toca nada. **El 8004 (#470, 5.2.1):** `tailscaled` solo ocupa el puerto en la IP de la tailnet y el gateway escucha en `0.0.0.0:8004`, así que normalmente conviven. Un serve nuestro en el 8004 con el gateway escuchando es «Ya está» **solo si responde por HTTPS** (se verifica con la identidad del gateway); si no responde (por ejemplo `tailscaled` solo coge el 8004 por IPv6 y por IPv4 `https://<equipo>:8004` llega al gateway en HTTP plano: error TLS), es un serve roto. Es un conflicto o un serve roto si el del 8004 es **ajeno** (nunca se toca: se avisa de que puede impedir que el gateway arranque), si es nuestro y no responde por HTTPS, o si es nuestro y no se puede comprobar que el gateway escucha (la CLI con el gateway parado): entonces `access setup` lo explica y, con confirmación, lo mueve (activa el nuevo y apaga `tailscale serve --https=8004 off`); sin terminal solo lo explica, y `fogar-gw status` avisa («`tailscale serve` del 8004 no responde por HTTPS: `fogar-gw access setup` lo mueve»). Lo mismo si la mudanza queda a medias (el nuevo activo y el viejo sin apagar y el gateway sin responder): ofrece solo apagar el del 8004. «El gateway escucha» se sabe porque en `/system/access` es el propio proceso que responde y en la CLI porque el gateway contesta en su URL. Si Tailscale pide permiso, te enseña `sudo tailscale set --operator=$USER` y lo ejecuta solo si eliges «Ejecutarlo ahora» (y reintenta una vez); si la tailnet no tiene HTTPS, te da el enlace para activarlo. Sin Tailscale te da los comandos oficiales para instalarlo (`curl -fsSL https://tailscale.com/install.sh | sh` y `sudo tailscale up`) y vuelve a mirar cuando quieras, o sigues sin él: nunca lo instala por ti.
   - **Con mi propio dominio:** una URL `https://` (sin ruta, parámetros ni usuario) que tu proxy haga llegar a `http://localhost:8004`; se añade a `PUBLIC_URLS` sin quitar las que ya hay.

   Lo mismo, en cualquier momento: `fogar-gw access setup`.
5. Instala el servicio, o lo reinicia si ya estaba instalado (con terminal pregunta antes, porque corta las sesiones abiertas), y pasa `fogar-gw doctor`. Si la unidad instalada es de otra base (su `FOGAR_GATEWAY_HOME` no es el de esta ejecución; sin él, la de por defecto), se niega antes de preguntar nada: así un `onboard` con otra base no toca el servicio de producción. Con `--no-service` (o `"service": false` en `--answers`) ni instala ni reinicia nada, ni necesita systemd, y los pasos siguientes hablan con el gateway de `--url` (por defecto `http://127.0.0.1:8004`), que arrancas tú. Por ejemplo, un gateway de prueba junto a producción:

   ```bash
   export FOGAR_GATEWAY_HOME=~/.fogar-gateway-prueba
   fogar-gw init
   uvicorn fogar_gateway.main:app --port 8014 &
   fogar-gw --url http://127.0.0.1:8014 onboard --no-service
   ```

   Lo que `onboard` escribe en `config.env` se aplica al reiniciar ese uvicorn (antes de la cuenta y el dashboard, que hablan con él, basta con que esté en marcha). Las vías al dashboard salen con el puerto de `--url`.
6. «Tu cuenta» (4.0): si el hogar aún no tiene dueño, crea la tuya (usuario, nombre y contraseña dos veces). Con ella entras en el dashboard. Con `--answers`, del campo `owner` (`{"username", "display_name", "password"}`); sin él, solo avisa.
7. Termina en el dashboard:
   - las vías para llegar al dashboard desde otro aparato: la recomendada («Tu dashboard») y las demás, cada una con su estado (verificada, sin comprobar…). Por la LAN es `http://<IP de la LAN>:8004/` (o la de `GATEWAY_HOST` si escucha en una dirección concreta; si solo escucha en loopback y no hay otra vía, te dice cómo entrar con un túnel SSH: `ssh -L 8004:127.0.0.1:8004 …` desde tu equipo, que solo escucha en su loopback; si el puerto reenviado escucha en otra dirección (`-g`, `ssh -L 0.0.0.0:…`), todo lo que entra por él es loopback para `/v1`, ver [OpenAI-compatible](#openai-compatible-v1-para-home-assistant)). Para verlas o cambiarlas después: `fogar-gw access` y `fogar-gw access setup`;
   - en una terminal con color, un QR de la vía recomendada para abrirla con el móvil;
   - cómo se entra: con tu usuario y tu contraseña. Por HTTP solo desde este equipo o la tailnet; desde la LAN, por HTTPS (ver [Personas y sesiones](#personas-y-sesiones-auth-40)). El token de administración ya no se imprime ni se copia: es para la CLI y la recuperación, y dice dónde está (`<base>/config.env`, `ADMIN_TOKEN`) y cómo verlo: `fogar-gw token`.

   Después te espera hasta que abres el dashboard y entras («Conectado»); Enter sigue sin esperar. El primer cliente se empareja desde Clientes, en el dashboard. También da la dirección `ws://<host>:8004/ws/stream` para quien configure un cliente a mano.

**El token de administración (`ADMIN_TOKEN`):** desde la 4.0 ya no abre el panel (allí entra cada persona con su cuenta); es la llave de la máquina (`X-Admin-Token`, puede todo), la que usa la CLI y con la que se recupera la cuenta del dueño. El gateway no limita sus intentos: necesita al menos 32 caracteres ASCII imprimibles, sin espacios (`fogar-gw init` genera uno aleatorio de 43; `config set ADMIN_TOKEN` rechaza uno más corto y `doctor` lo marca). `fogar-gw token` lo escribe solo en una terminal; en una tubería, un fichero o con `--json` se niega, para que no acabe en un log. No lo pegues en chats ni en capturas. Sin la CLI, está en `config.env` (`ADMIN_TOKEN`), legible solo por tu usuario.

Si lo cortas a medias, `config.env` queda como estaba más lo ya verificado, y volver a ejecutarlo retoma. Para cambiar algo más adelante sin repetirlo entero, `fogar-gw configure` (abajo). En el asistente, cada paso que `config.env` ya tiene ofrece primero «Dejar como está», que ni verifica ni escribe nada. Necesita una terminal; para scripts, `fogar-gw onboard --answers respuestas.json` no pregunta nada y un fallo de verificación sale con 1 y su motivo. El fichero lleva secretos: tiene que ser tuyo y con permisos 600. Créalo ya privado, para que no haya un momento en que otros puedan leerlo: `(umask 077; cat > respuestas.json)` y pega el JSON (termina con Ctrl+D), o `install -m 600 /dev/null respuestas.json` antes de editarlo. Escribirlo y después hacer `chmod` deja esa ventana abierta.

```json
{
  "openclaw_host": "127.0.0.1", "openclaw_port": 18789, "openclaw_token": "…",
  "stt": {"provider": "off"},
  "tts": {"provider": "fogar", "url": "localhost:8005", "token": "…"},
  "first_client": {"name": "salón", "type": "ha"},
  "access": {"tailscale_serve": true, "public_urls": ["https://fogar.example.com"]}
}
```

`stt` y `tts`: `{"provider": "fogar", "url"?, "token"?}` (por defecto `127.0.0.1:8003` / `127.0.0.1:8005`, sin clave), `{"provider": "elevenlabs", "api_key"}` (la misma en los dos; si el TTS de `config.env` ya usa ElevenLabs con otra clave, la nueva del STT se verifica también para el TTS antes de guardarla, salvo con `"tts": {"provider": "off"}`) o `{"provider": "off"}`. `first_client` (opcional): `{"name", "type"}` (`ha`, `esp32`, `web`, `app` o `screen`) crea ese cliente si aún no hay ninguno; sin él o con `null`, no crea ninguno. `access` (opcional): `tailscale_serve` (por defecto `false`) activa `tailscale serve` como arriba pero sin preguntar (si hace falta permiso o HTTPS, solo lo explica y sigue: nunca ejecuta sudo) y `public_urls` (por defecto `[]`) añade esas URLs a `PUBLIC_URLS`; una URL que no valga sale con 2. Sin `access`, el paso no se ejecuta. `stt_fallback` (opcional): `"elevenlabs"` u `"off"` escribe `STT_FALLBACK`. `"elevenlabs"` solo vale con `stt` en `fogar` y una clave de ElevenLabs (del fichero o ya guardada); si el STT no queda en `fogar`, la reserva se deja en `off`. `transcriber_partials` (optional boolean, only with `stt` on `fogar`, otherwise an error): writes `TRANSCRIBER_PARTIALS`; without it, it is left as it is. Con `--answers` no espera al dashboard ni escribe el token. Un campo que sobre, u otro que falte, es un error.

#### Cambiar la configuración: `fogar-gw configure`

En un gateway ya instalado, `fogar-gw configure` (o «Configurar» en el menú de `fogar-gw`) enseña las partes que se pueden cambiar y hace solo la que eliges, con los mismos pasos y verificaciones que el asistente:

- **Voz:** STT, TTS, la reserva a ElevenLabs (`STT_FALLBACK`) y, con Fogar Transcriber, los subtítulos en vivo (`TRANSCRIBER_PARTIALS`).
- **OpenClaw:** host, puerto y token.
- **Acceso:** por dónde entrar al dashboard (Tailscale, tu dominio), como `fogar-gw access setup`.

Puedes hacer varias seguidas; al terminar reinicia el servicio una vez, y solo si `config.env` cambió (sin cambios, ni lo reinicia ni lo arranca). Ctrl+C dentro de una parte vuelve al menú y deja guardado lo ya verificado. Con `--no-service` no reinicia nada. Necesita una terminal: en un script, `fogar-gw config set` o `fogar-gw onboard --answers`.

#### Usar el transcriptor de Fogar

Para pasar el STT a fogar-transcriber en un gateway ya instalado: `fogar-gw configure` → «Voz». En «Fogar Transcriber» deja la dirección por defecto, `127.0.0.1:8003` (el puerto del Docker del transcriptor; mejor la IP que `localhost`, que puede ir a IPv6), y pega su clave: el `AUTH_TOKEN` del `.env` de fogar-transcriber (`grep '^AUTH_TOKEN=' .env` en su carpeta). En un script, `fogar-gw onboard --answers` con `stt` en `fogar` y, si quieres, `stt_fallback`.

Sin el asistente, lo mismo a mano. La clave entra por stdin, sin pasar por el historial ni por la pantalla; si el `.env` la tiene entre comillas, quítaselas. Los `config set` que escribes en la terminal preguntan si reinician: contesta que no y reinicia una vez al final.

```bash
grep '^AUTH_TOKEN=' <carpeta de fogar-transcriber>/.env | cut -d= -f2- | fogar-gw config set TRANSCRIBER_TOKEN -
fogar-gw config set TRANSCRIBER_WS_URL 127.0.0.1:8003
fogar-gw config set STT_PROVIDER fogar
fogar-gw config set STT_FALLBACK elevenlabs   # opcional: reserva si el transcriptor no está listo
fogar-gw restart
```

Si `grep` no encuentra la línea, la clave queda vacía: `fogar-gw config show` la enseña como «vacío».

#### Emparejar Home Assistant

La integración `fogar` se empareja con un código: `fogar-gw pair --type ha --name casa`. Para ese tipo el código propone `conversations:read`, `conversations:write`, `home:read`, `homeassistant:bridge` (el permiso del puente `/ws/ha`, solo para aparatos del hogar de tipo `ha`) y `home:announce` (hablar por un aparato del hogar, la acción `notify` de la integración; de los aparatos del hogar, también solo los `ha`, #471). Un aparato `ha` de la 5.1 no lo tiene y su `/ws/ha` cierra con 4011: `fogar-gw clients edit <ref> --set 'scopes:=["conversations:write","home:read","homeassistant:bridge","home:announce"]'` se lo da (con `home:announce`, para la acción `notify`). Con `fogar-gw status` o el panel ves si Home Assistant está conectado y si el túnel está sincronizado; la vista **Casa** (`/casa`, con `home:read` o `home:control`) muestra la casa por plantas y áreas con el estado de cada entidad en vivo (la integración debe reenviar la API de HA por el puente; el usuario «Fogar» de HA es administrador) y, con `home:control`, deja manejarla: encender, regular, abrir o cerrar según un catálogo cerrado de acciones. Las delicadas (abrir una cerradura o el garaje, desarmar la alarma) son solo de un dueño o administrador y piden confirmación; un miembro o un aparato del hogar solo actúa sobre lo expuesto a Assist. Para que un aparato del hogar pueda manejar la casa, dale el permiso: `fogar-gw pair --scope conversations:write --scope home:control`. Si la integración corta el túnel con su interruptor, `fogar-gw status` dice `cortado desde HA`. **Cambiar de Home Assistant es solo emparejar el nuevo:** al canjearse un código `ha`, el gateway retira el puente `ha` anterior (el `ha` con `homeassistant:bridge`; su conexión se cierra con 4200; un `ha` sin ese permiso, como la clave del agente de conversación `/v1` de la 5.1, no se toca) y el nuevo entra; `fogar-gw pair --type ha` y el panel avisan antes de a cuál sustituye. Solo hay un puente vivo por gateway.

#### Descubrimiento por mDNS

Desde la 5.2 el gateway se anuncia en la red local como `_fogar-gateway._tcp.local.` mientras está en marcha (#472), y Home Assistant lo ofrece en **Ajustes → Dispositivos y servicios → Descubiertos**: solo hay que escribir el código de `fogar-gw pair --type ha`. Se anuncia solo en las IPv4 privadas de la LAN, nunca en la tailnet ni en loopback; el TXT lleva `version`, `gateway_id` (fijo: HA lo usa para reconocer el gateway tras un reinicio o un cambio de IP), `instance_id`, `protocol` y `https`, nada secreto. `fogar-gw status` dice si está anunciado (fila `mdns`), y `fogar-gw config set MDNS_ANNOUNCE off` + reinicio lo apaga. En Docker no se anuncia salvo con `MDNS_ANNOUNCE=on` (el `docker-compose.yml` de referencia usa la red del host, así que ahí funciona). Para comprobarlo desde otro equipo de la LAN: `avahi-browse -rt _fogar-gateway._tcp` (Linux) o `dns-sd -B _fogar-gateway._tcp` (macOS). El detalle, en [`docs/client-protocol.md`](docs/client-protocol.md) §0.

#### Emparejar un cliente

En vez de crear el cliente y copiar su clave a mano, el cliente puede darse de alta solo con un código:

```bash
fogar-gw pair --type screen --name tele --agent j-assistant --allowed-agent j-assistant \
  --set tts_voice=ef_dora --set push_enabled:=false
```

1. Enseña un código de 6 cifras (`482 913`), el nombre del gateway y a qué hora caduca (10 minutos).
2. Escríbelo en la pantalla de emparejamiento del cliente. El cliente encuentra el gateway solo (en el mismo equipo o en la tailnet, por HTTPS en el 8444, 8445, 9443, 10443, 18443, 443, 8443 u 8004, o por HTTP en el 8004; lo normal es guardar la URL completa que da `fogar-gw pair` o `fogar-gw access`) y llama a `POST /pair`.
3. `fogar-gw pair` espera hasta que se use: «Cliente «tele» emparejado». Ctrl+C anula el código.

Las opciones son las de `clients add` más `--set` para cualquier otro campo (voz, turno…), y deciden cómo se comporta el cliente. `--scope` (repetible: `conversations:read`, `conversations:write`, `home:read`, `home:control` (actuar sobre la casa de Home Assistant), `tools:provide` (ofrece herramientas al agente; una pantalla lo recibe por defecto al emparejarse) o, solo con `--type ha`, `homeassistant:bridge` y `home:announce`) fija los permisos que concede el código; sin él, `conversations:write`. Un aparato del hogar nunca llega a `home:admin`. `clients add` acepta el mismo `--scope`. El cliente aporta su tipo, lo que sabe reproducir (`output_mode`) y un nombre propuesto; lo que fijes aquí manda. Con `--no-wait` (o `--json`) enseña el código y termina, para scripts.

El código es de un solo uso. Si alguien escribe 5 códigos erróneos seguidos, se anulan todos los abiertos y hay que abrir otro. `fogar-gw clients add` sigue siendo la vía manual: enseña el `token` una sola vez. A diferencia de `pair --type ha`, `clients add --type ha` no propone ningún permiso por defecto (solo `conversations:write`): un aparato `ha` creado a mano necesita `--scope homeassistant:bridge` para abrir `/ws/ha` (y `--scope home:announce` para la acción `notify`).

#### Sin el instalador

Hace falta además `git`, `curl` y [uv](https://docs.astral.sh/uv/) (`curl -LsSf https://astral.sh/uv/install.sh | sh`). `uv tool` deja `fogar-gw` en `~/.local/bin`: si no está en el PATH, ejecuta `uv tool update-shell` y reabre la terminal, porque `fogar-gw install` pone en la unidad el `fogar-gw` que encuentre en el PATH.

`V` es la última versión de [las releases](https://github.com/fogarhome/fogar-gateway/releases) sin la `v` (p. ej. `V=1.27.0` para la release `v1.27.0`). `constraints.txt` existe desde la v1.26.0 y `fogar-gw migrate`, solo desde la versión que lo incluye.

Cada release publica el wheel `fogar_gateway-<versión>-py3-none-any.whl`, que ya lleva la web compilada (instalar desde `git+` no la trae, porque se compila en la release). Con las mismas versiones que la imagen Docker: cada release publica también `constraints.txt` (exportado de `uv.lock`, sin hashes porque uv no los admite en constraints) y `-c` acepta la URL directamente.

**Con el asistente:**

```bash
V=<versión>   # la última de las releases, sin la v
uv tool install --compile-bytecode "fogar-gateway @ https://github.com/fogarhome/fogar-gateway/releases/download/v$V/fogar_gateway-$V-py3-none-any.whl" \
  -c https://github.com/fogarhome/fogar-gateway/releases/download/v$V/constraints.txt
loginctl enable-linger $USER        # puede pedir sudo según la distro
fogar-gw onboard
```

**A mano**, paso a paso:

```bash
V=<versión>   # la última de las releases, sin la v
uv tool install --compile-bytecode "fogar-gateway @ https://github.com/fogarhome/fogar-gateway/releases/download/v$V/fogar_gateway-$V-py3-none-any.whl" \
  -c https://github.com/fogarhome/fogar-gateway/releases/download/v$V/constraints.txt
fogar-gw init               # <base>, config.env con ADMIN_TOKEN aleatorio y la BD
fogar-gw config set OPENCLAW_TOKEN   # prompt oculto; ver la nota de debajo
fogar-gw config set OPENCLAW_HOST <host>   # solo si OpenClaw no está en esta máquina (y OPENCLAW_PORT, por defecto 18789)
loginctl enable-linger $USER        # puede pedir sudo según la distro
fogar-gw install            # crea el servicio de usuario y lo arranca
fogar-gw doctor             # configuración, BD, permisos, servicio y gateway
fogar-gw logs -n 20         # últimas líneas del journal (-f para seguir)
```

- **`OPENCLAW_TOKEN`** es el token del gateway de OpenClaw (el de su configuración). El gateway no lo exige: `install` y `serve` arrancan igual y solo registran un WARNING («OPENCLAW_TOKEN está vacío…»), y `config validate` y `doctor` lo marcan como aviso. Pero sin un token válido OpenClaw rechazará la conexión: `/ready` da 503 y las sesiones se cierran, porque el orquestador es la única dependencia fatal. Los secretos se piden por prompt oculto, ver `config set` en [Admin](#admin-requiere-x-admin-token). `OPENCLAW_HOST` y `OPENCLAW_PORT` se cambian con `fogar-gw config set <AJUSTE> <valor>` (solo los secretos se piden por prompt; sin valor, un ajuste normal sale con 2).
- **Conexión con OpenClaw:** ver [abajo](#conexión-con-openclaw).
- **Linger y sesión:** `systemctl --user` necesita una sesión con bus de usuario: SSH normal sí; con `su` o `sudo -iu`, no (define antes `XDG_RUNTIME_DIR=/run/user/$(id -u)`).

#### Conexión con OpenClaw

El gateway se conecta a OpenClaw como `gateway-client`/`backend` pidiendo `operator.read`, `operator.write` y `operator.admin` (ninguna función usa todavía el admin), y firma cada conexión con su **identidad de dispositivo**: una clave Ed25519 propia de la instalación, en `<base>/data/openclaw-device.json` (permisos 600; es una credencial, como `config.env`).

- **OpenClaw en esta máquina:** basta el token compartido (`OPENCLAW_TOKEN`); OpenClaw se fía de la conexión local y concede los permisos pedidos, sin emparejar.
- **OpenClaw en otra máquina** (Tailscale, LAN, o en Docker con el puerto publicado): la primera vez OpenClaw pide aprobar el gateway como dispositivo. El gateway lo dice en el log, en `fogar-gw status`/`doctor` y en `/system/state`, con el comando exacto: `openclaw devices approve <id>`, en la máquina de OpenClaw. Tras aprobarlo, el gateway recibe un **token de dispositivo**, lo guarda en ese fichero y conecta con él (aunque cambie el token compartido); si OpenClaw lo revoca, vuelve al token compartido y, si hace falta, a pedir aprobación.
- **Herramientas de los aparatos (#480):** para que el agente use las de la tele, instala a mano el plugin `fogar` en OpenClaw desde [fogarhome/fogar-openclaw](https://github.com/fogarhome/fogar-openclaw) (sigue sus instrucciones; necesita el `gatewayDeviceId` del gateway) y dale `tools:provide` a la tele; `fogar-gw status` dice «plugin Fogar v… (tv)», o «plugin no instalado». Con él instalado, las versiones nuevas se ven en `status`/`doctor` («hay plugin X.Y.Z») y se instalan con `fogar-gw plugin update` (con OpenClaw en esta máquina; si no, el comando dice cómo hacerlo allí). Protocolo: [`docs/client-protocol.md` §19](docs/client-protocol.md#19-herramientas-para-el-agente-480) y [`docs/openclaw-protocol.md`](docs/openclaw-protocol.md).
- **Por Tailscale (lo recomendado para otra máquina):** si OpenClaw se publica en la tailnet con su `tailscale serve` (`gateway.tailscale.mode: serve`), sigue escuchando solo en loopback y se llega con TLS: `OPENCLAW_HOST=<máquina>.<tailnet>.ts.net`, `OPENCLAW_PORT=443` y `OPENCLAW_TLS=true`. No abras el puerto 18789 a la red ni lo pongas detrás de otro proxy inverso: con cabeceras de proxy y sin `gateway.trustedProxies`, OpenClaw responde 403.

##### Antes de que entre una segunda persona

Fogar decide qué agentes usa cada persona y qué conversaciones ve, pero **lo que un agente puede leer de otras conversaciones lo decide OpenClaw**, y de fábrica puede leerlas y escribir en ellas, también las de otros agentes. Con más de una persona, ponlo así en OpenClaw (se aplica sin reiniciar):

```bash
openclaw config set tools.sessions.visibility self
openclaw config set tools.agentToAgent.enabled false
openclaw config set tools.elevated.enabled false
```

- **Con `agent` no basta si dos personas comparten un agente:** desde la conversación de una se leen las de la otra.
- **Nada de esto frena a un agente con terminal o con acceso a los archivos:** lee las conversaciones del disco. Quítaselo (`agents.entries.<id>.tools.deny: ["group:runtime", "group:fs"]`) o enciérralo en una caja.
- La memoria de un agente compartido es común: lo que recuerda de una persona lo puede contar a otra.

Qué se probó y con qué resultado: [`docs/openclaw-protocol.md`](docs/openclaw-protocol.md#isolation-between-agents-and-between-people-2026-12-25-server-20261218-issue-611).

> **El gateway nunca crea una BD por su cuenta.** Si no la encuentra en `<base>/data/gateway.db`
> (o en la `DATABASE_URL` configurada), se para y explica qué hacer: así no arranca vacío, sin
> clientes, por haberse equivocado de directorio. La crea `fogar-gw init` (o `fogar-gw migrate`,
> que la copia de Docker). La imagen Docker arranca con `fogar-gw serve --create-db`, así que
> `docker compose up` con un `./data` vacío funciona como siempre.

### Servicio (systemd de usuario)

Solo en Linux con systemd. `fogar-gw install` crea `~/.config/systemd/user/fogar-gateway.service` y lo arranca. Exige una config válida, la BD ya creada (`fogar-gw init` o `fogar-gw migrate`; `install` nunca la crea) y el puerto 8004 libre (para el contenedor antes). Si el servicio ya es el nuestro y está activo, reinstala, y si la unidad cambia, lo reinicia. `uninstall` y sobrescribir una unidad distinta con `install` piden confirmación (para scripts, `fogar-gw --yes …`). `install`, `start`, `stop` y `restart` solo actúan sobre la unidad de esta base: si su `FOGAR_GATEWAY_HOME` es otro (sin él, la base por defecto, `~/.fogar-gateway`), se niegan sin tocarla y dicen cuál es su base; para manejarla, `fogar-gw --home <su base> …`. Así un `restart` (o el reinicio que ofrece `config set`) con `FOGAR_GATEWAY_HOME` de prueba no reinicia producción.

- **Ejecutable:** usa el `fogar-gw` del PATH. Rechaza uno dentro de un clon o de una instalación editable, porque la unidad se rompería al moverlo: instala con `uv tool install` o pasa `--exe RUTA` (una ruta relativa se guarda absoluta, sin resolver el enlace).
- **Linger:** sin `loginctl enable-linger $USER` el servicio se para al cerrar tu sesión; `install` avisa si falta.
- **Registros:** `fogar-gw logs` lee el journal. `--level` y `--session` filtran por nivel mínimo y por sesión o cliente, tanto con `LOG_FORMAT=json` como con texto.

### Actualizar

Las migraciones de la BD se aplican solas al arrancar y no hay vuelta atrás automática de versión: copia `<base>/data/gateway.db` antes, con el servicio parado (`fogar-gw stop`). La BD va en modo WAL: con el gateway en marcha, lo último escrito puede estar aún en `gateway.db-wal`, y una copia del fichero solo no lo lleva. Después, vuelve a ejecutar el instalador: instala la última release encima, reinicia el servicio y pasa `fogar-gw doctor`, sin preguntar (`FOGAR_VERSION=X.Y.Z` para otra versión).

```bash
curl -fsSL https://github.com/fogarhome/fogar-gateway/releases/latest/download/install.sh | sh
```

**De la 3.x a la 4.0: instalación nueva.** La 4.0 empieza un esquema de base de datos nuevo (hogar, personas y dispositivos) y no convierte el de la 3.x: con una BD 3.x el gateway no arranca y lo dice. Copia la carpeta base por si acaso, desinstala (`fogar-gw uninstall --purge`), instala la 4.0 con el comando de arriba y pasa `fogar-gw onboard`, que crea la cuenta del dueño. Después, vuelve a emparejar cada aparato (los códigos de `fogar-gw pair`) y crea las cuentas del resto de la casa (`fogar-gw users add` o la web). Las conversaciones siguen en OpenClaw; el gateway empieza su índice de cero. La web ya no entra con el token: entra con tu cuenta, y por HTTP solo desde la misma máquina o la tailnet.

**Al actualizar a 5.2:** la BD gana dos tablas vacías para controlar la casa de Home Assistant (`ha_entity_policies`, los ajustes por entidad, y `home_actions`, el registro de órdenes; migración `50a0e1f00006`), que se crean solas al arrancar, y `gateway_identity` (migración `50a0e1f00007`, #472), con el identificador fijo del gateway (`gateway_id`), que se genera una sola vez al subir y que Home Assistant usa para reconocerlo por descubrimiento. Nada de lo que había en la BD cambia, pero para volver a la 5.1.x restaura la copia de `gateway.db` que hiciste antes. El puente de Home Assistant (`/ws/ha`) pide el permiso `homeassistant:bridge`: un aparato `ha` de la 5.1 no lo gana solo y su puente cerrará con 4011 hasta que se lo des (`fogar-gw clients edit <ref> --set 'scopes:=["conversations:write","home:read","homeassistant:bridge","home:announce"]'`) o emparejes uno nuevo con `fogar-gw pair --type ha` (que retira el puente `ha` anterior, no el `ha` que solo sirve de clave `/v1`; `home:announce` es para la acción `notify`: ver la nota siguiente). Para que un aparato actúe sobre la casa necesita `home:control` (ver [`docs/client-protocol.md` §17](docs/client-protocol.md#17-puente-de-home-assistant-wsha)). Los miembros que iniciaron sesión en la web con la 5.1 tienen que cerrar sesión y volver a entrar para poder controlar la casa (`home:control`).

**Tailscale HTTPS al actualizar a 5.2:** `fogar-gw access setup` ya no pone `tailscale serve` en el puerto del gateway (8004) sino fuera de él (en la 5.2.0, el 443 o el 8443; ver abajo lo que cambia en la 5.2.1). Los clientes que guardaron `https://<equipo>.ts.net:8004` ya no tienen por qué cambiar si su serve sigue ahí (5.2.1); el HTTP directo en el 8004 sigue funcionando.

**5.2.1 (serve en el 8004 y puertos de reserva):** si tu `tailscale serve` está en el 8004 y el gateway arranca, **si responde por HTTPS no hay nada que hacer**: tailscaled solo ocupa el 8004 de la IP de la tailnet y el gateway escucha en `0.0.0.0`, así que convive. Sale como una vía `tailscale_https` normal, sin `conflict` ni aviso en `status`, y `access setup` dice «Ya está». **Si no responde por HTTPS** (`status`: «no responde (tls)»; pasa si tailscaled solo coge el 8004 por IPv6), `status` lo avisa y `fogar-gw access setup` lo mueve al primer puerto libre. `conflict` queda para un serve ajeno en ese puerto o cuando no se puede comprobar que el gateway escucha (la CLI con el gateway parado: «puede impedir que el gateway arranque»). Un serve nuevo ya no va al 443 ni al 8443 (OpenClaw y la TV) sino al primer libre de 8444, 8445, 9443, 10443 y 18443; un serve que ya llevaba al gateway no se mueve.

**Hablar por los altavoces desde tu aparato (#617):** la pantalla «Casa» de la web deja escribir una frase y elegir por qué aparato de la casa suena. Lo puede hacer un dueño, un administrador de serie o quien tenga un rol con «Hablar por los altavoces»; un rol propio o un administrador ajustado no lo gana solo: hay que marcarlo (y sin él no puede tocar a quien lo tiene ni emparejar un Home Assistant que hable por los aparatos). Quien ya tenía la sesión abierta tiene que salir y volver a entrar.

**Hablar por los aparatos y aparatos conectados (5.2, #471, #473):** la acción `notify` de la integración de Home Assistant (`POST /home/devices/{id}/say`) pide el permiso `home:announce`; de los aparatos del hogar, solo lo tiene uno `ha`. Un código de `fogar-gw pair --type ha` ya lo propone; a un aparato `ha` que ya tenías dáselo con `fogar-gw clients edit <ref> --set 'scopes:=["conversations:write","home:read","homeassistant:bridge","home:announce"]'`. `GET /home/devices` dice ahora qué aparatos están conectados (`connected`) y `/events` avisa de altas, retiradas, conexiones y desconexiones a quien tiene `home:read` (ver [`docs/client-protocol.md` §18](docs/client-protocol.md#18-aparatos-quién-está-conectado-y-hablar-por-ellos-471-473)). No hay migración de BD.

**Al actualizar a 5.0:** los clientes de la 4.x (la tele, la voz de Mac y Android, la app de iPhone) dejan de conectar (cierre 4003) hasta que tengan su versión 5.0: actualiza primero los clientes, o tenlos listos. No hay que volver a emparejarlos: su token sigue valiendo.

`/v1` exige siempre Bearer: Home Assistant (o lo que entrara por loopback o por `TRUSTED_NETWORKS` sin clave) recibe 401 hasta que le das la clave de un aparato. Si ya tenía una de la 4.x, sigue valiendo; si no, créala con `fogar-gw clients add --name "Home Assistant" --type ha` y pega el `token` como API key en la integración. `TRUST_LOOPBACK`, `TRUSTED_NETWORKS`, `SHUTDOWN_DRAIN_S` y `ORCHESTRATOR_RECONNECT_MAX_DURATION` ya no se usan: si siguen en `config.env`, el gateway arranca igual, los ignora y lo avisa una vez en el log; `fogar-gw doctor` y `config validate` los nombran como aviso y `fogar-gw config unset TRUSTED_NETWORKS` (y los demás) los quita. `fogar-gw migrate --from-docker` no los copia.

**Al actualizar a 3.0:** una entrada inválida en `TRUSTED_PROXIES` (también un `/0`, que antes se aceptaba) ya no se ignora: el gateway falla cerrado y Home Assistant sin Bearer recibe 401 en `/v1`. La CLI 2.x aún no lo comprueba: antes de actualizar, revisa `TRUSTED_PROXIES` y `TRUSTED_NETWORKS` a mano en `<base>/config.env` (solo IPs o CIDRs separados por comas, sin `/0` ni `%`). Después, `fogar-gw doctor` (en una actualización nativa, el instalador lo pasa al terminar sobre la base del servicio) o `fogar-gw config validate` te dicen si queda alguna entrada mal. `ADMIN_TOKEN` necesita al menos 32 caracteres: uno más corto sigue funcionando (el gateway arranca y avisa en el log), pero `fogar-gw doctor` y `config validate` lo marcan como fallo y `config set ADMIN_TOKEN` ya no acepta uno así; cámbialo con `fogar-gw config set ADMIN_TOKEN`: `init` genera uno de 43, pero si ya tienes `config.env` no lo toca (y `config unset ADMIN_TOKEN` no se acepta). Cuentan solo caracteres ASCII imprimibles sin espacios. Los plazos y backoffs (`HANDSHAKE_TIMEOUT_S`, `TURN_TIMEOUT_S`, `IDLE_TIMEOUT_S`, `PUSH_TTS_DRAIN_TIMEOUT_S`, `TTS_AUTH_TIMEOUT_S`, `TRANSCRIBER_READY_TIMEOUT_S`, `TRANSCRIBER_RECONNECT_MAX_DURATION` y los `*_RECONNECT_*_BACKOFF`) deben ser mayores que 0, y ningún número decimal admite `inf` ni `nan`: con uno así el gateway ya no arranca (antes arrancaba inservible). Si el servicio no arranca tras actualizar, el instalador lo dice, pasa igualmente `fogar-gw doctor` y termina con error. `config validate` lo marca y se corrige con `fogar-gw config set <AJUSTE> <valor>` o `fogar-gw config unset <AJUSTE>` (vuelve al valor por defecto), que funcionan aunque la configuración no valide: solo rechazan un valor que deje inválido el propio ajuste (y `config unset ADMIN_TOKEN`). Si tras el cambio queda algún fallo, en ese u otro ajuste, lo avisan sin deshacer nada; `config validate` y `doctor` dicen si la configuración es válida. Además, un `X-Real-IP` de loopback ya solo cuenta si el peer del proxy también es loopback: un proxy en este host que llega por la IP de LAN o por el bridge de Docker (p. ej. 172.17.0.1) con `X-Real-IP: 127.0.0.1` ya no queda exento y debe usar Bearer.

A mano: instala la nueva versión sobre la anterior y reinicia (pregunta; en scripts, `fogar-gw --yes restart`).

```bash
V=<versión>   # la nueva, sin la v
uv tool install --reinstall --compile-bytecode "fogar-gateway @ https://github.com/fogarhome/fogar-gateway/releases/download/v$V/fogar_gateway-$V-py3-none-any.whl" \
  -c https://github.com/fogarhome/fogar-gateway/releases/download/v$V/constraints.txt
fogar-gw restart
fogar-gw version           # versión de la CLI y del gateway en marcha
```

### Desinstalar

```bash
fogar-gw uninstall                # quita el servicio (pregunta); no toca los datos
uv tool uninstall fogar-gateway   # quita el programa
```

Los datos (`config.env`, `data/gateway.db`) quedan en `<base>`.

Para borrarlo todo de una vez (por ejemplo, para empezar de cero con `install.sh`):

```bash
fogar-gw uninstall --purge        # servicio, <base> entero (con la BD) y el programa
```

Pide escribir la ruta de `<base>` para confirmar (`--yes` lo salta en scripts) y no tiene vuelta atrás: se pierden los clientes y sus claves, `config.env` con sus tokens y la identidad del gateway ante OpenClaw, así que habrá que emparejar los clientes otra vez. Solo borra dentro de `<base>`: se niega si no parece una instalación (sin `ADMIN_TOKEN` en `config.env` ni `data/gateway.db`), si la BD de `config.env` (`DATABASE_URL`) vive fuera o `data/` es un enlace a otro sitio, y con un gateway en marcha fuera del servicio. El servicio y el programa solo los quita si son de esa base (sin servicio instalado, solo con la base por defecto, `~/.fogar-gateway`). Si el programa no se instaló con `uv tool`, te dice cómo quitarlo. No toca uv, linger, Tailscale ni OpenClaw. En Docker: `docker compose down -v`.

### Pasar de Docker a nativo

`fogar-gw migrate --from-docker <carpeta de compose>` copia `.env` y `data/gateway.db` de una instalación Docker a `<base>` (y `data/openclaw-device.json`, la identidad ante OpenClaw, si existe: así sigue emparejado). Solo vale para una instalación Docker de la v2.0.0 o posterior: las versiones 1.x no se migran, se instala desde cero. Procedimiento, con la ventana de parada y la vuelta atrás:

1. **Misma versión a los dos lados.** Despliega la versión vN en Docker e instala la vN nativa **sin arrancarla**, con el instalador y `--no-onboard`:
   ```bash
   curl -fsSL https://github.com/fogarhome/fogar-gateway/releases/latest/download/install.sh | FOGAR_VERSION=<N> sh -s -- --no-onboard
   ```
   y **nada más** (ni `fogar-gw init`, ni `fogar-gw onboard`, ni `fogar-gw install`: `migrate` se niega si `<base>` ya tiene `config.env`, BD o restos de SQLite). El instalador acaba con «Configúralo con `fogar-gw onboard` o, si vienes de Docker, …»: tú sigues la vía de Docker, con `migrate` en el paso 3 e `install` en el 5. `<N>` es la versión de Docker sin la `v`: `fogar-gw version` da la nativa y `docker exec fogar_gateway fogar-gw version` la de Docker. El instalador ya deja linger activado.
2. **Ventana sin sesiones.** `docker exec fogar_gateway fogar-gw status` debe mostrar 0 sesiones.
3. **Parar, copiar y migrar.** `docker compose stop` (sin `down`), copia de seguridad de la BD y migra (usa un usuario que pueda leer `DIR/data` y su `gateway.lock`):
   ```bash
   cp -a <carpeta de compose>/data/gateway.db* <destino de la copia>/
   fogar-gw migrate --from-docker <carpeta de compose>
   ```
4. **Revisar la config migrada, antes de instalar.** `fogar-gw config show` y `fogar-gw doctor`: los nombres que solo resuelven en la red de Docker (nombres de servicios de compose, `host.docker.internal`) hay que cambiarlos con `fogar-gw config set <AJUSTE> <valor>` (p. ej. `fogar-gw config set OPENCLAW_HOST <host>`).
5. **Instalar el servicio:** `fogar-gw install`, que comprueba que el 8004 está libre.
   Si `GATEWAY_HOST` es una IP concreta de la LAN (de esta máquina), la CLI sondea esa IP (sin `--url` ni `FOGAR_GW_URL`) en vez de `127.0.0.1`; con un nombre, indica `--url`/`FOGAR_GW_URL`. En ese caso el uso del `ADMIN_TOKEN` por la CLI se audita con origen `lan`, no `loopback`. La comprobación de puerto libre sí mira solo `127.0.0.1`.
6. **Verificar.** `curl http://127.0.0.1:8004/ready`, una sesión de voz o texto, `/v1` con y sin clave, los mismos clientes (`fogar-gw clients list`), `fogar-gw doctor` y `fogar-gw logs -n 20`.
7. **Vuelta atrás.** `fogar-gw stop` y `systemctl --user disable fogar-gateway.service` (si no, tras un reinicio de la máquina arrancan los dos y se pelean por el 8004), y después `docker compose up -d`. Para volver a nativo: `docker compose stop` y `fogar-gw install` (con la unidad igual no la toca: la habilita y la arranca). Los cambios de clientes hechos en un lado no están en la BD del otro.
8. **Retirar el contenedor**, más tarde: `docker compose down`, sin borrar la imagen ni la carpeta.

Qué hace `migrate` (`src/fogar_gateway/cli/migrate.py`):

- Copia la BD con la API de backup de sqlite3, comprueba `integrity_check` y que los clientes coinciden; **nunca escribe el origen** (lo abre en solo lectura). Si algo falla, no queda nada a medias, salvo un corte brusco (SIGKILL, corte de luz) entre la copia de la BD y la de `config.env`: entonces borra a mano lo creado en `<base>` y repite.
- Exige la misma revisión de Alembic a los dos lados; si no, se niega y dice qué desplegar.
- Se niega si el contenedor sigue en marcha mientras el gateway de Docker tenga el candado sobre `data/gateway.lock` (por defecto sí; no con `SINGLE_PROCESS_LOCK=false`), si `<base>` ya tiene `config.env` o BD (o restos `-journal`/`-wal`/`-shm`), o si el `DATABASE_URL` del `.env` no apunta a `/app/data/gateway.db`.
- Del `.env` quita `DATABASE_URL`, `GATEWAY_UID`, `GATEWAY_GID` y `TZ` (la nativa usa la zona del host), y añade `LOG_FORMAT=json` si falta (la imagen lo fijaba). Una clave del `.env` que no sea un ajuste del gateway hace que se niegue ("La configuración migrada no es válida"): quítala antes y repite.
- Al acabar avisa (sin abortar, y en `--json` como `warnings`) de que el corte del día de las conversaciones pasa a la zona horaria del host (en Docker era la `TZ` del `.env` o Europe/Madrid), y de lo que `fogar-gw config validate` marcaría como fallo en el `config.env` migrado (p. ej. un `TRUSTED_PROXIES` con entradas no válidas, que deja `/v1` sin proxies de confianza).
- Crea `<base>` y `data/` con permisos 700 y `config.env` y la BD con 600. No migra los datos más allá de `data/gateway.db`: si montabas más cosas en el volumen, cópialas a mano.

### Desarrollo en la misma máquina que producción

Usa siempre `./.dev` como base (`--home ./.dev` o `FOGAR_GATEWAY_HOME=./.dev`): sin él, la CLI y el gateway comparten `~/.fogar-gateway`, o sea, la BD de producción. Además, `serve` usa siempre el puerto 8004 y la CLI apunta por defecto a `http://127.0.0.1:8004`: en la misma máquina el gateway de desarrollo choca con el de producción, o `clients list` acaba hablando con producción. Por eso el ejemplo de abajo usa el puerto 8014 (el 8005 es el `TTS_WS_URL` por defecto de fogar-speaker) con `uvicorn` y apunta la CLI con `FOGAR_GW_URL` (o `--url`).

```bash
git clone https://github.com/fogarhome/fogar-gateway && cd fogar-gateway
uv sync --extra dev   # crea .venv desde uv.lock (o `pip install -e .[dev]`, sin versiones fijadas)
source .venv/bin/activate   # sin esto (o `uv run fogar-gw …`), `fogar-gw` es el de producción
export FOGAR_GATEWAY_HOME=./.dev FOGAR_GW_URL=http://127.0.0.1:8014
fogar-gw init                # una vez
uvicorn fogar_gateway.main:app --port 8014 --reload   # `fogar-gw serve` fija el 8004
fogar-gw clients list        # habla con el 8014
```

### Docker (alternativa)

```bash
docker compose up
```

> El contenedor corre como no-root. Antes del primer `docker compose up`
> define `GATEWAY_UID`/`GATEWAY_GID` en `.env` con el dueño de `./data`
> (`echo "GATEWAY_UID=$(id -u)" >> .env && echo "GATEWAY_GID=$(id -g)" >> .env`).
> Si `./data` viene de un despliegue anterior como root: `sudo chown -R "$(id -u):$(id -g)" data`.
> El contenedor no ve la zona horaria del host: la fija `TZ` (por defecto `Europe/Madrid`; otra con
> `TZ=America/Bogota` en el `.env`). De ella depende el corte del día de las conversaciones
> (`CONVERSATION_DAY_START_HOUR`) mientras el hogar no tenga su propia zona; sin `TZ` sería UTC.
> Detalles en `docker-compose.yml`. Para pasar a nativo, ver [Pasar de Docker a nativo](#pasar-de-docker-a-nativo).

---

## Configuración

Variables de entorno o, si no, de `<base>/config.env` (instalación nativa). En Docker van en el `.env` junto a `docker-compose.yml`, que las pasa como variables. Formato `host:port` sin protocolo para todos los URLs. Esta tabla es un resumen: la referencia completa, con todos los plazos y sus defaults, es [`.env.sample`](.env.sample).

| Variable | Default | Descripción |
|----------|---------|-------------|
| `DATABASE_URL` | `sqlite:///data/gateway.db` | Base de datos SQLite local (identidad y configuración de clientes). Una ruta relativa cuelga de `<base>` |
| `GATEWAY_HOST` | `0.0.0.0` | Host de escucha de `fogar-gw serve` (`127.0.0.1` detrás de un proxy en el mismo host) |
| `GATEWAY_NAME` | — | Nombre con el que se presenta a los clientes al emparejarse (`gateway.name` de `POST /pair`; no se publica en `/.well-known/fogar-gateway`). Vacío = nombre del equipo; en Docker conviene fijarlo |
| `PUBLIC_URLS` | — | URLs `https://` propias por las que se llega al gateway (CSV, sin ruta, parámetros ni usuario), p. ej. `https://fogar.example.com`. Vacío = ninguna |
| `MDNS_ANNOUNCE` | `auto` | Anuncio mDNS en la LAN (`_fogar-gateway._tcp.local.`) para que Home Assistant descubra el gateway (#472): `auto` sí salvo en Docker, `on` también en Docker (con `network_mode: host`), `off` nunca (p. ej. una VPS con red privada). Ver [Descubrimiento por mDNS](#descubrimiento-por-mdns) |
| `TRANSCRIBER_WS_URL` | `localhost:9000` | fogar-transcriber |
| `TRANSCRIBER_PARTIALS` | `true` | Live captions: fogar-transcriber streams partial transcripts (`transcription_partial`) while speech is in progress. `false` asks it for no live guesses: clients get the confirmed text per chunk (after a pause or the 20 s cut, still as `transcription_partial`) and the final at the end of the utterance; the silence warning waits 25 s. ElevenLabs ignores it. `fogar-gw configure` → Voice asks it when the STT is Fogar Transcriber |
| `TTS_WS_URL` | `localhost:8005` | fogar-speaker |
| `TTS_TOKEN` | — | Token de auth para fogar-speaker; vacío si el TTS no exige clave |
| `OPENCLAW_HOST` | `127.0.0.1` | Host de OpenClaw |
| `OPENCLAW_PORT` | `18789` | Puerto de OpenClaw |
| `OPENCLAW_TLS` | `false` | `true` = conecta por `wss://` (OpenClaw de otra máquina tras TLS, p. ej. Tailscale) |
| `OPENCLAW_TOKEN` | — | Token de OpenClaw. Sin él el gateway arranca con un aviso, pero OpenClaw rechaza la conexión (`/ready` 503) |
| `OPENCLAW_BIN` | — | Ruta absoluta del comando de OpenClaw con el que el gateway instala el plugin Fogar (`fogar-gw plugin update`). Vacío = `openclaw` del `PATH` o, si no está (el servicio systemd no suele tenerlo), `node ~/.openclaw/git-install/openclaw-launcher.mjs`. Solo cuenta con OpenClaw en esta máquina (`OPENCLAW_HOST` loopback) |
| `ADMIN_TOKEN` | — | Token de la máquina (`X-Admin-Token`, puede todo: la CLI y la recuperación); la web ya no lo usa, entra con usuario y contraseña. Vacío lo deshabilita. Al menos 32 caracteres (uno más corto arranca con un aviso, pero `doctor` lo marca como fallo) |
| `DEFAULT_AGENT` | — | Agente por defecto de la instalación (#245): en la cascada, después del `default_agent` del cliente y antes del de OpenClaw; también el de una conversación nueva. Vacío = el de OpenClaw. Si no está en OpenClaw, avisa al conectar. Es un id de agente de OpenClaw (letras, cifras, `_` y `-`, hasta 64, empezando por letra o cifra), la misma regla que `default_agent` y `allowed_agents` de un cliente. Sin distinguir mayúsculas: se usa en minúsculas, como en OpenClaw (`Main` es `main`); `/home/devices` guarda y devuelve también en minúsculas `default_agent` y `allowed_agents` |
| `CONVERSATION_DAY_START_HOUR` | `5` | Hora (0–23) a la que empieza el día de las conversaciones por defecto, en la zona horaria del hogar (`PATCH /home {"timezone"}`). Sin zona elegida, la hora local del servidor; en Docker es la de `TZ` (ver [Docker](#docker-alternativa)) |
| `ORCHESTRATOR_RECONNECT_INITIAL_BACKOFF` | `1.0` | Backoff inicial en reconexión del orquestador (s) |
| `ORCHESTRATOR_RECONNECT_MAX_BACKOFF` | `60.0` | Backoff máximo en reconexión del orquestador (s) (el gateway reintenta sin parar, sin tope de duración) |
| `SINGLE_PROCESS_LOCK` | `true` | `flock` sobre `gateway.lock` junto a la BD: un segundo proceso (p. ej. `--workers 2`) no arranca. Multi-worker no está soportado |
| `SESSION_REVALIDATE_INTERVAL_S` | `10.0` | Cada sesión WS se revalida contra la BD; cliente borrado/desactivado/clave rotada → cierre 4200 (`credential revoked`); agente de la sesión quitado de su `allowed_agents` → cierre 4020 (`agent not permitted`, la clave sigue valiendo). Ver [códigos de cierre](docs/client-protocol.md#códigos-de-cierre) |
| `TRANSCRIBER_RECONNECT_INITIAL_BACKOFF` | `1.0` | Backoff inicial en reconexión del transcriptor (s) |
| `TRANSCRIBER_RECONNECT_MAX_BACKOFF` | `60.0` | Backoff máximo en reconexión del transcriptor (s) |
| `TRANSCRIBER_RECONNECT_MAX_DURATION` | `300.0` | Tiempo hasta DEGRADED del transcriptor (s) |
| `TTS_RECONNECT_INITIAL_BACKOFF` | `1.0` | Backoff inicial del breaker de TTS (s) |
| `TTS_RECONNECT_MAX_BACKOFF` | `60.0` | Backoff máximo del breaker de TTS (s) — sin estado DEGRADED, cada turno elegible reintenta |

### Proveedores de voz (STT/TTS)

El STT y el TTS pasan por una capa de proveedores (`src/fogar_gateway/services/speech/`). Los clientes no notan la diferencia: mismos formatos de audio y mismos mensajes.

| Variable | Default | Descripción |
|----------|---------|-------------|
| `STT_PROVIDER` | `fogar` | `fogar` (fogar-transcriber), `elevenlabs` (Scribe v2 Realtime) u `off` (sin transcripción: el audio de los clientes se descarta y solo entra texto) |
| `TTS_PROVIDER` | `fogar` | `fogar` (fogar-speaker), `elevenlabs` (stream-input, `eleven_flash_v2_5`) u `off` (sin respuestas en audio: solo en texto) |
| `ELEVENLABS_API_KEY` | — | Obligatoria si algún proveedor es `elevenlabs` (permisos Text to Speech y Speech to Text) |
| `ELEVENLABS_TTS_DEFAULT_VOICE` | `gc61tTk93h3LBXPxew2V` | Voz por defecto; las voces de clientes que no son de ElevenLabs (p. ej. `af_heart`) caen en ella o se traducen con `TTS_VOICE_MAP` |
| `STT_AUDIO_GATE` | `energy` | Puerta de energía del STT de ElevenLabs (solo se envía audio mientras se habla); `off` la quita. fogar no la usa. `auto` (4.x) ya no existe: se toma como `energy` con un aviso |
| `STT_GATE_RMS_DBFS` | `-45` | Umbral de la puerta de energía |

`ELEVENLABS_BASE_URL` y `ELEVENLABS_TTS_MODEL` están en `.env.sample`; el resto de ajustes de ElevenLabs son constantes del adaptador (`src/fogar_gateway/services/speech/elevenlabs/`). El proveedor se elige con `STT_PROVIDER`/`TTS_PROVIDER` al arrancar; cambiarlo exige reiniciar. Con el plan Creator, ElevenLabs conserva el audio y las transcripciones (la retención cero es solo enterprise).

`silence_timeout_s` (umbral del aviso de silencio, que nunca cierra la sesión) es un campo de configuración **por cliente** en la base de datos, no una variable de entorno global — ver `ClientRecord` en `src/fogar_gateway/db/models.py`.

---

## Desarrollo y tests

### Dependencias

`pyproject.toml` declara los rangos y **`uv.lock` fija las versiones exactas**, con hashes: el CI (`uv sync --locked`), la imagen Docker (`uv export` + `pip install --require-hashes`) y Dependabot (ecosistema `uv`) parten de él. Al cambiar una dependencia en `pyproject.toml`, ejecuta `uv lock` y commitea los dos ficheros; el CI falla si `uv.lock` no corresponde a `pyproject.toml`.

```bash
uv sync --extra dev    # entorno de desarrollo desde uv.lock
uv lock --upgrade      # sube todo dentro de los rangos (Dependabot lo hace por paquete)
```

### Tests

```bash
# Tests (pytest.ini excluye por defecto los marcadores e2e_real y live)
PYTHONPATH=. pytest

# Test específico
PYTHONPATH=. pytest tests/integration/test_rest_health.py

# Lint
ruff check src/ tests/
```

---

## Smoke-test E2E real (contra OpenClaw de producción)

`tests/e2e/` valida el pipeline completo contra el OpenClaw **real** de este mismo
servidor: turno de texto, cancelación, sesiones concurrentes y uso de tools. Nunca
corre automáticamente — ni en la CI normal, ni con un `pytest` a secas (marker
`e2e_real`, deseleccionado por defecto en `pytest.ini`).

Solo se dispara manualmente vía el workflow `E2E Real Smoke Test`
(`workflow_dispatch`), gated por un GitHub Environment con aprobación requerida.
Antes de poder usarlo hace falta configurar, una sola vez, lo siguiente
(fuera de este repo):

1. **Agente de test dedicado en OpenClaw** — con personalidad/memoria aislada de
   los agentes de producción, y alguna tool/skill simple y determinista habilitada
   (para `test_tool_use.py`). Nunca se testea contra un agente real.
2. **Runner self-hosted dedicado**, separado del runner `mi-servidor` existente
   (que sirve a otro repo). Registrar una segunda instancia de
   [`actions-runner`](https://github.com/actions/runner) en este servidor, con
   label `fogar-e2e`, contra este repo.
3. **GitHub Environment `e2e-real-production`** (Settings → Environments):
   - *Required reviewers*: el usuario propietario del repo, explícitamente.
   - *Deployment branches*: restringido a `main`.
   - *Environment variable* `E2E_TEST_AGENT`: nombre del agente de test del punto 1.

Ejecución manual local (sin pasar por GitHub Actions), útil para validar cambios
en la suite antes de fiarse del workflow:

```bash
set -a; . ./.env; set +a      # o el fichero donde tengas ADMIN_TOKEN y OPENCLAW_TOKEN
PYTHONPATH=. E2E_TEST_AGENT=<agente-de-test> pytest tests/e2e -m e2e_real -v
```

`OPENCLAW_TOKEN` y `ADMIN_TOKEN` nunca se guardan en GitHub: el proceso de test los
lee de sus variables de entorno. La suite no lee ningún `.env` ni `config.env` por su
cuenta (`tests/conftest.py` fija una base temporal), por eso hay que exportarlos.

**Nota para el workflow de GitHub Actions:** el checkout que hace `actions/checkout`
en el runner es limpio y **no incluye `.env`** (está en `.gitignore`). Por eso, para
la ruta de CI, `ADMIN_TOKEN` y `OPENCLAW_TOKEN` deben estar exportados como
variables de entorno reales en el propio proceso del runner self-hosted (p. ej.
vía `Environment=` en su unidad systemd) — no en un `.env` dentro del checkout ni
en GitHub Secrets. El job incluye un paso de verificación previo al de tests que
falla explícitamente (`exit 1`) si alguna de las dos falta, para que un runner mal
configurado rompa de forma visible en lugar de pasar en silencio sin cobertura
real.

---

## Arquitectura interna

El gateway instancia un `FogarBridge` por cada sesión WebSocket. Los tres servicios downstream (OpenClaw, Transcriber, TTS) tienen reconexión automática con backoff exponencial, unificada en `services/reconnection.py` (estados compartidos CONNECTED / RECONNECTING / DEGRADED). OpenClaw y los proveedores de voz son singletons de proceso; con el proveedor `fogar`, cada sesión de audio abre su propio `ReconnectingTranscriberClient` y cada turno su propio `TTSClient`.

```
src/fogar_gateway/
├── paths.py                 directorio base, config.env y ruta de la BD (compartido con la CLI)
├── access.py                vías para llegar al gateway: LAN, Tailscale, PUBLIC_URLS; verificación y recomendada
├── alembic.ini, migrations/ migraciones de Alembic, dentro del paquete instalado
├── web/                     el panel compilado (lo mete el build en el wheel; no está en git)
├── api/
│   ├── routes.py            WebSocket /ws/stream — handshake, ready, ciclo de vida del bridge
│   ├── ha_routes.py         WebSocket /ws/ha — puente de Home Assistant y su túnel
│   ├── ha_home_routes.py    /home/ha — la casa de Home Assistant en solo lectura (+ SSE)
│   ├── ha_control_routes.py /home/ha — actuar sobre la casa: acciones, controles, ajustes por entidad y registro
│   ├── ha_rules_routes.py   /home/ha/rules — qué no puede tocar cada persona o cada rol
│   ├── tools_routes.py      /tools — las herramientas que un aparato ofrece al agente, y su registro de llamadas
│   ├── pairing_routes.py    /.well-known/fogar-gateway, POST /pair y /home/pairing
│   ├── home_routes.py       /home — el hogar, sus personas y sus aparatos
│   ├── system_routes.py     /system — sesiones, servicios, voz, vías de acceso y estado en vivo (SSE)
│   ├── conversation_routes.py /conversations — lista, mensajes (chat.history) y alta del panel
│   ├── link_routes.py       /links/preview — tarjeta de PR e issues públicas de GitHub para el chat
│   ├── openai_routes.py     /v1/models, /v1/chat/completions
│   ├── web_routes.py        el panel en / (caché, CSP y vuelta a index.html)
│   ├── health_routes.py     /healthz, /ready
│   └── deps.py              quién llama y require_scope (permisos por aparato)
├── core/
│   ├── config.py            Settings (pydantic-settings, <base>/config.env)
│   ├── agent_policy.py      resolve_agent() — cascada y política de agentes
│   ├── network.py           resolve_client_ip() — la IP real tras un proxy, para los logs
│   ├── startup_checks.py    lock de proceso único y comprobaciones de arranque
│   ├── logging.py           formatos de log y fingerprint_key()
│   └── session_key.py       make_session_key() — la clave de antes de M19 (`agent:{agente}:{client.id}`)
├── db/
│   ├── models.py            ClientRecord (identidad y config por cliente), ConversationRecord (índice de conversaciones)
│   └── database.py          get_engine() / run_migrations() / get_db_session()
├── cli/                     fogar-gw — init, serve, menú, onboard (el asistente; verify.py comprueba cada
│                            proveedor contra el servicio real), configure (sus pasos, por partes),
│                            access, token, pair, clients, doctor, config,
│                            status, version, servicio systemd (install/start/stop/restart), logs y migrate
└── services/
    ├── bridge.py            FogarBridge — coordinador de sesión WS
    ├── channel.py           ConversationChannel / ChannelHub — el canal de cada conversación: dueño de sus
    │                        runs en OpenClaw, reparte cada turno a todas las sesiones adjuntas
    ├── turns.py             TurnController — la parte de una sesión en el canal: sus pares de turno, su TTS
    ├── conversations.py     conversaciones: reglas del día, tabla, índice
    ├── pairing.py           PairingStore — códigos de emparejamiento en memoria
    ├── tools/               herramientas de los aparatos para el agente (#480): catálogo, permisos, llamadas, registro y enlace con el plugin Fogar
    ├── mdns.py              MdnsAnnouncer — anuncio _fogar-gateway._tcp en la LAN para Home Assistant (#472)
    ├── db_client.py         DbClient — lee ClientRecord de SQLite local (sin caché)
    ├── outbound.py          QueuedSender — salida serializada hacia cada cliente
    ├── pacing.py            AudioPacer — el audio TTS a 1× con un pequeño adelanto
    ├── reconnection.py      ConnectionState / ServiceStatus / to_wire_state() — compartido por los 3 wrappers
    ├── teardown.py          Teardown — cierre ordenado sin perder errores ni cancelaciones
    ├── transcriber_client.py       WebSocket → fogar-transcriber, protocolo puro (sin reconexión)
    ├── transcriber_reconnecting.py ReconnectingTranscriberClient — uno por sesión de audio, backoff en background
    ├── tts_client.py                WebSocket → fogar-speaker, protocolo puro, creado por turno
    ├── tts_reconnecting.py          ReconnectingTTSClient — singleton, backoff perezoso por turno
    ├── orchestration.py     OrchestratorError (códigos estables)
    ├── pipeline_tracker.py  PipelineTracker — latencias por turno
    ├── session_registry.py  SessionRegistry — observabilidad de sesiones
    ├── speech/              Proveedores STT/TTS: ports.py, factory.py, fogar.py, elevenlabs/, off.py (voz desactivada)
    └── openclaw/
        ├── client.py        OpenClawClient — WebSocket v4, multiplexado; auth y emparejamiento
        ├── device.py        identidad de dispositivo (Ed25519, firma v3) y token de dispositivo
        ├── reconnecting.py  ReconnectingOpenClawClient — backoff + DEGRADED
        ├── dispatcher.py    FrameDispatcher — enruta frames a turn/client registry
        ├── registry.py      TurnRegistry + ClientRegistry (sesiones vivas por cliente: revocación, la sesión del dispositivo de avisos, broadcast_status)
        └── models.py        GatewayInfo, OrchestratorAccess (permisos y emparejamiento)
```

En la raíz del repo, `install.sh` es el instalador nativo (se publica como asset de cada release; el job `installer-smoke` del CI lo prueba).

## Licencia

MIT. Ver [LICENSE](LICENSE).
