# Protocolo de cliente — fogar-gateway

Guía completa para implementar clientes que se conecten a fogar-gateway: cómo encontrarlo y darse de alta, con qué credencial y permisos, y las tres formas de hablar con Fogar.

## La 5.0 de un vistazo

**Una credencial por aparato.** Un aparato se da de alta emparejándose con un código (del hogar: la tele, un altavoz, Home Assistant) o iniciando sesión con la cuenta de una persona (personal: la web, una app). Recibe un **`token`** una sola vez y lo usa siempre igual: como `token` en el handshake de un WebSocket y como `Authorization: Bearer` en HTTP (§0).

**Permisos (scopes).** El aparato los pide al darse de alta y se le concede lo pedido ∩ su tope (§0, «Permisos»): `conversations:read`, `conversations:write`, `home:read`, `home:control`, `home:admin`, `tools:provide` (ofrecer herramientas al agente, §19), `home:announce` (hablar por un aparato, §18) y, solo para un aparato del hogar de tipo `ha`, `homeassistant:bridge` (el puente de §17). La visibilidad no cambia con ellos: un aparato del hogar ve las conversaciones del hogar; uno personal, además las de su persona.

**Tres puertas, un canal, un vocabulario.** Las tres son suscriptores del mismo canal de cada conversación (§14) y hablan el mismo JSON (`message`, `turn_start`, `token`, `tool_call`, `turn_progress`, `error`, `turn_end`):

| Puerta | Para qué | Dónde |
|---|---|---|
| WebSocket `/ws/stream` | Voz continua y manos libres (también texto) | §1–§15 |
| HTTP + SSE: `GET /events` y `POST /conversations/{id}/messages` | Chatear sin una conexión abierta entre mensajes; dictado (`/speech/dictation`) y voz por `/events` | §16 |
| `/v1` (compatible con OpenAI) | Pregunta y respuesta en una llamada (Home Assistant, scripts) | [README](../README.md#openai-compatible-v1-la-puerta-estándar): siempre con Bearer y `conversations:write`, conversación con `X-Fogar-Conversation` |

**La API por competencias** (la tabla completa, en el [README](../README.md)): `/auth` (yo y mis aparatos), `/conversations` (las conversaciones que puedo ver), `/events` (lo que pasa en ellas), `/home` (el hogar, sus personas, aparatos y emparejamientos), `/system` (estado, sesiones, servicios). `/admin` ya no existe.

### Qué cambia para un cliente de la 4.x

1. **Handshake:** `"protocol": 5` (si no, 4003) y la credencial en **`token`** (antes `client_key`).
2. **`/pair` y `/auth/login`** devuelven `token` y `scopes`; pide tus `scopes` al darte de alta. Un login que no pide nada solo puede conversar: para administrar, pide `home:admin` (se recorta al rol).
3. **Cierres nuevos:** 4011 (falta `conversations:write`) y 4901 (dictado sin STT, frase sin su final o un dictado nuevo del mismo aparato). 4102 se retiró: una conversación puede estar abierta en varios aparatos a la vez (§14).
4. **Mensajes de C3:** un `send` durante un turno ya no lo corta (espera en la cola; `message` `pending`); `interrupt` para enviar ahora, `withdraw` para quitar un pendiente (§4). Hablar no corta nada (§7).
5. **HTTP:** `/admin/*` pasa a `/home`, `/system` y `/conversations` (README, «Hogar, sistema y conversaciones»); el Bearer de un aparato del hogar también vale, con su permiso.
6. **`/v1`:** siempre con Bearer; ninguna IP exime.

---

## Versión del protocolo y extensión

Este documento describe la **versión 5** del protocolo. El cliente la declara en el handshake (`protocol`, §1) y el gateway la confirma en `ready` (`protocol`, §2). Un handshake sin `protocol`, o con otra versión, se cierra con **4003** antes de validar el resto del handshake y la credencial (solo ganan los cierres previos: 4001 frame binario, 4002 demasiado grande, 4900 timeout, 4000 JSON que no es un objeto); el 4003 no se reintenta solo: hay que actualizar el cliente.

Reglas para que el protocolo crezca sin romper a nadie:

- Un cliente **ignora** los campos y los tipos de mensaje que no conoce.
- El gateway **ignora** los campos del handshake que no conoce.
- Lo nuevo se **añade** sin romper lo existente.
- La versión mayor **solo sube** si se quita algo o cambia lo que algo hace.

---

## Índice

0. [Descubrir el gateway y emparejarse (o iniciar sesión)](#0-descubrir-el-gateway-y-emparejarse)
1. [Conexión y handshake](#1-conexión-y-handshake)
2. [Mensaje ready](#2-mensaje-ready)
3. [Enviar audio de micrófono](#3-enviar-audio-de-micrófono)
4. [Enviar texto](#4-enviar-texto)
5. [Recibir tokens de texto](#5-recibir-tokens-de-texto)
6. [Recibir audio TTS](#6-recibir-audio-tts)
7. [Hablar encima e interrupciones](#7-hablar-encima-e-interrupciones)
8. [Estado de servicios](#8-estado-de-servicios)
9. [Mensajes de error](#9-mensajes-de-error)
10. [Turns iniciados por el agente (push)](#10-turns-iniciados-por-el-agente-push)
11. [Modos de operación](#11-modos-de-operación)
12. [Referencia completa de mensajes](#12-referencia-completa-de-mensajes)
13. [Timeouts y cierre de sesión](#13-timeouts-y-cierre-de-sesión)
14. [Conversaciones](#14-conversaciones)
15. [Diagnóstico del pipeline (`pipeline_event`)](#15-diagnóstico-del-pipeline-pipeline_event)
16. [Chat por HTTP: `/events` y mensajes (5.0)](#16-chat-por-http-events-y-mensajes-50)
17. [Puente de Home Assistant (`/ws/ha`)](#17-puente-de-home-assistant-wsha)
18. [Aparatos: quién está conectado y hablar por ellos](#18-aparatos-quién-está-conectado-y-hablar-por-ellos-471-473)
19. [Herramientas para el agente](#19-herramientas-para-el-agente-480)
20. [Approvals in the chat](#20-approvals-in-the-chat)
21. [Timers, reminders and notices](#21-timers-reminders-and-notices)

---

## 0. Descubrir el gateway y emparejarse

Antes de la sesión, tu cliente necesita dos cosas: **dónde está el gateway** y **su `token`**. Las dos pueden venir de la configuración (un administrador creó el cliente con `fogar-gw clients add` y te pasó la clave), pero lo cómodo es que el cliente las consiga solo. Esta sección es lo que tiene que implementar.

**Dos clases de cliente (4.0).** Un aparato **del hogar**, de uso compartido (una tele, un altavoz), **se empareja** con un código: no se sabe quién habla y lo que se dice es del hogar. Un aparato **personal** (una app en el móvil de alguien, su Mac) **inicia sesión** con la cuenta de su persona: lo que se dice es privado de ella y ve también las conversaciones del hogar. Elige una de las dos; un aparato no cambia de clase (para pasar de una a otra, retira la clave y haz lo otro).

### Encontrar el gateway

Un gateway se identifica en un endpoint público, sin autenticación:

```http
GET http://<host>:8004/.well-known/fogar-gateway
```

```json
{"service": "fogar-gateway", "version": "5.2.0", "gateway_id": "0b6f3e52-1c4d-4f7a-9a2e-5d8c7b6a4f31", "instance_id": "3f9a1c2e7b5d4a60"}
```

Es un Fogar si responde 200 con `"service": "fogar-gateway"`. No basta con `/healthz`: su `{"status": "ok"}` lo devolvería cualquier servicio. El endpoint no dice el nombre del gateway (privacidad): ese nombre llega al canjear un código en `/pair`, en `gateway.name`, y es el que enseñar al usuario. Ninguno de los dos identificadores es secreto:

- `gateway_id` (5.2, #472) es **fijo**: un UUID que el gateway genera una vez y guarda en su base de datos. No cambia al reiniciar ni si cambia la IP; solo es otro en una instalación nueva (otra BD). Es el identificador permanente del gateway: el que guardar junto a la dirección y el que Home Assistant usa de `unique_id`. Trátalo como texto opaco. Un gateway anterior a la 5.2 no lo trae.
- `instance_id` cambia en cada arranque del proceso («este arranque») y sirve para comprobar que una dirección llega a este gateway en marcha (`fogar-gw access`, el TXT del anuncio mDNS).

Una dirección es `host` o `host:puerto` (puerto 8004 por defecto), sin protocolo. En la LAN se habla en claro (`http://`, `ws://`); detrás de un proxy con TLS, `https://` y `wss://`. En la tailnet, un gateway puede servirse por HTTPS (cuando su dueño ha ejecutado `fogar-gw access setup`) en el puerto que diga la dirección: desde la 5.2.1 `access setup` usa el primer libre de 8444, 8445, 9443, 10443 y 18443 (`https://<equipo>.ts.net:8444/`); antes (5.2.0) el 443 (sin puerto, `https://<equipo>.ts.net/`) o el 8443, y puede haber uno ya en el 443, el 8443 o el 8004 (los de la 5.1). **Lo normal es guardar la URL completa que da `fogar-gw pair` o `fogar-gw access`**, no adivinar el puerto. Un serve en el 8004 convive con el gateway si responde por HTTPS (tailscaled solo ocupa la IP de la tailnet, 5.2.1); si no responde (error TLS), `fogar-gw access setup` lo mueve. El `http://` del 8004 sigue valiendo por la LAN. Prueba `https://` primero y, si no hay respuesta, `http://`; con HTTPS usa `wss://` para el WebSocket. Es TLS normal, con un certificado válido de Tailscale para `*.ts.net`.

Si ya estás emparejado, usa la dirección que guardaste junto a la clave: la clave solo vale en el gateway que la emitió. Si no, busca en este orden y quédate con el primero que responda, con un plazo corto por intento (1–2 s):

1. **La dirección configurada**, si el usuario puso una.
2. **El mismo equipo:** `127.0.0.1:8004`. Vale igual para el gateway nativo y para Docker con el puerto publicado. Si tu cliente admite otro puerto por configuración, úsalo; no barras puertos. Un gateway que escucha solo en una IP de la LAN (`GATEWAY_HOST`) no responde aquí: ese caso cae en el paso 4.
3. **La tailnet, si hay Tailscale:** `tailscale status --json` lista los equipos (`Peer[*]`, con `Online`, `DNSName` y `TailscaleIPs`). Pregunta a cada equipo en línea, por su `DNSName` sin el punto final, probando `https://<DNSName>/.well-known/fogar-gateway` en este orden de puertos: 8444, 8445, 9443, 10443, 18443, 443 (sin puerto), 8443 y 8004, y después `http://<DNSName>:8004/…`, en paralelo y con un plazo total de unos 3 s. Si `tailscale` no está o no tiene sesión, salta este paso. Si responde más de uno, deja elegir al usuario por su `DNSName` (o la IP), que es lo que el discovery devuelve: el endpoint no trae nombre (ver arriba).
4. **Si no aparece ninguno,** pide la dirección a mano y compruébala igual, con `/.well-known/fogar-gateway`.

No escanees redes ni rangos de IP.

### Anuncio mDNS (zeroconf, 5.2)

Desde la 5.2 (#472) el gateway se anuncia en la red local por mDNS/DNS-SD mientras está en marcha, y se retira al parar (despedida con TTL 0). Es lo que usa Home Assistant para ofrecer «Fogar» en «Descubiertos» sin escribir la dirección. Un cliente que sepa hablar mDNS puede buscarlo antes del paso 4, pero lo descubierto se comprueba igual con `/.well-known/fogar-gateway` (su `gateway_id` y su `instance_id` deben coincidir con los del TXT).

| Campo | Valor |
|---|---|
| Tipo de servicio | `_fogar-gateway._tcp.local.` |
| Nombre de la instancia | `Fogar Gateway (<equipo>)`; si el gateway no escucha en el 8004, `Fogar Gateway (<equipo>, <puerto>)`. Si otro gateway de la red ya lo usa, zeroconf lo renombra (`…-2`). Es para enseñarlo, no para identificar: usa `gateway_id` |
| Host (SRV) | `fogar-<equipo>.local.` (no el nombre del equipo: ese ya lo anuncia el sistema con otras direcciones) |
| Direcciones (A) | Solo IPv4 privadas (10/8, 172.16/12, 192.168/16) de interfaces físicas; la de la ruta por defecto primero. Nunca loopback, enlace local, la tailnet (100.64.0.0/10) ni redes virtuales (Docker, libvirt, VPN). Si el gateway escucha en una IP concreta (`GATEWAY_HOST`), solo esa; si solo escucha en loopback o en la tailnet, no se anuncia |
| Puerto (SRV) | El puerto en el que escucha de verdad (8004 con `fogar-gw serve`) |

El TXT lleva cinco claves, todas texto y ninguna secreta (tampoco el nombre del gateway, como en `/.well-known`):

| Clave | Ejemplo | Qué es |
|---|---|---|
| `version` | `5.2.0` | Versión del gateway, la de `/.well-known` |
| `gateway_id` | `0b6f3e52-1c4d-4f7a-9a2e-5d8c7b6a4f31` | El de `/.well-known` (desde la 5.2): **fijo**, el mismo tras reiniciar o cambiar de IP. Es el identificador permanente del gateway: el `unique_id` de la entrada en Home Assistant |
| `instance_id` | `3f9a1c2e7b5d4a60` | La de `/.well-known`: cambia en cada arranque del proceso («este arranque»). Sirve para comprobar que la dirección anunciada llega a este proceso, **no** como identificador: tras un reinicio es otro |
| `protocol` | `5` | Versión del protocolo WebSocket (§«Versión del protocolo»): la que hay que declarar en el handshake de `/ws/stream` y `/ws/ha` |
| `https` | `0` | `1` si la dirección y el puerto anunciados hablan TLS (`https://`, `wss://`); `0` si son en claro. En la LAN es `0`: el HTTPS de la tailnet (`fogar-gw access setup`) no está en esas direcciones |

Un cliente ignora las claves del TXT que no conozca (el TXT puede crecer como el resto del protocolo). La dirección que se guarda es `http://<dirección>:<puerto>` (o `https://` con `https=1`).

Cuándo se anuncia lo decide `MDNS_ANNOUNCE`: `auto` (por defecto) anuncia salvo en Docker, `on` también en Docker (con `network_mode: host`) y `off` nunca. Una VPS sin red privada no tiene direcciones que anunciar. Las direcciones se leen al arrancar: si cambia la IP de la LAN, el anuncio cambia al reiniciar el gateway. El estado está en `GET /system/state` (`mdns`: `state` = `announced`, `starting`, `off`, `docker`, `no_lan` o `failed`, con `name`, `addresses`, `port`, `https` y `error`, el tipo del fallo) y en `fogar-gw status`. Si zeroconf falla (sin multicast, sin interfaces), el gateway arranca igual: queda `failed` y un aviso en el log.

**Home Assistant.** La integración lo declara en su `manifest.json`:

```json
"zeroconf": ["_fogar-gateway._tcp.local."]
```

y en `async_step_zeroconf` construye la URL con `host`, `port` y `properties["https"]`, comprueba `/.well-known/fogar-gateway` (su `gateway_id` debe ser el del TXT) y usa `properties["gateway_id"]` como `unique_id`: `await self.async_set_unique_id(gateway_id)` y `self._abort_if_unique_id_configured(updates={CONF_URL: url})`. Así, tras reiniciar el gateway no vuelve a ofrecerlo, conserva el «Ignorar» del usuario y, si cambió la IP, corrige la URL de la entrada que ya tenía. El flujo manual (URL escrita a mano) toma el mismo `unique_id` de `/.well-known`, así que un gateway añadido a mano tampoco se ofrece después por descubrimiento. Si el TXT no trae `gateway_id` (un gateway anterior a la 5.2), no hay identificador fijo: no se ofrece por descubrimiento.

### Emparejarse

El administrador abre un código en el gateway con `fogar-gw pair` (ver el [README](../README.md#emparejar-un-cliente)). El gateway lo enseña: 6 cifras, de un solo uso y válido 10 minutos; si se abrió desde un aparato (el panel o el móvil de un admin) y ese aparato se retira, se desactiva o cierra sesión antes del canje, el código deja de valer (`400`, como uno caducado). En la configuración del código el administrador ya ha fijado cómo se comportará tu cliente: agente, voz, avisos…

Tu cliente necesita **una pantalla de emparejamiento donde la persona solo escribe el código**. Todo lo demás lo pone el cliente:

```http
POST http://<host>:8004/pair
Content-Type: application/json

{"code": "482913", "name": "Tele del salón", "client_type": "screen", "output_mode": ["audio", "text", "status"]}
```

| Campo | Requerido | Quién lo pone |
|-------|-----------|---------------|
| `code` | ✓ | La persona. El gateway ignora los espacios (`"482 913"`); comprueba en el cliente que quedan 6 cifras antes de enviarlo, para no gastar un intento en una errata |
| `name` | — | El cliente propone uno (el nombre del dispositivo o el que elija el usuario, si le dejas). Si el administrador fijó otro, gana el suyo; si nadie da uno, el gateway pone `<tipo>-xxxx`. Si ya lo lleva otro aparato del hogar, añade un número («Salón 2»). Un aparato que vuelve conserva el que tenía |
| `client_type` | — | Fijo en tu cliente: `ha`, `esp32`, `web`, `app` o `screen` |
| `output_mode` | — | Fijo en tu cliente: lo que sabe reproducir (`"audio"`, `"text"`, `"status"`, como en §1). Se guarda en la ficha del cliente para el administrador; en cada sesión manda el `output_mode` del handshake |
| `scopes` | — | Fijo en tu cliente: los permisos que necesita (5.0). Se concede lo pedido ∩ lo que aprobó el administrador al abrir el código; sin la lista, lo aprobado |
| `installation_id` | — | Identifica esta instalación, con el mismo formato y cuidados que en el login (abajo). **Mándalo siempre:** con él, volver a emparejar es el mismo aparato; sin él, otro más. Créalo y guárdalo **antes** de llamar, y consérvalo al olvidar la conexión |

**Volver a emparejar es el mismo aparato.** Con un `installation_id` que el hogar ya conoce, el gateway reutiliza su ficha, también si se retiró o se desactivó. El `client_id` es el mismo y el `token`, nuevo: el anterior deja de valer y lo que siguiera abierto con él se cierra (4200). Valen los permisos y ajustes que fije el código; se conservan el nombre (con un número si otro lo tomó mientras estaba retirado), los demás ajustes y sus conversaciones. Si estaba retirado, hay que volver a elegirlo para los avisos y asignarle sus familias del hogar (§19), y las herramientas que un admin le desactivó vuelven activas. Si quien abrió el código no puede tocar ese aparato (tiene agentes que él no), `403 {"detail": "beyond_you"}` y no cambia nada. El código se exige igual: el identificador no da acceso a nada.

Regla: **el cliente dice qué es** (tipo y formatos) **y el administrador decide cómo se comporta**. Lo que fijó el administrador al abrir el código manda sobre lo que mandes. El handshake de cada sesión (§1) sigue llevando `input_mode` y `output_mode`; no mandes `agent` salvo que el usuario elija uno, para que valga el que fijó el administrador.

| Respuesta | Qué significa |
|-----------|---------------|
| `201 {"client_id", "name", "token", "scopes", "gateway": {"name", "version"}}` | Emparejado. **`token` (la clave del aparato) solo llega aquí, una vez:** guárdalo ya junto a la dirección del gateway, con permisos 0600 si va a un fichero, y nunca lo escribas en un log. `scopes`, los permisos concedidos (ver «Permisos» abajo). `name` es el nombre con el que quedó dado de alta (puede no ser el que propusiste) |
| `400 {"detail": "invalid or expired code"}` | Código desconocido, caducado, ya usado o mal escrito (siempre el mismo mensaje). Deja corregirlo |
| `403 {"detail": "beyond_you"}` | El `installation_id` es de un aparato que quien abrió el código no puede tocar. No cuenta como intento y el código sigue abierto: que lo abra otro administrador |
| `422` | `code` no es un texto de hasta 32 caracteres (mándalo como texto, no como número), o `name` (1–200 caracteres), `client_type` u `output_mode` no válidos: es un fallo de tu cliente, no del usuario. No cuenta como intento |
| `413 {"detail": "request body too large"}` | El cuerpo pasa de 1 MiB (el tope de todas las peticiones HTTP del gateway, menos un mensaje con archivos, §16). Fallo de tu cliente; no cuenta como intento |
| `5xx` o sin respuesta | Si el gateway falló al crear el cliente, el código sigue abierto: reintenta con el mismo código. Si se cortó la conexión después del `201`, el código ya está gastado y la clave perdida: pide otro código |

Después abre la sesión normal (§1) con ese `token`.

**Failed attempts:** while there are open codes, every `400` counts (an expired or already used code too), whoever sends it, and on the fifth in a row every open code is cancelled (a successful redeem sets the count back to 0); the administrator has to open another. It is the defence against guessing, because `/pair` can be exposed to the internet through a proxy. The client cannot know how many attempts are left: if after a `400` the user is sure of the code, tell them to ask for a new one. The administrator is told (#340): `GET /home/pairing/{id}` shows `burned: true` on each burned code (still `state: cancelled`), `fogar-gw pair` and the panel say so, and the audit (`GET /home/audit`) gets one `pairing.burn` row per code (`deny`, reason `burned_by_failures`; origin only, never a code).

### Iniciar sesión (cliente personal, 4.0)

Para un aparato de una persona: la persona escribe **su usuario y su contraseña** una vez, y el cliente guarda el token que recibe.

```http
POST https://<host>/auth/login
Content-Type: application/json

{"username": "ana", "password": "…", "device_name": "iPhone de Ana", "client_type": "app", "capabilities": ["screen", "mic", "speaker"], "scopes": ["conversations:write"], "installation_id": "9f2c…"}
```

**`installation_id` (opcional): volver a entrar es el mismo aparato.** Sin él, cada inicio de sesión crea un aparato nuevo. Con él, si esa persona ya entró desde esa instalación, el gateway reutiliza su aparato.

- **Formato:** de 32 a 128 caracteres `A-Z a-z 0-9 - _` (otro valor es `422`; `null` es como no mandarlo). Créalo una vez con el generador criptográfico del sistema (por ejemplo, 32 bytes aleatorios en hexadecimal) y guárdalo con la instalación. No lo derives del hardware, del nombre ni de la persona.
- **Consérvalo al cerrar sesión** y mándalo en cada login, entre quien entre: cada persona tiene su propio aparato en esa instalación. Dos instalaciones nunca comparten uno: se echarían la una a la otra. Si no puedes guardarlo, no lo mandes.
- **No es una credencial:** no da acceso a nada y la contraseña se exige igual. El gateway no lo devuelve ni lo escribe en logs, auditoría ni eventos; no lo escribas tú tampoco.
- **Al reutilizar**, el `client_id` es el mismo y el `token` es nuevo: el anterior deja de valer y lo que siguiera abierto con él se cierra (4200). Los `scopes` se calculan otra vez y `capabilities` se actualiza si la mandas. Se conservan el nombre (`device_name` y `client_type` solo cuentan al crear el aparato), lo que ajustó un administrador (agentes, voz, avisos, herramientas desactivadas) y sus conversaciones.
- **También vuelve el que se retiró** desde una lista de dispositivos (`DELETE /auth/devices/{id}`, el panel o la CLI), pero ya no es dispositivo de avisos (hay que elegirlo otra vez) ni conserva las herramientas que un admin le desactivó.
- **Empieza un aparato nuevo**, también con `installation_id`, si un administrador desactivó el anterior (ese sigue desactivado, también si después se retira). Si otro aparato tuyo ya lleva ese nombre, el nuevo recibe un número («iPhone 2»).
- Un gateway anterior a este campo lo ignora: puedes mandarlo siempre.

**`new_password` (5.40): la contraseña que puso otra persona sirve para elegir la tuya.** Solo cuenta si el login respondió `403 password_change_required`; en otro caso se ignora (un gateway anterior también la ignora). Mándala solo entonces, con la contraseña de antes en `password`.

| Respuesta | Qué significa |
|-----------|---------------|
| `201 {"client_id", "token", "scopes", "levels", "permissions", "user": {"id", "username", "display_name", "role", "role_id"}, "home": {"id", "name"}}` | Dentro. `token` es la credencial de este aparato: **solo llega aquí, una vez**. Guárdalo como una contraseña (en el Llavero, nunca en un log) y úsalo como `token` en el handshake (§1) y como `Authorization: Bearer` en HTTP. `scopes`, los permisos concedidos (ver «Permisos»); `levels` y `permissions`, lo que puede usar (ver `GET /auth/me`) |
| `401 {"detail": "invalid_credentials"}` | Usuario o contraseña incorrectos, o cuenta desactivada (siempre el mismo) |
| `403 {"detail": "password_change_required"}` | La contraseña es buena pero la puso otra persona (al darla de alta o al recuperarla): solo sirve para elegir la suya. Pide una nueva (8 o más, distinta) y repite el login con `"new_password"`; al elegirla, se cierran sus otros aparatos con sesión. Un `422 {"detail": "password_unchanged"}` si es la misma |
| `403 {"detail": "password_change_on_device"}` | La contraseña es buena pero es de antes de 5.40, la puso otra persona y la cuenta ya se usaba: aquí no se puede elegir otra (quien la puso podría adelantarse). Dile a la persona que la cambie desde un aparato donde ya entró (`PUT /auth/me/password`, «Mis dispositivos» en la web) o que pida al dueño una provisional (`fogar-gw users reset-password` en la máquina) |
| `403 {"detail": "insecure_transport"}` | Por HTTP desde la red de casa la contraseña iría en claro: el gateway solo la acepta por HTTPS, o por HTTP desde su propia máquina o la tailnet. Usa la URL `https://` del gateway |
| `429 {"detail": "too_many_attempts"}` + `Retry-After` | Demasiados fallos seguidos (por IP o por cuenta): espera esos segundos |

**El token no caduca ni se refresca:** vale hasta que se retira. `/auth/*` son **acciones propias** (`self.*`): solo de la persona de ese aparato (la máquina y un aparato del hogar reciben `401 not_authenticated`), sin pedir ningún scope; las que cambian algo quedan en la auditoría.

| Ruta | Qué hace |
|---|---|
| `GET /auth/me` | quién eres, tu rol, tu hogar, este aparato, sus `scopes` efectivos y **`levels`**: los niveles de acceso que puedes usar con este aparato, de menor a mayor (`["read", "operate"]`, o `["read", "operate", "sensitive", "manage"]` si eres owner/admin **y** el aparato tiene `home:admin`). Un cliente (el panel web) decide qué enseñar con `levels`, no calculando «admin» por el rol: `manage` = lo del hogar entero. Es lo mismo que contestará el gateway, pero **el gateway decide siempre**. `levels` describe los roles de serie; con roles propios, mira **`permissions`**: los permisos que la persona tiene de verdad en este aparato (`house.view`, `house.control`, `house.open`, `house.announce`, `chat`, `chat.approve`, `chat.groups`, `chat.delete`, `people`, `roles`, `devices`, `status`, `audit`, `settings`; ignora los que no conozcas). **`features`** dice qué admite este gateway ([abajo](#qué-admite-este-gateway-features)) |
| `PATCH /auth/me` | `{"notify_client_id"}` elige tu dispositivo de avisos, uno de tus aparatos personales activos (`422 invalid_notify_device` si no). Si ese aparato entró con `installation_id` y cierra sesión, la elección espera: `notify_client_id` es `null` mientras tanto y vuelve cuando inicia sesión otra vez, salvo que hayas elegido otro |
| `PUT /auth/me/password` | `{"current_password", "new_password"}` cambia tu contraseña (`204`, sin cuerpo). La nueva tiene de 8 a 1024 caracteres; si no, `422` con la lista de errores de validación, que nunca repite lo que enviaste. Vale también para la provisional y para una de antes de 5.40. Tus aparatos siguen dentro, este y los demás: sus `token` no cambian. **Salvo si era provisional** (la puso otra persona): entonces solo sigue este y los demás se cierran, como al elegirla al entrar. Si alguien no debería seguir dentro, retira su aparato con `DELETE /auth/devices/{id}`. `422 {"detail": "password_unchanged"}` si la nueva es la misma. Ofrécelo solo si `features` trae `own_password` |
| `GET /auth/devices` | tus aparatos con sesión |
| `DELETE /auth/devices/{id}` | retira uno de los tuyos. Si **no es el de esta petición**, exige `{"current_password"}` en el cuerpo (quitarle el acceso a otro aparato con solo un token robado no se puede). Retirar el de esta petición no pide nada. `404` si no es tuyo |
| `POST /auth/logout` | retira este aparato. Si entró con `installation_id`, su sitio se guarda para el siguiente login de esa instalación, también como dispositivo de avisos (al cerrar sesión, **borra también lo que tengas en caché de esa persona**: un iPad puede ser compartido) |

**La contraseña actual** (`PUT /auth/me/password` y `DELETE /auth/devices/{id}` de otro aparato) solo viaja por un transporte que no la lleve en claro, como el login (`403 {"detail": "insecure_transport"}`), y usa el mismo limitador en memoria que el login (mismas llaves por IP y por cuenta: los fallos de uno cuentan para el otro; el intento cuenta antes de verificarla; también el freno guardado en la cuenta, que sobrevive a un reinicio): `422 {"detail": "current_password_required"}` si falta, `403 {"detail": "invalid_current_password"}` si no es la actual, o si otro la cambió mientras tanto (la equivocada deja un deny `invalid_credential` en la auditoría, sin lo que se tecleó) y `429 {"detail": "too_many_attempts"}` + `Retry-After` tras demasiados fallos. **Cambio de contrato (5.4):** antes, `DELETE /auth/devices/{id}` de otro aparato propio devolvía 204 sin cuerpo; ahora, sin `current_password`, `422`. Una contraseña nunca va en el handshake ni se guarda en el cliente.

### Qué admite este gateway (`features`)

`features`, en `GET` y `PATCH /auth/me`, es una lista ordenada de nombres estables. Mírala antes de enseñar una opción que un gateway más antiguo no tiene, en vez de comparar versiones. Si falta el campo entero, el gateway es anterior a él: trátalo como una lista vacía. Ignora los nombres que no conozcas. Dice qué sabe hacer el gateway, no lo que puede hacer esta persona (eso son `permissions`).

| Nombre | Qué puedes usar |
|---|---|
| `attachments` | Archivos en `POST /conversations/{id}/messages`, y verlos después (§16, «Archivos en un mensaje»). Los topes vienen al lado, en `attachment_limits` |
| `conversation_archive` | `PUT` y `DELETE /conversations/{id}/archive`, `?archived=true` y los eventos `conversation_archived`/`conversation_unarchived` (§14, «Archivar conversaciones») |
| `conversation_delete` | `DELETE /conversations/{id}`, el permiso `chat.delete` y el evento `conversation_deleted` (§14, «Eliminar conversaciones») |
| `own_password` | `PUT /auth/me/password` |
| `reply_attachments` | Archivos en las respuestas de Fogar: `attachments` en sus mensajes del historial y en `turn_end`, y sus bytes por la misma ruta que los de la persona (§16, «Archivos en una respuesta») |

Elegir la contraseña al entrar (`new_password` en el login) no tiene nombre aquí: se decide antes de tener sesión, y la señal es el propio `403 password_change_required`, que solo manda un gateway que lo admite.

### Permisos (scopes, 5.0)

Cada aparato tiene **una sola credencial**, su `token`: el mismo en el handshake (§1) y en `Authorization: Bearer` por HTTP. Lo que puede hacer lo dicen sus permisos:

| Scope | Qué permite |
|---|---|
| `conversations:read` | listar las conversaciones que el aparato puede ver y leer su historial |
| `conversations:write` | crear conversaciones, escribir, parar, quitar un pendiente, la sesión de `/ws/stream` y `/v1`. Incluye `conversations:read` |
| `home:read` | ver el hogar, sus aparatos del hogar y el estado del sistema. Ver a las personas, los aparatos personales, las sesiones y las vías de acceso exige además ser admin/owner con `home:admin` (ver «Quién ve qué»). Un aparato del hogar con `home:read` no las ve |
| `home:control` | actuar sobre la casa de Home Assistant (§17, «Control de la casa») y verla (`GET /home/ha*`). No incluye ningún otro; solo `home:admin` lo incluye |
| `home:admin` | administrar personas, aparatos, emparejamientos y ajustes. Incluye `home:read` y `home:control` |
| `homeassistant:bridge` | abrir el puente `/ws/ha` (§17). No incluye ni lo incluye ningún otro; solo lo puede tener un aparato del hogar de tipo `ha` |
| `home:announce` | hablar por un aparato del hogar sin pasar por el agente (`POST /home/devices/{id}/say`, §18). No incluye ni lo incluye ningún otro (tampoco `home:admin`: hay que pedirlo); lo puede tener un aparato del hogar de tipo `ha` y el de una persona cuyo rol lo permita |
| `tools:provide` | ofrecer herramientas al agente: `PUT /tools/catalog` y `POST /tools/calls/{call_id}` (§19). No incluye ni lo incluye ningún otro; lo puede tener un aparato del hogar o uno personal |

- **Los pide el aparato** en `POST /auth/login` y `POST /pair` (`scopes`); se le concede lo pedido ∩ su tope. Sin la lista, el login concede `conversations:write` y `/pair`, lo que aprobó el administrador.
- **Tope:** un aparato personal, el rol de su persona (dueño y administrador, todos menos `homeassistant:bridge`; miembro, `conversations:*`, `home:control` y `tools:provide`; un rol propio o ajustado, lo que digan sus permisos, y `home:announce` solo con «Hablar por los altavoces», `house.announce`); uno del hogar, lo que aprobó el administrador, como mucho `conversations:*`, `home:read`, `home:control` y `tools:provide` (`home:admin` exige una persona detrás), más `homeassistant:bridge` y `home:announce` si es de tipo `ha` (§17, §18). Vale lo guardado ∩ el tope de hoy. El login guarda lo que el aparato **pidió**, aunque el rol de entonces no llegara: si a la persona le suben el rol, sus aparatos ganan al momento lo que ya habían pedido, y nada más. `home:control` hay que pedirlo (login) o concederlo (código de emparejamiento, edición del aparato). El tope se aplica en cada petición: si a una persona le bajan el rol, sus aparatos pierden al momento lo que ya no le toca (una sesión de `/ws/stream`, en la siguiente revalidación).
- **Pedir más:** un aparato personal inicia sesión otra vez; a uno del hogar se los cambia un administrador.
- **Sin el permiso:** HTTP `403 {"detail": "missing_scope"}` con `WWW-Authenticate: Bearer error="insufficient_scope", scope="<el que falta>"`; `/ws/stream` cierra con **4011** (§13), y `/ws/ha` también (§17). Los permisos no cambian qué conversaciones ves: una privada de otra persona nunca, ni siquiera con `home:admin`.

### Quién ve qué (niveles de acceso, 5.4)

El scope abre la puerta del canal; qué puede hacer quien pasa por ella lo decide su **nivel**, según *quién es*: una persona (con su rol, leído en cada petición), la máquina (`X-Admin-Token`) o un **desconocido** (un aparato del hogar, sin persona: cuenta como `member`). Cuatro niveles: `read`, `operate`, `sensitive` (datos personales o de terceros, seguridad física) y `manage` (cambiar configuración, personas, aparatos y accesos). `sensitive` y `manage` exigen **`home:admin` en el aparato y rol admin/owner** (o la máquina); un `member` y un desconocido nunca los obtienen. El agente de OpenClaw tiene como techo `operate`.

Lo que cambia para un aparato del hogar con `home:read` (la tele, Home Assistant):

| Ruta | Antes | Ahora |
|---|---|---|
| `GET /home/users` | lista de personas, roles y agentes | `403 {"detail": "missing_scope"}` (con `WWW-Authenticate`, `scope="home:admin"`) |
| `GET /home/devices` | todos los aparatos, también los personales | solo los **del hogar** (`user_id: null`) |
| `GET /home/devices/{id}` de un aparato personal | 200 | `404 {"detail": "Client not found"}`, como si no existiera |
| `GET /system/sessions`, `GET /system/sessions/{id}`, `GET /system/access` | 200 | `403 {"detail": "missing_scope"}` (con `WWW-Authenticate`, `scope="home:admin"`) |
| `GET /system/orchestrator/plugin`, `POST …/plugin/check`, `POST …/plugin/install` (§19) | no existían | `403 {"detail": "missing_scope"}` (con `WWW-Authenticate`, `scope="home:admin"`): son `manage`, también para un admin sin `home:admin` |
| `GET /system/state` y `/system/state/stream` | con `sessions` (cada una con `masked`: la de una conversación privada de otra persona, o común con un agente que no puedes usar, sale con `conversation: null` y `masked: true`, como en `/home/audit`; la máquina las ve todas), el acceso del gateway a OpenClaw y el anuncio mDNS | `sessions` vacío (el recuento sigue en `totals.sessions_active`); `services.orchestrator` solo con `state` y `last_error` (sin `scopes`, `admin`, `auth_method`, `pairing`, `pairing_request_id`, `identity_error`, `device_id`, `approve_command`, `identity_error_text` ni `home_isolation`) y sin el bloque `mdns`. `home_assistant`, `tools` y los demás servicios siguen. Con el acceso, `services.orchestrator.home_isolation`: `isolated`, `not_isolated` (la conversación del hogar no se atiende: `orchestrator_not_isolated`), `unknown` (`orchestrator_isolation_unknown`) o `null` (aún sin leer) |
| `/events`: `device_added/updated/removed/connected/disconnected` de un aparato personal | los recibía | no los recibe (los del hogar, sí) |

Quien es admin/owner **y** tiene `home:admin` en el aparato lo ve todo, y queda auditado. Un admin cuyo aparato solo pidió `home:read` recibe `403 {"detail": "missing_scope"}` (con `scope="home:admin"`): el aparato manda. Integraciones: la de Home Assistant sigue listando los aparatos del hogar para `fogar.announce`; deja de ver los aparatos personales (y sus sensores de conexión).

**Cada punto de entrada declara su acción** (5.4): las rutas HTTP, los WebSocket (`/ws/stream`, `/speech/dictation`, `/ws/ha`: el handshake y la revalidación deciden con `authorize`, con los mismos cierres 4011 y 4200) y los publicadores de eventos; las únicas sin autorización son `GET /healthz`, `GET /ready`, `GET /.well-known/fogar-gateway`, `POST /pair`, `POST /auth/login` y la web. Los códigos de error no cambian: lo que fallaría por un motivo fino (`insufficient_role`, `owner_required`, `not_visible`…) sale con el código de siempre (`missing_scope` con su cabecera, `owner_only`, `404`); el motivo fino va solo a la auditoría.

**Tocar a un dueño** (crear uno o dar ese rol, cambiar, borrar, cambiar su contraseña, o editar, retirar o rotar la clave de un aparato personal suyo) es de un owner o de la máquina: `403 {"detail": "owner_only"}` para un admin. Igual degradar, desactivar o borrar a un admin.

**Tocar a quien puede más** (una persona o un aparato con algún agente que quien lo pide no puede usar; un aparato personal cuenta como su persona, y un código que sustituye a un Home Assistant, como retirarlo; dar o quitar una familia toca a los dos aparatos, y enlazar o borrar un perfil, a la persona que lo recibe y a la que lo tenía): `403 {"detail": "beyond_you"}`. Si cambia justo entonces, `409 user_changed` o `device_changed`. Cambiar el propio rol: `403 {"detail": "own_role"}`. Un aparato o un código de emparejamiento con más agentes que quien lo crea: `403 {"detail": "agents_not_yours"}`; sin decirlos, nace con los de quien lo crea.

**Roles propios.** Una persona puede tener un rol del hogar en vez de uno de serie: `role` sigue siendo `owner`, `admin` o `member` (con un rol propio, `member`) y `role_id` dice cuál (en `/auth/login`, `/auth/me` y `/home/users`; el nombre, `role_name`, solo en `/home/users`). Lo que puede es exactamente la lista de permisos de su rol; decide qué enseñar con `permissions`, no con `role`. Lo que su rol no permite es `403 {"detail": "role_not_allowed"}`: pedir más scopes o volver a entrar no lo arregla. **En una conversación del hogar solo escribe quien puede hablar, ver y controlar la casa**, porque el agente actúa allí como el hogar: los demás la leen; escribir da `403 role_not_allowed` por HTTP y en `/v1`, y abrirla en `/ws/stream` cierra con 4011.

**Auditoría de lo que cambia** (`manage`): la fila de `audit_events` va **en la misma transacción** que el cambio (personas, aparatos, `PATCH /home`, ajustes de entidades de HA, herramientas desactivadas y familias del hogar, §19); si no se puede escribir, no se hace y la respuesta es `503 {"detail": {"code": "audit_unavailable"}}` (se puede repetir). Abrir o cancelar un código de emparejamiento, reconectar OpenClaw e instalar el plugin Fogar (no tienen transacción propia) escriben la fila **justo antes** y se rechazan igual; retirar o enlazar un perfil de aparato la escribe en la transacción del perfil. Lo que no cambia nada no deja fila (cancelar un código que no está abierto, tocar un perfil que no existe, reconectar con OpenClaw ya conectado). La fila lleva quién (`actor_kind`, `user_id`, `role`, `device_id`, `channel`, `trace_id`), la acción, el recurso (solo ids) y un `detail` acotado: el delta de rol y de scopes (`role`, `was_role`, `active`, `scopes_added`, `scopes_removed`), el id del código de emparejamiento usado (`pairing_id`) y el origen (`loopback`/`lan`/`other`/`unattributed`); nunca nombres, contraseñas, claves, códigos ni texto. También dejan fila: el inicio de sesión (el fallo, sin lo tecleado) y `POST /pair` (con el código usado; va en la transacción del aparato nuevo: sin fila no hay aparato), `POST /home/devices/{id}/say` (con su resultado, nunca el texto), las acciones propias de `/auth/*` que cambian algo, todo `deny` (un scope que falta en la puerta del canal incluido, y la entidad de HA no expuesta que da 404; `GET /home/ha/controls` sin `home:control` responde 200 con `missing_scope` en el cuerpo y no deja fila) y la lectura de la propia auditoría.

**`GET /home/audit?before=&limit=`** (`manage`: owner/admin con `home:admin`, o la máquina): `{"events": [...]}`, lo más nuevo primero (`limit` 1–200, 50 por defecto; `before` = un `id` para paginar). Cada evento trae las columnas de `audit_events` con `detail` ya como objeto. **Privacidad:** un admin no ve los ids de las conversaciones privadas de otra persona, ni de las comunes con un agente que no puede usar (ni de una que ya no existe): `conversation_id` (y `resource_id` si el recurso es una conversación) salen `null` y el evento lleva `"masked": true`. La máquina las ve todas, como en `/conversations`.

**`/system/state/stream`** se corta al cambiar el rol de la persona o los scopes del aparato (como `/events` y `/home/ha/stream`): reconecta y vuelve a abrirse con los permisos de ahora, sin esperar a su plazo.

### Cuando la clave deja de valer

Si al abrir la sesión el gateway cierra con **4010**, o una sesión abierta se cierra con **4200** (§13), la clave ya no vale: el administrador retiró, desactivó o rotó tu cliente o, si es personal, la persona cerró sesión en él, lo retiró desde otro aparato o la desactivaron (desactivar a una persona retira sus aparatos personales: al reactivarla, sus claves de antes ya no valen y vuelve a iniciar sesión en cada uno). Mira el código, no el texto del `reason`. Borra la clave guardada y vuelve a la pantalla de emparejamiento (o, si es personal, a la de iniciar sesión). Ningún otro cierre (handshake mal formado, 4011 sin permiso, agente no permitido, conversación no encontrada, conversación abierta en otra sesión) invalida la clave. No reintentes en bucle con la misma clave.

---

## 1. Conexión y handshake

**Endpoint WebSocket:** `ws://<host>:8004/ws/stream`

El **primer mensaje** que envíes DEBE ser el handshake. Es el único mensaje sin campo `type`.

```json
{
  "token": "tu-api-key",
  "protocol": 5,
  "input_mode": "audio",
  "output_mode": ["audio", "text", "status"],
  "agent": "main"
}
```

| Campo | Tipo | Requerido | Descripción |
|-------|------|-----------|-------------|
| `token` | string | ✓ | Clave del dispositivo: la de un dispositivo **emparejado** (`/pair`, del hogar) o el token de uno **con sesión** (`/auth/login`, personal; 4.0). La web entra igual: ya no hay `admin_token` |
| `protocol` | int | ✓ | Versión del protocolo que implementa el cliente: `5`. Sin él, o con otra versión, el gateway cierra con 4003 |
| `capabilities` | string[] | — | Lo que sabe hacer el aparato (`screen`, `mic`, `speaker`…; minúsculas, cifras, `_` y `-`, hasta 32 de hasta 32 caracteres). El gateway las guarda y las enseña. Solo `notices` cambia algo, y solo en esta conexión: el aparato dice él mismo los avisos guardados (§21). Sin el campo se conservan las que tenía |
| `input_mode` | `"audio"` \| `"text"` | ✓ | Cómo enviará datos este cliente |
| `output_mode` | array | ✓ | Qué quiere recibir: `"text"` (mensajes `token`), `"audio"` (frames TTS), `"status"` (mensajes `turn_progress`, §5, y `pipeline_event`, §15). Los `status` de servicios, `error`, `transcription*` y el control de turnos llegan siempre |
| `agent` | string | — | Agente OpenClaw a usar; omitir (o vacío) para usar el agente por defecto (ver "Selección de agente" abajo). Un id de OpenClaw: letra o cifra y luego letras, cifras, `_` o `-`, hasta 64; otro valor (con `:`, espacios…) es 4000. Sin distinguir mayúsculas: el gateway lo pasa a minúsculas, como OpenClaw (`"Main"` es `main`, y así llega en `ready.agent`) |
| `conversation` | string (1–64) | — | La conversación de la sesión (§14): el id de una conversación **de este cliente** para retomarla, o `"new"` para empezar una. Sin él, la conversación del día. Nuevo en M19 |

El handshake no configura nada de la voz al hablar encima: desde la 5.0 el barge-in es cosa del cliente (§7). Un campo que el gateway no conoce (un `barge_in` de un cliente viejo, por ejemplo) se ignora, como manda la regla de extensión.

### Selección de agente

El agente efectivo de la sesión no es simplemente "el que pediste o el global": el gateway resuelve una cascada server-side (`agent` del handshake si no está vacío → `default_agent` configurado por el admin para tu `token` → el agente que el hogar da a tu persona (dispositivo con sesión) o a lo común (dispositivo del hogar; 4.0) → `DEFAULT_AGENT`, el de la instalación (#245) → default global de OpenClaw → `"main"`) y aplica dos comprobaciones de política antes de aceptar la conexión: si tu cliente tiene una lista `allowed_agents`, el agente resultante debe estar en ella (una lista vacía lo deniega todo); y si pediste el agente explícitamente, debe existir en el roster de OpenClaw (`src/fogar_gateway/core/agent_policy.py`). Los agentes que cuentan son los de tu aparato **y** los de su persona (`allowed_agents` de las dos). Una conversación común con un agente que no puedes usar no existe para ti: no sale en `GET /conversations` ni en `/events`, por HTTP y `/v1` es el `404` de siempre y pedirla en el handshake cierra con 4100. Una conversación **tuya** cuyo agente perdiste la sigues leyendo (historial incluido), pero escribir en ella es `403 agent_not_permitted` y abrirla por WebSocket, 4020. El `default_agent` de un aparato personal que su persona ya no puede usar se ignora: le toca el agente de ella. Como cliente necesitas saber tres cosas:

1. Si omites `agent` en el handshake, el que acabes usando puede venir de una configuración por-cliente que un admin te haya asignado (no siempre el default global) — comprueba siempre `ready.agent`, no asumas cuál será.
2. Pedir explícitamente un `agent` puede fallar de dos formas distintas (ver tabla siguiente): que ese agente no esté permitido para tu cliente, o que no exista en OpenClaw.
3. Una conversación existente (`conversation` con un id) ya tiene su agente: es el de la sesión. No hace falta mandar `agent`; si lo mandas y es otro, el gateway cierra con 4101 (`conversation agent mismatch`). A ese agente se le aplican las mismas comprobaciones (lista permitida y roster).
4. El agente se fija al abrir la sesión: una sesión que dura días lo conserva al cambiar de día, y cambiar el `default_agent` del cliente sin quitar el agente actual de `allowed_agents` no le afecta hasta que reconectes. Si el administrador sí lo quita, la sesión se cierra con 4020 y los push de ese agente (de otra conversación) dejan de llegarte.

### Errores de handshake (el servidor cierra la conexión)

El código es el contrato; el `reason` es un texto en inglés para logs y personas, que puede cambiar: no lo compares. La tabla completa de cierres, con qué hacer en cada uno, está en la §13 («Códigos de cierre»).

| Situación | Código WS | `reason` |
|-----------|-----------|----------|
| JSON inválido (también un número de más de 4300 cifras, que antes cerraba con 1006; solo con `HANDSHAKE_MAX_BYTES` por encima de ~4300: con el valor por defecto cierra antes con 4002), que no es un objeto, o campos incorrectos (también un `agent` que no es un id de agente válido); sin `token`, o unas `capabilities` mal formadas | 4000 | `invalid handshake` |
| Falta `protocol` o no es `5` (se mira antes que cualquier otro campo; un JSON que no es objeto sigue siendo 4000) | 4003 | `protocol version not supported` |
| El primer mensaje es binario, no texto | 4001 | `handshake must be a text frame` |
| El handshake supera `HANDSHAKE_MAX_BYTES` (4096 caracteres) | 4002 | `handshake too large` |
| No se recibe el handshake JSON en los primeros `HANDSHAKE_TIMEOUT_S` (5s por defecto) | 4900 | `handshake timeout` |
| `token` inválida, cliente inactivo o retirado, o usuario desactivado (dispositivo con sesión) | 4010 | `invalid or inactive credential` |
| El agente efectivo no está en la lista permitida para este cliente (`allowed_agents`) | 4020 | `agent not permitted` |
| El agente efectivo es tuyo, pero Fogar aún lo está comprobando (recién creado, o con otras herramientas) | 4902 | `agent not ready` |
| El agente pedido no existe en OpenClaw | 4021 | `agent not available` |
| `conversation` no existe, es de otro cliente o es común con un agente que no puedes usar (no se distingue) | 4100 | `conversation not found` |
| `agent` distinto del de la conversación pedida | 4101 | `conversation agent mismatch` |
| Fallo al abrir los servicios internos de la sesión (también al abrir la conversación) | 1011 | `session setup failed` |
| Orquestador no disponible tras health check | 1011 | `orchestrator unavailable` |

> **El orquestador (OpenClaw) es el único servicio que puede cerrar la conexión en el handshake.** Transcriber y TTS ya **no** son críticos: si cualquiera de los dos no responde al arrancar la sesión, el gateway la abre igualmente en modo degradado y te lo notifica vía `status` (ver §8) — nunca cierra el WebSocket por esto. Antes de la versión que introdujo la reconexión automática (issue #46), un fallo de Transcriber en este punto sí cerraba la conexión con 1011; ya no es el caso.
>
> Estos mensajes `status` de arranque pueden llegar **antes** del `ready` (el health check se ejecuta justo antes de enviarlo) — no asumas que `ready` es el primer mensaje posible tras el handshake, solo que es el primero que confirma que la sesión quedó establecida.

---

## 2. Mensaje ready

Si el handshake es válido y todos los servicios críticos responden, el gateway envía `ready` como el mensaje que confirma la sesión; pueden llegar `status` antes (ver nota en §1 y §5):

```json
{
  "type": "ready",
  "protocol": 5,
  "session_id": "hab_sito:1751289600000-a1b2c3",
  "agent": "main",
  "conversation": {"id": "0b9d6c1e-5f3a-4c2e-9d8b-2a7c1e4f6a90", "agent": "main"},
  "input_mode": "audio",
  "output_mode": ["audio", "text"],
  "requested_capabilities": {
    "tts": true,
    "transcriber": true
  },
  "live_capabilities": {
    "tts": true,
    "transcriber": true
  }
}
```

| Campo | Descripción |
|-------|-------------|
| `protocol` | Versión del protocolo que habla el gateway (`5`) |
| `session_id` | Identificador único de esta sesión (`client_id:timestamp_ms-hex6`). Es opaco: el cliente no debe interpretarlo |
| `agent` | Agente OpenClaw activo (el solicitado o el por defecto; el de la conversación) |
| `conversation` | La conversación de la sesión (§14): `id` (guárdalo para retomarla con `conversation` en el handshake) y `agent`. Nuevo en M19. En una sesión sin conversación elegida puede cambiar a mitad de sesión con el día: mira `turn_start.conversation` |
| `input_mode` | Modo de entrada confirmado |
| `output_mode` | Modos de salida activos |
| `requested_capabilities.tts` | Si el cliente pidió salida de audio (`"audio"` en `output_mode`) |
| `requested_capabilities.transcriber` | Si el cliente pidió modo audio (`input_mode == "audio"`) |
| `live_capabilities.tts` | Si TTS responde en este momento |
| `live_capabilities.transcriber` | Si el transcriptor está conectado (`input_mode == "audio"`) |

Espera este mensaje antes de enviar audio o texto. Si no llega, la conexión fue cerrada por un error de handshake.

> **Voz desactivada.** Si el gateway tiene la voz en `off` (`STT_PROVIDER`/`TTS_PROVIDER`), se comporta como con ese servicio caído, y solo para lo que pidió la sesión: antes de `ready` llega `status` con `state: "unavailable"` para `transcriber` si `input_mode` es `"audio"`, y para `tts` si `output_mode` incluye `"audio"`; una sesión solo de texto no recibe ninguno. `live_capabilities.transcriber`/`tts` valen `false`. La sesión sigue abierta en texto: `send` funciona, el audio que mandes se descarta y no hay avisos de recuperación.

> **Incompatibilidad de protocolo — 5.0**
> `requested_capabilities.barge_in` y `live_capabilities.barge_in` ya no existen: el gateway no corta un turno porque hables encima (§7). Un cliente que los leía para decidir si podía interrumpir hablando debe decidirlo él: pausar o callar su voz en local, y cortar con `cancel` o con un `send` con `interrupt`.

> **Incompatibilidad de protocolo — #114 (v1.15.0)**
> `ready.capabilities` fue reemplazado por `ready.requested_capabilities` + `ready.live_capabilities`.
> `requested_capabilities` refleja lo que el cliente pidió en el handshake.
> `live_capabilities` refleja el resultado del health check en el momento de la conexión.
> Clientes que aún lean `capabilities` dejarán de encontrar el campo — deben actualizarse.

## 3. Enviar audio de micrófono

Requiere `input_mode: "audio"` en el handshake.

Envía frames binarios de audio crudo con este formato exacto:

| Parámetro | Valor |
|-----------|-------|
| Formato | PCM Float32 little-endian |
| Sample rate | 16 000 Hz |
| Canales | 1 (mono) |
| Header | ninguno — solo los bytes de audio |

### Flujo de voz completo

```
Cliente                          Gateway
  │─── [PCM Float32] ──────────►│
  │─── [PCM Float32] ──────────►│
  │◄── {"type":"transcription_partial","text":"enciende la..."} ─│
  │─── [PCM Float32] ──────────►│
  │─── {"type":"end"} ─────────►│   ← usuario suelta el micrófono
  │◄── {"type":"transcription","text":"enciende la luz"} ────────│
  │                              │   ← cliente muestra texto para revisión
  │─── {"type":"send","text":"enciende la luz"} ───────────────►│
  │◄── {"type":"message","id":"…","text":"enciende la luz","from":{…,"self":true},"state":"delivered",…} ─│
  │◄── {"type":"turn_start","turn_id":"t-1","turn_seq":1,"conversation":"…","origin":"user","by":{…}} ─│
  │◄── {"type":"token","turn_id":"t-1","text":"Vale,"} ──────────│
  │◄── [0xA1][0x00][0x01][PCM16...] ────────────────────────────│
  │◄── {"type":"token","turn_id":"t-1","text":" encendida."} ────│
  │◄── [0xA1][0x00][0x01][PCM16...] ────────────────────────────│
  │◄── {"type":"turn_end","turn_id":"t-1","reason":"done"} ──────│
```

### Señal de fin de audio

Envía `{"type": "end"}` cuando el usuario termine de hablar:

```json
{ "type": "end" }
```

Úsalo cuando el usuario suelta el botón de micrófono, detectas silencio prolongado en cliente, o el VAD local decide que la frase terminó. Tras `end`, el transcriptor entrega la transcripción final y el cliente espera para enviarla con `send`.

---

## 4. Enviar texto

### Mensaje send (modo canónico)

Envía texto al orquestador — ya sea una transcripción confirmada o texto escrito directamente:

```json
{ "type": "send", "text": "¿Cuál es la capital de Francia?" }
```

El campo `text` puede diferir de la transcripción original si el usuario la editó.

**El mensaje entra en la cola de OpenClaw (5.0).** Un `send` con un turno en curso en la conversación (tuyo, de otro aparato o un push) **no lo corta**: tu mensaje espera su turno en OpenClaw (`messages.queue`) y lo ves como `message` `pending` (§5); cuando le toca, pasa a `delivered` y su turno se abre. Dos `send` de dos aparatos a la vez van a OpenClaw en el orden en que llegan al gateway; nunca reciben `turn_in_progress`. **Excepción, Home Assistant (`/v1`, 5.0):** su mensaje nunca se mezcla con otro turno: espera a que la conversación quede libre y, mientras su turno sigue en marcha, un `send` tuyo espera en el gateway (los tuyos, en su orden de llegada) y se envía cuando ese turno termina. Mientras espera no tiene id ni sale nada de él al cable: su `message` te llega cuando se envía. La sesión sigue leyendo todo lo demás a la vez (audio, `cancel`, `withdraw`): un `cancel` para ya el turno en curso de la conversación, también el de Home Assistant, y no toca tus `send` que esperan detrás de él (salen después); un `send` con `"interrupt": true` corta ya ese turno y después se envía, en su orden.

**«Enviar ahora» corta lo que está abierto cuando el gateway lo lee**, y solo eso: el turno en curso de la conversación (o el mensaje ya entregado que aún no empezó), aunque tus `send` anteriores sigan esperando; el tuyo sale después, detrás de ellos, y no corta nada más (los mensajes de otros aparatos que esperaban en la cola de OpenClaw siguen).

**`cancel` justo después de un `send`:** `cancel` para lo que está en curso o, si no hay nada, lo que iba a empezar (§4, «Cancelar turno activo»). Si al leerlo no hay ningún turno abierto ni ningún mensaje sin terminar en la conversación, tu `send` recién enviado es eso que iba a empezar y se para: si OpenClaw ya lo había aceptado queda `withdrawn`; si aún no, no se envía o se aborta en cuanto OpenClaw lo acepta, y no recibes nada de él (ni `message` ni turno; OpenClaw sí lo guarda en su historial de la conversación). Si había algo delante (un turno abierto, de quien sea, o mensajes sin terminar), el `cancel` para ese turno y tu `send` sigue como cualquier mensaje pendiente: espera, pasa a `delivered` y tiene su turno, haya llegado o no su aceptación antes del `cancel`. Con un mensaje de Home Assistant delante, tus `send` que esperan detrás tampoco se tocan (el `cancel` para el turno de Home Assistant); el gateway lo decide con un contador de mensajes de `/v1` en espera o en marcha, así que es aproximado en los milisegundos en que uno empieza o acaba. Todo `send` aceptado por OpenClaw te llega primero como `message` (también a las demás sesiones de la conversación); su par `turn_start`/`turn_end` llega cuando su run empieza.

**Enviar ahora:** con `"interrupt": true` el gateway corta antes el turno en curso de la conversación (solo ese: aborta su run por su id, sin vaciar la cola), que termina con `turn_end` `interrupted` en todas las sesiones, y después envía el tuyo:

```json
{ "type": "send", "text": "Mejor dime la de Italia", "interrupt": true }
```

`interrupt` es opcional (por defecto `false`); si viene y no es un booleano, recibes `INVALID_MESSAGE` y no se envía nada. Lo que siga en la cola de OpenClaw (mensajes pendientes de otros) sigue en ella, delante del tuyo.

**Quién habla en el aparato (`speaker_role`, opcional, aditivo).** Un aparato por el que hablan varias personas con roles propios del aparato (los mandos de Fogar TV) dice en cada `send` quién habla:

```json
{ "type": "send", "text": "Pon la serie", "speaker_role": "guest" }
```

- Valores: `"guest"`, `"member"` o `"admin"`, según el aparato. Va **por mensaje**, no por sesión: por un mismo socket hablan varios mandos.
- `"guest"` cuenta en **cualquier** aparato y nunca da más que sin el campo: la tarjeta de aprobación dice que pidió un invitado. Un texto desconocido cuenta como `"guest"`.
- En la conversación privada de una persona (la de una tele enlazada a ella), el mensaje de un invitado no sale: `guest_not_allowed` (§9). Por HTTP, `502` con ese `detail`.
- `"member"` y `"admin"` solo cuentan en un aparato **sin persona** (del hogar), y los dos son el rol Miembro del hogar tal como lo ajustó (el admin de un aparato nunca es admin de la casa). En el aparato de una persona se ignoran: manda su rol.
- Sin el campo, como hasta ahora: un aparato del hogar actúa con el rol Miembro del hogar; el de una persona, con el rol de esa persona.
- Si viene y no es texto (`null`, un número, un booleano, una lista…), recibes `INVALID_MESSAGE` y no se envía nada (como `interrupt`).
- **Un turno de un invitado** (`"guest"`) solo usa las herramientas del mismo aparato en que habla (la tele y su música, §19): nada de la casa, nada de personas (recordatorios, avisos, presencia, hablar por otros aparatos) ni las herramientas de otro aparato, tampoco en la tele enlazada a una persona (un invitado no habla con los poderes de esa persona). El gateway lo decide en cada llamada del agente (`not_allowed`; en la auditoría, `guest_speaker`), no por el texto.
- Llega a todas las decisiones del turno que lo responde (las herramientas del gateway, las de los aparatos y la casa) y a su fila de auditoría (`detail.speaker_role`, nunca un texto). Si OpenClaw suma tu mensaje al turno de otro (o el de otro al tuyo), en ese turno manda el más restringido.
- Un gateway anterior ignora el campo en el `send` (lo nuevo se añade, §«Versión del protocolo»): el turno queda como sin él. Por HTTP (§16) un gateway anterior responde `422` a un campo que no conoce.
- `/v1/chat/completions` no lo tiene: lo usa Home Assistant, que no tiene roles propios; su mensaje va como sin campo.

> **Incompatibilidad de protocolo — 5.0**
> Un `send` ya no sustituye el turno en curso (antes lo cerraba con `turn_end` `replaced` y abortaba todo lo que corría en la sesión de OpenClaw): espera en la cola. Para cortar y enviar, `"interrupt": true`. Un `send` ya no produce siempre su par `turn_start`/`turn_end`: produce su `message`, y su par llega si su run abre turno (un mensaje que quitas o paras antes de empezar no lo tiene, §5).

`send` es la única forma de enviar un prompt, en cualquier `input_mode`. Desde 5.0 un frame de texto que no es JSON (`hola`) ya no arranca un turno, ni siquiera en modo texto: recibe `INVALID_MESSAGE` (§9) y la sesión continúa.

Un surrogate UTF-16 suelto escapado en `text` (`"\ud800"`, JSON válido pero no UTF-8) se quita antes de enviarlo al orquestador; lo mismo con el último mensaje del usuario en `/v1/chat/completions`, con el texto que llega de OpenClaw y con cualquier mensaje que el gateway te envíe (una transcripción, por ejemplo). Se quita sin sustituto: un emoji que OpenClaw parte entre dos fragmentos no hace que se repita el texto.

### Cancelar turno activo

Si el usuario cancela la respuesta en curso sin lanzar una nueva:

```json
{ "type": "cancel" }
```

Para el turno en curso de la conversación, lo haya iniciado quien lo haya iniciado (otra sesión, otro aparato): todas las sesiones reciben su `turn_end` `cancelled`. Solo se aborta su run; los mensajes pendientes siguen en la cola (también un `send` tuyo enviado justo antes, si había ese turno delante). También corta un push que esté sonando (§10): recibes su `turn_end`. Si no hay turno abierto pero el siguiente mensaje (entregado, o aún `pending`: entre dos turnos OpenClaw ya puede estar corriéndolo) aún no ha empezado su turno, lo para: queda `withdrawn` (sin par). Lo mismo hace un `send` con `"interrupt": true` en ese hueco.

### Quitar un mensaje pendiente (5.0)

Cualquier sesión de la conversación puede quitar un mensaje que aún espera su turno (`message` `pending`, §5), lo enviara quien lo enviara:

```json
{ "type": "withdraw", "message_id": "<id del message>" }
```

El gateway aborta en OpenClaw solo ese mensaje (su run, por su id) y todas las sesiones reciben su `message` con `state: "withdrawn"`. Si el mensaje ya no está pendiente (ya entregado, ya quitado, de otra conversación o desconocido), **no pasa nada** (ni error ni aviso): otra sesión pudo quitarlo o ya le tocó su turno. Sin `message_id` de texto, `INVALID_MESSAGE`.

---

## 5. Recibir tokens de texto

Requiere `"text"` en `output_mode`.

Cada turno consiste en tres mensajes en este orden:

### `turn_start` — inicio de turno

```json
{ "type": "turn_start", "turn_id": "t-1", "turn_seq": 1, "conversation": "0b9d6c1e-…", "origin": "user",
  "by": { "device_id": "salon-tv", "name": "Tele del salón", "self": false } }
```

| Campo | Descripción |
|-------|-------------|
| `turn_id` | Identificador del turno (`t-{N}`, secuencial por sesión desde 1) |
| `turn_seq` | N módulo 65 536 (uint16, no monótono tras el desbordamiento; compáralo por igualdad, no por orden) — es el mismo valor que lleva el header de los frames de audio |
| `conversation` | La conversación del turno (§14). En un turno tuyo, la de la sesión en ese momento (cambia con el día si no elegiste conversación); en un push, la del push, que puede no ser la de la sesión (un recordatorio de la conversación de ayer). `null` en un push de una sesión de OpenClaw que el gateway no conoce. Nuevo en M19 |
| `origin` | `"user"` (lo abrió un `send`, tuyo o de otra sesión de la conversación) o `"push"` (lo abrió el agente, §10). Nuevo en M19 |
| `by` | Quién lo inició: `{"device_id", "name", "self"}` (el aparato que envió el mensaje, su nombre y si es este mismo aparato), o `null` en un push. Nuevo en 5.0 |

### `token` — texto en streaming

```json
{ "type": "token", "turn_id": "t-1", "text": "La capital" }
{ "type": "token", "turn_id": "t-1", "text": " de Francia" }
{ "type": "token", "turn_id": "t-1", "text": " es París." }
```

Los tokens llegan en orden; concaténalos para reconstruir la respuesta completa. El campo `turn_id` permite asociar tokens con su `turn_start` aunque lleguen entrelazados con frames de audio.

Un turno puede traer más de un mensaje de Fogar: si un mensaje pendiente pasa a `delivered` con el turno abierto (OpenClaw lo metió en ese turno), su respuesta sigue en el mismo turno, y ese mensaje nuevo empieza con un token que abre con `"\n\n"`, sin repetir lo ya enviado. (Un turno con herramientas también puede traer `"\n\n"` entre mensajes, pero no siempre.) Un cliente con pantalla puede partir ahí la burbuja y poner el mensaje entregado entre las dos (la web lo hace).

### `turn_end` — fin de turno

```json
{ "type": "turn_end", "turn_id": "t-1", "reason": "done" }
```

Señala que el turno terminó. **Todo turno con `turn_start` recibe exactamente un `turn_end`** en tu socket — también si falla (tras un `error`), si se cancela (`cancel`, un `send` que interrumpe) o si el cierre de sesión lo corta. Desde 5.0 un `send` aceptado produce su `message` (abajo) y su par `turn_start`/`turn_end` cuando su run empieza: dos `send` seguidos dan dos pares, uno detrás del otro (los dos `done`); un mensaje quitado (`withdraw`) o parado antes de empezar no tiene par. Un `send` que OpenClaw no acepta (sin conexión, rechazado) recibe su par con su `error` `TURN_ERROR`, solo en tu sesión. Después del `turn_end` no se envía más audio de ese turno; lo que sigue es la reproducción del audio que ya recibiste (como mucho `AUDIO_LEAD_S`, unos 2 s, por delante del tiempo real).

`reason` (nuevo en M19) dice por qué terminó:

| `reason` | Cuándo |
|---|---|
| `done` | Terminó solo: la respuesta completa (o el push, con su fin) |
| `error` | Falló: va precedido de su `error` `TURN_ERROR` (§9), también un push cuyo agente falla (desde 5.0, #397) |
| `cancelled` | Un `cancel` de cualquier sesión de la conversación (§4), o OpenClaw abortó el run por su cuenta. Un mensaje parado antes de que empiece su run no tiene par: su `message` queda `withdrawn` (5.0) |
| `interrupted` | Un `send` con `interrupt` lo cortó («enviar ahora», también un push; §7). Hablar encima ya no lo produce (5.0). Sustituye al antiguo mensaje `interrupted` |
| `replaced` | Tu sesión pasó a la conversación del día nuevo (§14), o un `send` tuyo que no llegó a la conversación dejó atrás el turno que mostrabas. Desde 5.0 un `send` ya no sustituye el turno en curso |
| `timeout` | `TURN_TIMEOUT_S` sin progreso del orquestador (§13), tras su `error` `turn_timeout` |
| `closed` | La sesión se cierra (o te fuiste) con el turno abierto |

Trata cualquier otro valor como `error`: la lista puede crecer.

**`message_id` (opcional, #465):** el `id` que la respuesta del agente tiene en el historial (`GET /conversations/{id}/messages`), el que acepta `POST …/messages/{message_id}/speech` para escucharla (§16):

```json
{ "type": "turn_end", "turn_id": "t-1", "reason": "done", "message_id": "<id de la respuesta en el historial>" }
```

Va solo si OpenClaw ya guardó la respuesta (con texto) al cerrarse el turno: lo normal en `done`, y puede ir en `cancelled`/`interrupted` si quedó texto guardado. Sin él (no hubo respuesta, o el gateway aún no conocía su id), el campo no va y nunca es un id que dé 404; búscala entonces en el historial. Con varias respuestas en un turno (herramientas, un mensaje absorbido), es la última. Es el mismo en `/ws/stream` y en `/events`.

**`attachments` (opcional, con `reply_attachments` en `features`):** los archivos que Fogar entregó en ese turno, para enseñarlos sin volver a pedir el historial:

```json
{ "type": "turn_end", "turn_id": "t-1", "reason": "done", "message_id": "a7", "attachments": [
  {"message_id": "a7", "index": 0, "name": "informe.pdf", "mime": "application/pdf", "size": 48213}] }
```

- Solo está si hubo archivos. Cada uno es como en el historial (§16, «Archivos en una respuesta») más **`message_id`**, el mensaje que lo lleva: un turno puede dejar archivos en varios, y no siempre en el último. Usa ese, no el `message_id` del turno, que sigue siendo el de la última respuesta **con texto** y no va si Fogar solo mandó un archivo.
- **`turn_end` espera al archivo, como mucho unos 2 s.** OpenClaw lo guarda un momento después de la última palabra (lo normal, menos de medio segundo). Solo esperan los turnos con archivos, y la espera se corta si empieza otro turno. No hay otro aviso, y **el historial manda**.
- **Si a los 2 s no ha llegado**, `turn_end` sale igual y el archivo va como pendiente:

  ```json
  {"message_id": "a7", "index": null, "name": "informe.pdf", "mime": "application/octet-stream", "size": 0, "error": "attachment_pending"}
  ```

  Enseña «El archivo todavía no ha llegado» y **vuelve a pedir el historial a los 12 s**: ahí está ya el archivo o su error definitivo (si aún dijera `attachment_pending`, repite). Sustituye **todos** los archivos de ese `message_id` por los del historial, sin emparejarlos: hasta entonces no hay `index` (OpenClaw puede cambiar el orden y juntar los repetidos), y `mime` y `size` no valen. `name` es el nombre que dio el agente, limpio y sin la ruta (`archivo` si no hay ninguno).
- **`message_id` está siempre, salvo quizá en un `attachment_pending`:** falta si el gateway aún no sabe qué mensaje lo lleva. Enséñalo al final del turno y, al releer, quítalo y pinta lo que traiga el historial.
- Llega igual a todas las sesiones de la conversación y por `/events`, también en un push, con los mismos `message_id` e `index`. Un aparato que no estaba conectado lo ve en el historial.
- En un turno `cancelled`, `interrupted`, `error` o `timeout` van solo los que ya se habían entregado. En `closed` y `replaced` no van: el turno puede seguir para los demás.
- El texto nunca lleva la línea con la que el agente entrega el archivo (la ruta en su servidor): ni en `token`, ni en el historial, ni en un aviso.

**Varias sesiones en una conversación (5.0).** Si la conversación está abierta en otras sesiones a la vez (otra pestaña, otro aparato; §14), cada turno de la conversación llega a cada una con su propio par: su `turn_id` y su `turn_seq` (cada sesión numera los suyos), su `turn_start` y su `turn_end`, y su texto según su `output_mode`. El audio solo suena en la sesión que envió el turno (en un push, en la del dispositivo de avisos, §10). Una sesión que entra con un turno ya en marcha recibe su `turn_start` y, si pide `"text"`, un único `token` con lo que el turno llevaba dicho; después, lo que siga (sin audio). Que una sesión se vaya (o se cierre) a mitad de un turno no lo corta para las demás: recibe su propio `turn_end` (`closed`) y el turno sigue en las otras.

### `message` — los mensajes de la conversación (nuevo en 5.0)

Cada mensaje de usuario que OpenClaw acepta en la conversación llega a **todas** las sesiones adjuntas, también a la que lo envió, con su estado, y otra vez cada vez que cambia:

```json
{ "type": "message", "id": "6f1c…", "conversation": "0b9d6c1e-…", "text": "¿Y mañana?",
  "from": { "source": "device", "device_id": "salon-tv", "name": "Tele del salón", "self": false },
  "state": "pending" }
```

| Campo | Descripción |
|-------|-------------|
| `id` | Id del mensaje (el del run de OpenClaw). Es el `message_id` de `withdraw` (§4) |
| `conversation` | La conversación del mensaje (§14) |
| `text` | Lo que se envió (tal cual llegó, tras quitar surrogates sueltos). `""` si el mensaje solo lleva archivos. Texto del usuario: no lo registres |
| `attachments` | Solo si lleva archivos: `[{index, name, mime, size, width?, height?}]` (§16, «Archivos en un mensaje») |
| `from` | De dónde vino: `source` (`"device"` hoy; puede crecer, trata otro valor como un origen genérico), `device_id`, `name` y `self` (si lo envió este mismo aparato) |
| `state` | `pending` (espera su turno en la cola de OpenClaw), `delivered` (le llegó al agente: empieza su turno, o se lo incorporó al turno en curso) o `withdrawn` (quitado con `withdraw`, o parado antes de empezar) |

Un mensaje sin nada delante llega directamente `delivered`; uno enviado con un turno en curso, `pending`, y después `delivered` (justo antes del `turn_start` de su turno) o `withdrawn`. Si OpenClaw lo incorpora al turno en curso (su modo `steer`, el de por defecto), pasa a `delivered` en cuanto lo incorpora y **no tiene turno propio**: su respuesta llega dentro de ese turno, que sigue siendo de quien lo inició (su `by`, su audio). Como OpenClaw solo avisa de que lo incorporó después de hacerlo, un `withdraw` en ese intervalo puede dejarlo `withdrawn` aunque su respuesta llegue igualmente dentro del turno en curso. `delivered` no es siempre el último estado: un mensaje entregado cuyo run aún no abrió su turno puede pasar a `withdrawn` (un `cancel` o un `send` con `interrupt` sin turno abierto, §4; la petición de `/v1` que lo envió se va). Un pendiente que falla antes de empezar (un error del agente, o una caída del orquestador tras la que ya no está en su cola) no desaparece: pasa a `delivered` y recibe su par con un `error` `TURN_ERROR` (§9). Si el orquestador se cae o se reinicia, un pendiente sigue `pending` mientras vuelve: el gateway espera hasta 45 s a reconectar y otros 30 s a que OpenClaw restaure su cola; si el mensaje reaparece, sigue su curso con su turno; si no, falla así, con `orchestrator_disconnected`. El turno que estaba en marcha falla en el acto con `orchestrator_disconnected`, y OpenClaw puede rehacerlo al volver: llega entonces como un push (§10) con la respuesta entera. Llega por el orden total de tu sesión: antes que el turno que lo responde. Lo que Home Assistant manda por `/v1` a una conversación que tienes abierta también te llega así (`from.device_id`/`name` del cliente de Home Assistant, `self: false`) y su turno es uno más (`turn_start.by` = ese aparato), sin audio para nadie: nunca está `pending`, porque `/v1` espera a que la conversación quede libre antes de enviarlo. Una sesión que se adjunta con mensajes pendientes recibe, tras `ready` (y tras el `turn_start` del turno en curso, si lo hay), un `message` `pending` por cada uno.

### `tool_call` — uso de herramientas del agente (opt-in)

Solo se envía si el cliente tiene el flag `tool_calls_enabled` activado (por defecto `False`, gestionable vía Admin API — ver el [README](../README.md#admin-requiere-x-admin-token)). Cuando el agente invoca una herramienta durante el turno, llegan dos mensajes intercalados con los `token`:

```json
{ "type": "tool_call", "turn_id": "t-1", "phase": "start", "name": "exec", "tool_call_id": "call-1", "args": {"command": "ls"}, "result": null, "is_error": null }
{ "type": "tool_call", "turn_id": "t-1", "phase": "result", "name": "exec", "tool_call_id": "call-1", "args": null, "result": "file.txt", "is_error": false }
```

| Campo | Descripción |
|-------|-------------|
| `turn_id` | Turno al que pertenece (mismo `turn_id` que su `turn_start`) |
| `phase` | `"start"` (la herramienta empieza a ejecutarse) o `"result"` (resultado disponible) |
| `name` | Nombre de la herramienta |
| `tool_call_id` | Identificador único de esta invocación — correlaciona `start` con su `result` |
| `args` | Argumentos pasados a la herramienta (solo en `phase="start"`) |
| `result` | Resultado en texto plano (solo en `phase="result"`) |
| `is_error` | Si la herramienta falló (solo en `phase="result"`) |

No hay un `phase="update"` — OpenClaw emite resultados parciales de streaming que el gateway descarta deliberadamente; solo se reenvían inicio y resultado final. También llegan durante turnos iniciados por el agente (push, ver §10).

### `turn_progress` — en qué está el turno (nuevo, #254)

Solo con `"status"` en `output_mode`. Mientras el agente prepara la respuesta o usa herramientas, el cliente no recibe nada más: con OpenClaw 2026.10.5 el texto llega casi entero al final, y una respuesta con herramientas (Home Assistant, MCP) puede tardar decenas de segundos. `turn_progress` dice en qué está, para que el cliente lo enseñe («Pensando…», «Usando ha_call_service…») o suene algo en lugar de silencio:

```json
{ "type": "turn_progress", "turn_id": "t-1", "phase": "preparing", "tool": null }
{ "type": "turn_progress", "turn_id": "t-1", "phase": "thinking", "tool": null }
{ "type": "turn_progress", "turn_id": "t-1", "phase": "tool", "tool": "ha_call_service" }
{ "type": "turn_progress", "turn_id": "t-1", "phase": "thinking", "tool": null }
```

| Campo | Descripción |
|-------|-------------|
| `turn_id` | Turno al que pertenece (el de su `turn_start`) |
| `phase` | `"preparing"`: el orquestador prepara la ejecución (espacio de trabajo, contexto, memoria). `"thinking"`: el modelo está generando, también al volver de una herramienta. `"tool"`: el agente usa una herramienta |
| `tool` | Con `phase: "tool"`, el **nombre** de la herramienta (con varias a la vez, la última que sigue abierta); `null` en las demás fases y cuando el nombre no es un identificador (`[A-Za-z0-9_.:-]`, hasta 128 caracteres): entonces es «una herramienta». Nunca lleva argumentos ni resultado |

Reglas:

- **Solo dentro de su turno:** llega después de su `turn_start` y antes de su `turn_end`, en el orden total de la sesión, nunca después del `turn_end`. Nada de una ejecución abortada (`cancel`, un `send` con `interrupt`) llega como progreso, ni nada del turno desde que se interrumpe aunque su `turn_end` tarde un momento. Vale igual para un push (§10): si el orquestador contó en qué estaba antes de abrirlo, ese último estado llega justo después de su `turn_start`.
- **Es el estado actual, no un registro:** cada uno sustituye al anterior. Un `token` lo deja obsoleto (el texto ya está llegando; bórralo); puede volver a llegar después de un `token` si el agente usa otra herramienta a media respuesta. Sin un `token` entre medias nunca llega el mismo estado dos veces seguidas, y llega como mucho uno cada 250 ms: si el orquestador encadena herramientas más deprisa, el gateway se salta los intermedios y manda el más reciente (y lo que quedara aplazado al salir un `token` ya no sale).
- **No es una garantía:** un turno puede no traer ninguno (una respuesta inmediata, o un orquestador que no lo cuenta), y no hay uno de cierre: el fin es el `turn_end`.
- **Independiente de `tool_calls_enabled`:** ese flag sigue gobernando el mensaje `tool_call` completo (con `args` y `result`); `turn_progress` solo lleva el nombre, así que llega con el flag desactivado.
- **Vocabulario del gateway:** el gateway traduce lo que cuenta el orquestador (las fases de arranque de OpenClaw y sus eventos de herramienta, ver [`openclaw-protocol.md`](openclaw-protocol.md)) a estas fases; nunca reenvía el texto del orquestador. La lista puede crecer: trata un `phase` que no conozcas como un «trabajando» genérico.

**Por qué esta forma.** Como `turn_start` y `turn_end`, es un mensaje del turno (prefijo `turn_` y su `turn_id`); `phase` es el estado actual y `tool` va siempre presente (`null` si no aplica), como los campos de `tool_call`. Va con `"status"` porque, como `pipeline_event`, cuenta cómo va la sesión sin ser contenido: un cliente que no lo pide (uno mínimo, la tele) no recibe nada nuevo.

> **Cambio aditivo — #254.** Mensaje nuevo, solo para clientes con `"status"` en `output_mode`; nada de lo que ya llegaba cambia. Un cliente que ignora los `type` que no conoce no tiene que hacer nada.

### `turn_step`: los pasos del turno (nuevo, 5.9)

Solo con `"status"` en `output_mode`, como `turn_progress`. Es un registro, no un estado: cada herramienta que usa el agente es un paso con su número, y cada cambio de un paso llega una vez. Con ellos el cliente pinta los pasos de una respuesta (en el panel, cada grupo de pasos en el punto del texto donde ocurrió, plegado, y cada paso se abre para ver su entrada y su salida):

```json
{ "type": "turn_step", "turn_id": "t-1", "step": 1, "name": "web_search", "state": "running", "ms": null, "detail": "tiempo en Madrid", "input": "{\n  \"query\": \"tiempo en Madrid\"\n}", "output": null }
{ "type": "turn_step", "turn_id": "t-1", "step": 2, "name": "exec", "state": "running", "ms": null, "detail": "ls -la", "input": "ls -la", "output": null }
{ "type": "turn_step", "turn_id": "t-1", "step": 1, "name": "web_search", "state": "done", "ms": 1840, "detail": "tiempo en Madrid", "input": "{\n  \"query\": \"tiempo en Madrid\"\n}", "output": "Madrid: 12 °C, despejado…" }
{ "type": "turn_step", "turn_id": "t-1", "step": 2, "name": "exec", "state": "failed", "ms": 2310, "detail": "ls -la", "input": "ls -la", "output": "ls: no such file or directory" }
```

| Campo | Descripción |
|-------|-------------|
| `turn_id` | El turno (el de su `turn_start`) |
| `step` | El número del paso dentro del turno, desde 1, por orden de inicio. Un mensaje con un `step` ya visto actualiza ese paso |
| `name` | El **nombre** de la herramienta, con la misma regla que el `tool` de `turn_progress`; `null` si no es un identificador (el panel dice «Usando una herramienta») |
| `state` | `"running"` (empezó), `"done"` (terminó) o `"failed"` (terminó con error) |
| `ms` | Lo que tardó, en milisegundos, medido por el gateway del inicio al resultado; solo con `done`/`failed`, `null` mientras corre |
| `detail` | Nuevo en 5.10. Lo que hizo la llamada en una línea: el primer texto de sus argumentos por orden de preferencia (`command`, `cmd`, `query`, `q`, `url`, `path`, `file_path`, …), sin saltos de línea y como mucho 200 caracteres; o `null` |
| `input` | Nuevo en 5.10. Sus argumentos: el comando tal cual si solo lleva eso (más `workdir`/`cwd`/`timeout`), si no JSON con sangría de 2; como mucho 4000 caracteres (cortado con «…»); `null` sin argumentos |
| `output` | Nuevo en 5.10. El texto de su resultado (el error, si falló), como mucho 8000 caracteres; `null` mientras corre o si no trae texto. Llega con `done`/`failed` |

Reglas:

- **Solo dentro de su turno**, en el orden total de la sesión. Dos pasos pueden correr a la vez (cada uno con su número).
- **Un paso que sigue `running` al llegar el `turn_end`** no terminó (turno cancelado, error, orquestador caído): enséñalo sin estado final y sin duración.
- **Quien se une a mitad de turno** recibe, justo después del `turn_start`, un `turn_step` por cada paso hasta ese momento, con su estado actual.
- **Como mucho 200 pasos por turno**; los que pasen de ahí no llegan.
- **Independiente de `tool_calls_enabled`**, como `turn_progress`: solo llega a quien puede ver la conversación, igual que su texto. Ese flag sigue gobernando el `tool_call` crudo (con `tool_call_id`, `args` como objeto y `result` entero). Sigue llegando `turn_progress` (solo el nombre) para quien solo quiera el estado actual.
- **Dónde va cada paso** lo decide el cliente: el largo del texto del turno cuando llegó el paso por primera vez (`String.length`). El orquestador vuelca el texto pendiente antes de anunciar una herramienta, así que ese punto es el corte entre lo que dijo antes y lo que dijo después.
- **En el historial** (`GET /conversations/{id}/messages`, §16), cada respuesta del asistente trae sus pasos sin duraciones, porque el orquestador no las guarda: `steps: [{"name", "state", "detail", "input", "output", "at"}]`, con `state` `done` o `failed` y los mismos límites. `at` es dónde ocurrió: el largo, en unidades UTF-16 (el `String.length` de JavaScript), del texto de esa respuesta que había antes; 0 si fue antes de todo el texto.
- **Nada de esto va a un log**: argumentos y resultados solo viajan al cliente.

> **Cambio aditivo — 5.9.** Mensaje nuevo solo para clientes con `"status"`, y un campo nuevo, `steps`, en el historial; nada de lo que ya llegaba cambia.
>
> **Cambio aditivo — 5.10.** `detail`, `input` y `output` en `turn_step` y en los `steps` del historial, y `at` en estos. Quien no los conoce los ignora.

> **Corrección — 5.10.1.** Hasta la 5.10.0 `GET /conversations/{id}/messages` perdía los `steps` por el camino (el modelo de la respuesta no los tenía) y el historial llegaba sin pasos. Desde la 5.10.1 llegan; los mensajes del usuario traen `steps: null`.

### Pseudocódigo de recepción

```python
current_buffer = {}

async for msg in ws:
    if isinstance(msg, str):
        data = json.loads(msg)
        match data["type"]:
            case "ready":
                session_id = data["session_id"]
                agent = data["agent"]
                requested = data["requested_capabilities"]
                live = data["live_capabilities"]

            case "message":
                # 5.0: cada mensaje de la conversación (también el tuyo) y su estado
                show_message(data["id"], data["text"], data["from"], data["state"])

            case "turn_start":
                turn_id = data["turn_id"]
                current_buffer[turn_id] = ""

            case "token":
                turn_id = data["turn_id"]
                current_buffer[turn_id] += data["text"]
                render_streaming(data["text"])

            case "turn_end":
                turn_id = data["turn_id"]
                text = current_buffer.pop(turn_id, "")
                if data["reason"] == "interrupted":
                    clear_current_response_ui()  # antes: el mensaje `interrupted`
                else:
                    on_turn_complete(text)

            case "tool_call":
                # Solo llega si tool_calls_enabled=True para este cliente
                handle_tool_call(data["turn_id"], data["phase"], data["name"], data.get("args"), data.get("result"))

            case "turn_progress":
                # Solo con "status" en output_mode: el estado actual del turno; un token lo deja obsoleto
                show_progress(data["turn_id"], data["phase"], data["tool"])

            case "transcription_partial":
                show_live_transcription(data["text"])

            case "transcription":
                show_final_transcription_for_review(data["text"])

            case "status":
                handle_service_status(data["service"], data["state"])

            case "error":
                handle_error(data["code"], data["message"], data["fatal"])

    elif isinstance(msg, bytes):
        play_audio_frame(msg)
```

### Orden total de mensajes

El gateway entrega todos los mensajes de una sesión en un único **orden total** — el mismo orden en que el gateway los encola internamente (issue #130 S1). Esto garantiza que nunca hay interleaving de mensajes parciales: un `token` completo llega antes del siguiente, un `turn_end` no se mezcla con el `token` anterior. Sin embargo, **`ready` no está garantizado que sea el primer mensaje**: tanto los `status` del health check como un `status` difundido a todas las sesiones por `ClientRegistry` mientras la sesión ya está registrada pero `ready` aún no se ha enviado, pueden preceder a `ready`. Los clientes deben estar preparados para recibir `status` antes de `ready`.

---

## 6. Recibir audio TTS

Requiere `"audio"` en `output_mode`.

Los frames de audio llegan como **mensajes binarios** intercalados con los JSON de control.

### Formato de los frames binarios

```
┌──────────┬──────────────────────┬─────────────────────┐
│  0xA1    │  turn_seq (uint16 BE) │  PCM16 24 kHz       │
│  1 byte  │  2 bytes              │  N bytes            │
└──────────┴──────────────────────┴─────────────────────┘
```

| Parámetro | Valor |
|-----------|-------|
| Magic byte | `0xA1` — identifica frames de audio |
| `turn_seq` | Uint16 big-endian — mismo valor que `turn_start.turn_seq`. Es el contador de turnos módulo 65 536: tras el turno 65 535 vuelve a 0 (el `turn_id` `t-N` no se reinicia), así que compara por igualdad y no asumas que crece siempre |
| Audio | PCM16 signed 16-bit little-endian, 24 000 Hz, 1 canal (mono) |

El `turn_seq` permite descartar audio de turnos anteriores: un frame cuyo `turn_seq` **no coincide** con el del último `turn_start` recibido no es del turno actual. Es módulo 65 536 y no es monótono tras el desbordamiento, así que **no compares "mayor/menor"**: compara por igualdad (o usa `turn_id` en los mensajes JSON).

### Ritmo y tamaño de los frames

El gateway envía el audio a ritmo de reproducción, con ~`AUDIO_LEAD_S` (2 s por defecto) de adelanto, en frames de ≤200 ms (9 600 bytes de PCM). No dependas del tamaño de los frames. `turn_end` llega ~2 s antes de que termine de sonar el audio: es el fin de la respuesta, no del sonido.

### Cómo parsear un frame

```python
def parse_audio_frame(data: bytes):
    if len(data) < 3 or data[0] != 0xA1:
        return None, None  # no es un frame de audio
    turn_seq = (data[1] << 8) | data[2]
    pcm16 = data[3:]
    return turn_seq, pcm16
```

### Pseudocódigo: descartar el audio por turn_seq

```python
current_turn_seq = 0
audio_buffer = bytearray()

async for msg in ws:
    if isinstance(msg, bytes):
        if len(msg) >= 3 and msg[0] == 0xA1:
            frame_seq = (msg[1] << 8) | msg[2]
            pcm16 = msg[3:]
            if frame_seq == current_turn_seq:
                # Audio del turno actual — reproducir. Los frames de otro turno
                # (anterior, ya cancelado) se descartan; nunca compares con > o <.
                audio_player.write(pcm16)

    elif isinstance(msg, str):
        data = json.loads(msg)
        if data["type"] == "turn_start":
            current_turn_seq = data["turn_seq"]
            audio_player.prepare_for_new_turn()
        elif data["type"] == "turn_end" and data["reason"] in ("interrupted", "cancelled"):
            audio_player.stop()
```

> Si el TTS no está disponible, el gateway continúa sin audio — los `token` siguen llegando igualmente. `live_capabilities.tts` en el `ready` te avisa de antemano.

---

## 7. Hablar encima e interrupciones

**El barge-in es cosa del cliente (5.0).** Que el usuario hable mientras el orquestador responde no corta nada en el gateway: ni la transcripción parcial ni la final cierran el turno ni un push, en ninguna sesión. Te llegan como siempre (`transcription_partial`, `transcription`) y la final espera a que tú la envíes con `send`, que entra en la cola de la conversación como cualquier mensaje (§4): con un turno en curso queda `pending` hasta que OpenClaw la recoge.

Qué hace la voz mientras el usuario habla lo decides tú, en local: pausarla, bajarla o callarla al detectar voz (con tu VAD o con las parciales), y seguir o no después. El gateway no lo sabe ni lo necesita: el turno sigue en marcha y su audio sigue llegando; descártalo o guárdalo como quieras.

**Cortar es siempre explícito:**

- **Parar:** `{"type":"cancel"}` (§4) cierra el turno en curso de la conversación para todas las sesiones, con `turn_end` `cancelled`.
- **Enviar ahora:** `send` con `"interrupt": true` (§4) corta el turno en curso (su `turn_end` llega con `reason: "interrupted"`) y envía tu mensaje:

```json
{ "type": "turn_end", "turn_id": "t-1", "reason": "interrupted" }
```

El orden es `turn_end` (t-1, `interrupted`) → `turn_start` (t-2). Desde 5.0, un mensaje tuyo parado antes de que empiece su run no tiene par: su `message` queda `withdrawn` (§5).

> **Incompatibilidad de protocolo — 5.0**
> El gateway ya no hace barge-in: una parcial que pasaba del umbral (`barge_in_min_chars`) cerraba el turno con `turn_end` `interrupted`, y una transcripción final con un turno en curso también lo cortaba; ya no. `barge_in_enabled`/`barge_in_min_chars` desaparecen de la configuración del cliente (API, web y CLI) y `barge_in` de `ready` (§2) y de las etapas de `pipeline_event` (§15). Un cliente de voz que contaba con ese corte debe pausar o callar su voz en local y, si quiere cortar el turno, enviar `cancel` o un `send` con `interrupt`.

> **Incompatibilidad de protocolo — M19**
> El mensaje `{"type":"interrupted","turn_id":...}` **ya no existe**: lo sustituye `turn_end.reason: "interrupted"` del mismo turno. Un cliente que esperaba `interrupted` para parar el audio o limpiar la respuesta debe mirar `reason` en el `turn_end`.

**Un push que está sonando también se corta** (§10): un `send` con `interrupt` y un `cancel` lo cierran igual que a un turno normal. Recibes su `turn_end` (exactamente uno) antes de cualquier otra cosa del turno nuevo, con `reason` `interrupted` o `cancelled`. Un `send` sin `interrupt` no lo corta (5.0): espera a que termine. Su audio deja de llegar. Hablar encima no lo corta: ni la parcial ni la final.

El audio del turno cancelado deja de salir en cuanto el gateway procesa la cancelación, sin esperar a que se libere su TTS, y su `turn_end` tampoco espera a que se cierre la conexión con el servidor de voz; lo que ya estaba en camino (como mucho `AUDIO_LEAD_S` por delante) puede llegar antes del `turn_end`. Nada del turno cancelado llega después de su `turn_end`: ni tokens ni audio, tampoco la respuesta que OpenClaw ya tuviera en camino al abortarlo, que no cierra tu turno siguiente ni vuelve como un push (#285).

Tras un `turn_end` con `reason` `interrupted` o `cancelled`:
- Limpia la UI de la respuesta en curso
- Descarta audio con `turn_seq` del turno cancelado (ya no llegará más)
- El flujo reinicia normalmente — sigue enviando audio

El nuevo turno llegará con un `turn_start` con un `turn_seq` distinto (módulo 65 536, no necesariamente mayor), lo que también activa el descarte de audio del turno anterior a nivel de frame (por igualdad de `turn_seq`).

---

## 8. Estado de servicios

El gateway notifica cambios en el estado de sus microservicios durante la sesión:

```json
{ "type": "status", "service": "tts", "state": "degraded" }
```

Los tres microservicios downstream (orquestador, Transcriber, TTS) tienen reconexión automática con backoff exponencial. Si el orquestador o el transcriber aceptan la conexión y la cortan enseguida (en menos de 10 s), el primer reintento es inmediato (un corte suelto no pierde la frase en curso), pero desde el segundo corte seguido el reintento espera, y esa espera se dobla en cada corte: los pares `reconnecting`/`restored` llegan cada vez más espaciados en vez de en ráfaga, y la espera vuelve a cero en cuanto una conexión aguanta. El vocabulario de conectividad es:

| `state` | Significado |
|---------|-------------|
| `unavailable` | El servicio está caído. Puede o no estar reintentando activamente en segundo plano (ver tabla siguiente). |
| `reconnecting` | Reintentando activamente ahora mismo. |
| `restored` | Volvió a la normalidad tras haber estado `unavailable`/`reconnecting`. |
| `degraded` | Solo para `transcriber` — señal de **calidad**, no de conectividad (silencio prolongado **mientras envías audio**, con `code: "silence"` — con un turno en curso o sin mandar audio, p. ej. sesión persistente en reposo con solo `keepalive`, no se cuenta silencio; buffer lleno, GPU saturada con `code: "gpu_saturated"`, proveedor externo sin capacidad momentánea con `code: "provider_capacity"`, o frase perdida con `code: "phrase_interrupted"`: la conexión con el transcriptor `fogar` se cortó o se estaba reabriendo mientras el usuario hablaba, y el gateway no entrega esa transcripción final (ni sus parciales), que llegaría sin su principio y podría decir lo contrario de lo dicho; pide al usuario que la repita. El audio que mandas mientras se reabre tras la final anterior no se pierde: el gateway lo guarda (hasta 320 KB, unos 5 s de audio Float32 a 16 kHz, sea cual sea el tamaño de tus tramas) y lo pasa a la conexión nueva, así que una frase que empieza ahí llega entera; solo avisa si esa frase termina, con su `end`, antes de que la conexión nueva esté lista, o si no cabe en ese tope (se descarta el audio que ya no cabe, nunca el de frases anteriores). Con el transcriptor `unavailable` no se guarda nada. Con el transcriptor `unavailable` no llega este aviso: ya sabes que no hay transcripción). No forma parte del ciclo unavailable→reconnecting→restored. Cuando la causa es saturación del transcriber (`gpu_saturated` o `provider_capacity`), el aviso de recuperación es `restored`; cuando es el silencio, `restored` con `code: "silence"` en cuanto llega la siguiente transcripción (parcial o final; nuevo en 5.0, #423); el resto de causas de `degraded` no tienen aviso de recuperación. |

Por servicio:

| `service` | Comportamiento e impacto en la sesión |
|-----------|-----------------------------------------|
| `orchestrator` | Reintenta en segundo plano con backoff mientras la sesión está activa. Si cae **antes o durante el handshake** (health check inicial), es el único caso fatal: el gateway cierra el WebSocket con 1011 y nunca llega a enviar `ready` (ver §1). Si cae **durante una sesión ya establecida**, el WebSocket **no se cierra** — solo falla el turno en curso (`error` con `code: "TURN_ERROR"`, `fatal: false`) y **todas** las sesiones conectadas reciben proactivamente `status: {orchestrator, reconnecting}` al caer y `status: {orchestrator, restored}` al volver, incluso si están inactivas en ese momento (no hace falta intentar un turno para enterarte). **Una sola fase de reintento, sin tope (#272):** el gateway reintenta sin parar (backoff exponencial acotado por `ORCHESTRATOR_RECONNECT_MAX_BACKOFF`, 60 s por defecto), así que tras una caída larga el estado sigue siendo `reconnecting` —nunca pasa a `unavailable` por llevar mucho tiempo caído— y se recibe un único `restored` al recuperarse. Una sesión que se abre mientras OpenClaw está caído no llega a `ready`: el health check inicial falla y se cierra con 1011 (ver §1), así que `unavailable` no se envía nunca para el orquestador. Ese intento fallido (y un `send` que recibe `orchestrator_unavailable`) hace que el gateway reintente OpenClaw en el acto en vez de terminar su espera de backoff (como mucho una vez cada 2 s): con OpenClaw de vuelta, el gateway reconecta con el siguiente de esos intentos en vez de hasta 60 s después, las sesiones abiertas reciben `restored` y el siguiente reintento del aparato recibe `ready`. El intento en sí sigue recibiendo su 1011. `GET /ready` responde 503 mientras OpenClaw esté caído, sea cual sea el tiempo transcurrido. |
| `transcriber` | Una sesión STT por sesión de audio (con el proveedor `fogar`, una conexión a fogar-transcriber); reconecta en segundo plano, también cuando el transcriptor cierra la conexión limpiamente (1000/1001, p. ej. al reiniciarse): recibes `reconnecting` y luego `restored`. Si el transcriptor deja de leer el audio (proceso colgado, o su máquina caída con la conexión aún abierta), el gateway corta esa conexión a los 5 s de no poder entregarle audio y reconecta igual (`reconnecting`; con el proveedor `fogar` la frase en curso se da por perdida y se avisa con `phrase_interrupted`): tus `cancel`, `send` y `end` se atienden como mucho con ese retraso, nunca se quedan sin respuesta. `unavailable` significa que no hay transcripción automática — puedes seguir enviando texto con `send`. Puede llegar desde el arranque mismo de la sesión (ver nota en §1) o en cualquier punto intermedio. Nunca cierra la sesión. |
| `tts` | Sin conexión persistente — TTS se reconstruye en cada turno por diseño. `reconnecting`/`unavailable` aquí significa "el último intento falló y el siguiente turno con audio puede fallar también hasta que pase el backoff" — no hay un reintento en segundo plano independiente del propio turno. Los `token` de texto siguen llegando igual; solo falta el audio. Si el TTS se cae a mitad de una respuesta, el audio que ya llegó sigue sonando y el resto de esa respuesta va solo en texto, sin `status` (el siguiente turno con audio lo detecta al conectar). |

Los mensajes de estado también pueden incluir `code` y `message` con detalles adicionales. `message` es siempre un texto fijo del gateway (hoy, el mismo `code`), nunca el texto que mande el proveedor de voz:

```json
{
  "type": "status",
  "service": "transcriber",
  "state": "degraded",
  "code": "buffer_full",
  "message": "buffer_full"
}
```

---

## 9. Mensajes de error

Los errores llegan independientemente de `output_mode`:

```json
{
  "type": "error",
  "code": "TURN_ERROR",
  "message": "orchestrator_unavailable",
  "fatal": false,
  "turn_id": "t-2"
}
```

| Campo | Tipo | Descripción |
|-------|------|-------------|
| `code` | string | Código de error (ver tabla abajo) |
| `message` | string | Descripción legible |
| `fatal` | bool | Si `true`, el gateway cierra la sesión inmediatamente después |
| `turn_id` | string | Presente solo si el error está ligado a un turno concreto |

### Códigos de error

> **Nota de precisión:** en la implementación actual, los únicos códigos que el gateway envía de verdad como mensaje `{"type":"error",...}` son `TURN_ERROR` (fallo dentro de un turno ya en marcha) e `INVALID_MESSAGE` (mensaje del cliente mal formado), ambos con `fatal: false`. Los fallos de handshake (`token` inválida, agente inexistente, orquestador no disponible al arrancar) **no** se comunican con un mensaje `error` previo — el gateway cierra directamente el WebSocket con el código y `reason` de la tabla de la §1. La tabla siguiente documenta la intención original del formato `code`/`fatal`; trátala como referencia de forma, no como lista exhaustiva de códigos que verás en producción hoy.

| Código | Fatal | Cuándo ocurre |
|--------|-------|---------------|
| `TURN_ERROR` | false | Fallo en un turno concreto (orquestador caído/reconectando durante una sesión activa, **o** el turno se cuelga sin progreso — `message: "turn_timeout"`, ver §13); la sesión continúa |
| `INVALID_MESSAGE` | false | Frame de texto del cliente que no es un objeto JSON: texto plano (`hola`), `42`, `[1]`, `"s"`, `true`, `null`; o `send` con `text` que no es cadena (#215). Vale en cualquier `input_mode`: desde 5.0 el texto plano ya no es un prompt (#408), los prompts van en `{"type":"send","text":...}`. La sesión continúa; el mensaje se ignora |
| `AUTH_FAILED` | true | Documentado para `token` inválida o inactiva — en la práctica se señaliza cerrando el WS con 4010, sin este mensaje previo |
| `AGENT_NOT_FOUND` | true | Documentado para agente inexistente — en la práctica se señaliza cerrando el WS con 4021 (o 4020 si no está permitido), sin este mensaje previo |
| `ORCHESTRATOR_UNAVAILABLE` | true | Documentado para orquestador no disponible al iniciar — en la práctica se señaliza cerrando el WS con 1011, sin este mensaje previo |
| `TTS_UNAVAILABLE` | false | Documentado para TTS caído — en la práctica ver `status: {tts, unavailable}` (§8), no este código |
| `TRANSCRIBER_UNAVAILABLE` | false | Documentado para Transcriber caído — en la práctica ver `status: {transcriber, unavailable}` (§8), no este código |
| `INTERNAL_ERROR` | true/false | Reservado para error inesperado; no confirmado en el código actual |

#### Valores de `message` de `TURN_ERROR` (estables — #228)

El `message` de un `TURN_ERROR` es siempre uno de estos códigos fijos, nunca el texto de una excepción ni un texto interno de OpenClaw (que se queda en el servidor, y ni siquiera en sus logs). Los mismos códigos llegan a los llamadores de `/v1/chat/completions` (`{"error": "<código>"}` con 502, o `error.message` dentro del flujo SSE). Cualquier otro fallo interno inesperado en `/v1` llega como `internal_error`.

| `message` | Cuándo |
|---|---|
| `orchestrator_unavailable` | El orquestador (OpenClaw) no está conectado o está reconectando al empezar el turno |
| `message_too_large` | El mensaje, con sus archivos, no cabe en lo que OpenClaw acepta de una vez; no se envió. Por HTTP es un `413` |
| `orchestrator_send_failed` | El gateway no pudo escribir la petición del turno al orquestador (conexión rota) |
| `orchestrator_error` | OpenClaw rechazó el turno (`res` con `ok:false`), el agente falló después de aceptarlo sin una causa de las de abajo, o falló algo interno en el camino hacia él |
| `orchestrator_auth_failed` | El agente falló porque OpenClaw no pudo autenticarse con el proveedor del modelo (clave caducada, inválida o sin permiso). Lo arregla quien administra OpenClaw, no reintentar |
| `orchestrator_model_unavailable` | El modelo del agente no existe o no está disponible, y no quedó ningún modelo de respaldo |
| `orchestrator_rate_limited` | El proveedor del modelo limitó las peticiones, está sobrecargado o sin saldo/cuota. Puede funcionar más tarde |
| `orchestrator_timeout` | El modelo o el agente tardó demasiado y OpenClaw cortó el turno (distinto de `turn_timeout`, que corta el gateway) |
| `orchestrator_agent_unavailable` | El agente de la conversación ya no está disponible para este dispositivo (lo sacaron de su lista de agentes permitidos). El gateway lo decide antes de enviar nada a OpenClaw |
| `guest_not_allowed` | El mensaje de un invitado (`speaker_role` §4) en la conversación privada de la persona del aparato: no es suya, así que no se envía nada a OpenClaw. Quien no es invitado sigue hablando ahí; un invitado, en la conversación del hogar |
| `orchestrator_not_isolated` | Solo en la conversación del hogar: OpenClaw deja que un agente lea o escriba en otras conversaciones (`tools.sessions.visibility` no es `self`; o lo es, pero con `tools.agentToAgent` encendido algún agente tiene su lista `tools.agentToAgent.send`; o `self` está guardado y OpenClaw aún no lo ha aplicado, si antes no aislaba), así que el gateway no envía nada a OpenClaw. Lo arregla un admin («Separar a los agentes entre sí» en el panel, o la configuración de OpenClaw); el siguiente mensaje ya va. Las conversaciones privadas siguen. No reintentar en bucle |
| `orchestrator_isolation_unknown` | Solo en la conversación del hogar: el gateway no pudo leer la configuración de OpenClaw para saber si aísla las conversaciones (una versión que no la da, una respuesta rara, un fallo al leerla, una lectura que no contesta a tiempo) y no tiene una lectura anterior que lo dijera (o OpenClaw avisó de un cambio después), y ante la duda no envía nada. Lo mira quien administra OpenClaw |
| `command_not_permitted` | El mensaje es algo que OpenClaw tomaría por una orden suya (las que empiezan por `/` o `!`, como `/new`, `/model …` o `/approve …`, o por la palabra `approve`, también en «Approve the plan»). Solo sale de quien puede decidir aprobaciones de riesgo alto en esa conversación (`approvals.resolve.sensitive`: un admin o el dueño con `home:admin`, como en `POST /approvals/{id}` §20), nunca de un invitado (`speaker_role` §4) ni de un aparato del hogar; el gateway no envía nada a OpenClaw. Para hablar de una orden, escríbela después de alguna palabra («qué hace /new»). No reintentar |
| `orchestrator_disconnected` | La conexión con el orquestador se cerró con el turno en vuelo |
| `turn_timeout` | El orquestador no mandó nada durante `TURN_TIMEOUT_S` (§13); también en un push (§10). En `/v1`, también si la conversación no quedó libre para enviar su mensaje en `TURN_TIMEOUT_S` |
| `turn_overflow` | El gateway no pudo procesar los eventos del turno al ritmo de llegada (§13). Desde 5.0 ya no se envía: ese caso es `internal_error` (trata `turn_overflow` como `turn_timeout` si lo ves) |
| `turn_in_progress` | Ya no se envía desde 5.0: un `send` con un turno en curso espera en la cola (§4) y una petición de `/v1` con otra en curso espera a que termine (antes, HTTP 409) |
| `turn_cancelled` | Solo `/v1` (HTTP 502, nuevo en 5.0): otro aparato paró su turno (`cancel`, o un `send` con `interrupt`) o el gateway se apagaba antes de terminar la respuesta |
| `conversation_deleting` | Eliminaron la conversación mientras tu mensaje esperaba: no se envió (§14, «Eliminar conversaciones»). En una sesión en la conversación del día, el siguiente ya va a la nueva |
| `turn_absorbed` | Solo `/v1` (HTTP 502, nuevo en 5.0): OpenClaw incorporó su mensaje a otro turno que empezó a la vez (un push), así que no hubo respuesta propia. Puede reintentarse |
| `session_revoked` | Solo `/v1` con `stream: true`: su aparato se retiró, se desactivó o cambió de clave a mitad de la respuesta; no llega nada más del agente y su run se aborta (sin stream, `401`). Hay que volver a emparejar |

**Desde 5.0 (#397)** los cinco códigos `orchestrator_auth_failed`, `orchestrator_model_unavailable`, `orchestrator_rate_limited`, `orchestrator_timeout` y `orchestrator_agent_unavailable` sustituyen a `orchestrator_error` cuando el gateway sabe la causa: los cuatro primeros salen solo de campos estructurales de OpenClaw (nunca de su texto), el último de la política de agentes del propio gateway (como `orchestrator_not_isolated` y `orchestrator_isolation_unknown`, que también deciden antes de enviar nada). Cualquier otro código que no conozcas trátalo como `orchestrator_error`. Un push cuyo agente falla también recibe su `TURN_ERROR` antes del `turn_end` (`reason: "error"`).

**Cambio de contrato (#228):** antes, `message` podía ser `send failed: <texto de la excepción>`, `not connected`, el `error` crudo de OpenClaw (p. ej. `{'code': ..., 'message': ...}`) o el `str(e)` de una excepción interna. Si tu cliente comparaba esos textos, usa los códigos de la tabla.

Si `fatal: true`, no envíes más mensajes — el servidor cerrará la conexión WS inmediatamente.

### Cierres por conversación (M19)

Los fallos de conversación no llegan como `error`: el gateway cierra el WebSocket con uno de estos códigos (41xx, §13). Ninguno invalida la `token`.

| Código | `reason` | Cuándo | Qué hacer |
|---|---|---|---|
| 4100 | `conversation not found` | En el handshake: el id de `conversation` no existe, es de otro cliente o es común con un agente que no puedes usar | Olvida ese id; conecta sin `conversation` (la del día) o con `"new"` |
| 4101 | `conversation agent mismatch` | En el handshake: `agent` no es el de la conversación pedida | No mandes `agent` al retomar una conversación |
| 4102 | `conversation opened elsewhere` | **Retirado en la 5.0, no se reutiliza.** Una conversación puede estar abierta en varias sesiones a la vez (§14): abrirla en otra ya no cierra ninguna | — (si lo recibes, es de un gateway anterior a la 5.0) |

> **Incompatibilidad de protocolo — 5.0**
> El 4102 (`conversation opened elsewhere`) desaparece: abrir una conversación en otra sesión (otra pestaña, otro aparato, una reconexión que gana la carrera al socket viejo) ya no cierra la anterior. Las dos siguen abiertas, cada una con su par de cada turno (§5, §14). Un cliente que no reconectaba solo tras un 4102 puede quitar ese caso; uno que abría cada pestaña en su propia conversación para no echarse puede dejar de hacerlo.

---

## 10. Turns iniciados por el agente (push)

OpenClaw puede iniciar turnos proactivamente sin que el usuario haya enviado nada (notificaciones, recordatorios, alertas). El gateway los entrega al cliente con el mismo protocolo que un turno normal:

```json
{ "type": "turn_start", "turn_id": "t-3", "turn_seq": 3, "conversation": "0b9d6c1e-…", "origin": "push" }
{ "type": "token", "turn_id": "t-3", "text": "Recuerda que tienes una reunión en 5 minutos." }
// Si audio en output_mode: [0xA1][0x00][0x03][PCM16...]
{ "type": "turn_end", "turn_id": "t-3", "reason": "done" }
```

`origin: "push"` lo distingue de un turno tuyo, y `conversation` dice de qué conversación es (puede no ser la tuya, abajo).

**A quién llega (5.0).** Cada conversación tiene un **dispositivo de avisos**: el de su dueña si es privada (`PATCH /auth/me`), el del hogar si es común (`PATCH /home`; ver el [README](../README.md)). Solo cuenta mientras está activo, no retirado, en el mismo hogar y, si es personal, con su persona activa; si no, la conversación no tiene dispositivo de avisos. Cerrar sesión en un aparato con `installation_id` no pierde la elección, la tuya ni la del hogar: vuelve a valer cuando inicia sesión otra vez.

- **El texto** llega a todas las sesiones que tienen abierta su conversación y pueden verla, cada una con su par (§14). Si no hay ninguna, llega a la sesión del dispositivo de avisos, si está conectado; si el push suena en ella (abajo), también le llega aunque haya otras.
- **El audio** suena solo en la sesión del dispositivo de avisos, si está conectado y su `output_mode` lleva `audio`, tenga o no abierta esa conversación. Ninguna otra sesión recibe el audio de un push. Sin dispositivo de avisos, un push no suena en ningún sitio.
- **La sesión del dispositivo de avisos** es la que tiene abierta esa conversación; si no hay, la más reciente de ese aparato.
- Si no llega a nadie (nadie la tiene abierta y no hay dispositivo de avisos conectado), se descarta como antes: no hay `turn_start`, y el run sigue en OpenClaw (queda en el historial).
- Un turno de una sesión de OpenClaw que no es de ninguna conversación de Fogar (un cron, otros canales, la de Home Assistant sin Bearer) no llega a ningún cliente.
- Un push de una conversación privada nunca llega a un dispositivo del hogar ni a uno de otra persona, ni el texto ni el audio.

**Un push de otra conversación.** Si eres el dispositivo de avisos y tu sesión está en otra conversación (la tele ya en la de hoy y un recordatorio de la de ayer), el push te llega con `conversation` = la suya. Tu sesión no se adjunta a esa conversación: recibe ese turno y nada más (ni sus `message` ni sus otros turnos). Se pinta como cualquier push, con tu propio `turn_id`/`turn_seq`, y llega **en cola, detrás del turno que tengas abierto**, nunca encima: su `turn_start` sale después del `turn_end` de ese turno; y un turno de tu conversación que empiece mientras ese push está abierto espera, igual, a su `turn_end` (#202). Un `cancel` tuyo mientras lo muestras corta **solo tu copia** (`turn_end` `cancelled`; no estás en esa conversación, así que no lo paras para nadie ni lo abortas en OpenClaw); un `send` con `interrupt`, también, y además descarta los push de otras conversaciones que aún esperaban (no te llega nada de ellos), para que tu respuesta no espere detrás. Nunca recibes un push antes de tu `ready`, y uno de una conversación de Fogar solo (no de otras claves, como la de Home Assistant sin Bearer). Si se corta en su conversación (un `cancel` de otra sesión, su `TURN_TIMEOUT_S`) o tu sesión se cierra, recibes su `turn_end` como el de cualquier turno.

Un push que llega mientras suena una respuesta tuya se entrega después del `turn_end` de esa respuesta, nunca encima (los pushes siguientes esperan en orden). Lo mismo entre conversaciones: los push de otras conversaciones que te tocan esperan, en orden, a que se cierre el que tienes abierto.

Al revés, cortar el push es explícito: si el cliente envía un `cancel` o un `send` con `interrupt` mientras un push está abierto (hablar encima no lo corta, §7; un `send` sin `interrupt` espera a que termine), el gateway para su audio, te envía su `turn_end` (y a todas las sesiones de la conversación) y lo aborta en OpenClaw: solo su run, por su id (un push sin id solo se corta en el gateway). Solo después arranca el turno del usuario, así que nunca hay dos turnos abiertos a la vez (#202). Lo que quedara de ese push no llega.

Un push puede traer todo su texto al final, justo antes de su `turn_end`: un recordatorio de OpenClaw (cron) no manda el texto mientras lo genera, y el gateway espera hasta 3 s tras el fin del agente a que llegue. Un push que termina sin texto tarda esos 3 s en recibir su `turn_end`.

Un push tiene el mismo tope que un turno normal: si OpenClaw lo abre y deja de mandar nada durante `TURN_TIMEOUT_S` (sin su fin), el gateway lo cierra con `{"type":"error","code":"TURN_ERROR","message":"turn_timeout","fatal":false,"turn_id":...}` y su `turn_end` (en todas las sesiones de la conversación), y aborta en OpenClaw su run, solo ese (#286). El siguiente push abre su propio `turn_start`.

El cliente no necesita distinguirlos de los turnos normales — el `turn_id` y `turn_seq` siguen la misma secuencia (si quiere, `origin` lo dice). Si `tool_calls_enabled` está activo, también pueden llegar mensajes `tool_call` (§5) intercalados; con `"status"` en `output_mode`, `turn_progress` (§5).

> **`push_enabled` (por defecto `True`, configurable por admin):** si tu `token` tiene este flag desactivado, no recibirás **ningún** mensaje de un turno iniciado por el agente — ni `turn_start`, ni `token`, ni audio, ni `tool_call` — para esa sesión. No hay ninguna señal explícita de que se haya suprimido un push; es indistinguible de que OpenClaw simplemente no haya iniciado ninguno. Si tu integración depende de notificaciones proactivas, confirma con el admin que `push_enabled=True` para tu cliente. Desde 5.0 un `send` tuyo no corta el push que esté en curso en la conversación aunque no lo recibas: espera a que termine; con `"interrupt": true`, sí lo corta (y lo aborta en OpenClaw).

> **Garantía de un único par por respuesta (issue #84):** cuando el agente hace tool use o razonamiento multi-paso, OpenClaw puede emitir varios eventos internos de inicio/fin para una sola respuesta LLM. El gateway los colapsa siempre en exactamente **un** `turn_start`/`turn_end` de cara al cliente — nunca verás duplicados. Si tu cliente implementó algún workaround para deduplicar `turn_end` repetidos (grace period, etc.) porque llegaban 2-3 veces por turno, ya no hace falta; puedes simplificarlo o quitarlo con seguridad.

> **Coordinación con turnos normales (issue #112):** si ya hay un turno normal en curso (uno que
> tú mismo iniciaste con `send`), ningún evento `agent` interno de OpenClaw para esa misma sesión
> abrirá un `turn_start` de push superpuesto al tuyo — el contenido de ese turno (tokens,
> `tool_call`) te sigue llegando con normalidad dentro del turno que ya tenías abierto. Si un
> turno de push ya estaba en curso *antes* de que empezaras el tuyo, tu `send` espera a que
> termine (5.0); con `interrupt` lo corta: su `turn_end` llega antes del `turn_start` de tu turno.

---

## 11. Modos de operación

### Chat de texto puro

Los prompts van siempre en mensajes `send`; un frame que no es JSON recibe `INVALID_MESSAGE` (§4, §9).

```json
// Handshake
{ "token": "...", "protocol": 5, "input_mode": "text", "output_mode": ["text"] }

// Enviar pregunta
{ "type": "send", "text": "¿Qué tiempo hace en Madrid?" }

// Recibir respuesta
{ "type": "turn_start", "turn_id": "t-1", "turn_seq": 1 }
{ "type": "token", "turn_id": "t-1", "text": "En Madrid " }
{ "type": "token", "turn_id": "t-1", "text": "hace sol." }
{ "type": "turn_end", "turn_id": "t-1" }
```

### Asistente de voz completo (cliente de voz de Mac y Android, app móvil; ESP32 planificado)

```json
// Handshake
{ "token": "...", "protocol": 5, "input_mode": "audio", "output_mode": ["audio", "text", "status"] }
```

Flujo: envía PCM Float32 → recibe parciales → envía `end` → recibe `transcription` → envías `send` → recibes `turn_start` + `token` + frames binarios + `turn_end`.

### Voz de entrada, texto de salida

```json
// Handshake
{ "token": "...", "protocol": 5, "input_mode": "audio", "output_mode": ["text"] }
```

El transcriptor funciona normalmente pero no se activa TTS. Útil para clientes que quieren transcripción + tokens de texto sin reproducción de audio.

### Texto de entrada, audio de salida

```json
// Handshake
{ "token": "...", "protocol": 5, "input_mode": "text", "output_mode": ["text", "audio"] }
```

El cliente escribe; el gateway sintetiza audio con el texto de la respuesta.

---

## 12. Referencia completa de mensajes

### Cliente → Gateway

| Mensaje | Formato | Cuándo |
|---------|---------|--------|
| Handshake | `{"token":"...","protocol":5,"input_mode":"...","output_mode":[...],"agent":"...","conversation":"...","capabilities":[...]}` | Primer mensaje, obligatorio |
| Fin de audio | `{"type":"end"}` | `input_mode="audio"` — usuario termina de hablar |
| Enviar texto | `{"type":"send","text":"...","interrupt":true?,"dictation_id":"..."?,"speaker_role":"guest\|member\|admin"?}` | Envía texto al orquestador: con un turno en curso espera en la cola; `interrupt: true` corta antes el turno en curso (§4) |
| Quitar un mensaje | `{"type":"withdraw","message_id":"..."}` | Quita un mensaje `pending` de la conversación, de quien sea (§4). Nuevo en 5.0 |
| Cancelar turno | `{"type":"cancel"}` | Para el turno en curso de la conversación, lo iniciara quien lo iniciara (o el push que suena, §10), sin iniciar uno nuevo |
| Frame de audio | bytes PCM Float32 16 kHz sin header | `input_mode="audio"` |
| Otro `type` (p. ej. `{"type":"keepalive"}`) | `{"type":"..."}` | Se ignora, pero cuenta como actividad para `IDLE_TIMEOUT_S` (§13) |

### Gateway → Cliente

#### Mensajes JSON

| Tipo | Formato | Cuándo |
|------|---------|--------|
| `ready` | `{"type":"ready","protocol":5,"session_id":"...","agent":"...","conversation":{"id":"...","agent":"..."},"input_mode":"...","output_mode":[...],"requested_capabilities":{...},"live_capabilities":{...}}` | Tras handshake exitoso; puede ir precedido de `status` |
| `turn_start` | `{"type":"turn_start","turn_id":"t-N","turn_seq":N mod 65536,"conversation":"..."\|null,"origin":"user"\|"push","by":{"device_id":"...","name":"...","self":bool}\|null}` | Inicio de cada turno |
| `message` | `{"type":"message","id":"...","conversation":"...","text":"...","from":{"source":"device","device_id":"...","name":"...","self":bool},"state":"pending"\|"delivered"\|"withdrawn"}` | Cada mensaje de usuario aceptado de la conversación y cada cambio de su estado, a todas las sesiones (§5). Nuevo en 5.0 |
| `token` | `{"type":"token","turn_id":"t-N","text":"..."}` | `"text"` en `output_mode` — tokens en streaming |
| `turn_end` | `{"type":"turn_end","turn_id":"t-N","reason":"done"\|"error"\|"cancelled"\|"interrupted"\|"replaced"\|"timeout"\|"closed","message_id"?:"…","attachments"?:[{"message_id"?:"…","index":N\|null,"name":"…","mime":"…","size":N,"width"?:N,"height"?:N,"error"?:"…"}]}` | Fin de cada turno (§5); `message_id`, el de la respuesta en el historial, si se conoce (#465); `attachments`, los archivos que entregó, si los hay |
| `tool_call` | `{"type":"tool_call","turn_id":"t-N","phase":"start"\|"result","name":"...","tool_call_id":"...","args":{...}\|null,"result":"..."\|null,"is_error":bool\|null}` | Solo si `tool_calls_enabled=True` para el cliente — uso de herramientas del agente |
| `turn_progress` | `{"type":"turn_progress","turn_id":"t-N","phase":"preparing"\|"thinking"\|"tool","tool":"..."\|null}` | Solo con `"status"` en `output_mode`: en qué está el turno mientras no llega texto (§5). Nuevo en #254 |
| `turn_step` | `{"type":"turn_step","turn_id":"t-N","step":1,"name":"..."\|null,"state":"running"\|"done"\|"failed","ms":1840\|null,"detail":"..."\|null,"input":"..."\|null,"output":"..."\|null}` | Solo con `"status"` en `output_mode`: cada paso (herramienta) del turno, su cambio, lo que hizo y lo que devolvió (§5). Nuevo en 5.9; `detail`/`input`/`output` en 5.10 |
| `transcription_partial` | `{"type":"transcription_partial","text":"..."}` | `input_mode="audio"` — parciales en tiempo real |
| `transcription` | `{"type":"transcription","text":"...","applied_replacements"?:["r12"]}` | `input_mode="audio"` — the final transcription, it waits for `send`. If the transcriber reconnects in the middle of a phrase (or the whole phrase falls while it reopens after the previous one), that final does not arrive and a `status` `transcriber` `degraded` with `code: "phrase_interrupted"` arrives instead (§8). `applied_replacements` is optional and additive: ids (`r<n>`) of the person's or household's replacement rules (`/me/vocabulary/replacements`) that changed this text, each once; absent when none did (and always with ElevenLabs or `off`). `dictation_id` is optional and additive too (§16, «Learning»): the opaque id of the dictation this text belongs to, which you may send back with the message you make from it; absent with ElevenLabs, `off` or a device with no person. Ignore ids and fields you do not know |
| `status` | `{"type":"status","service":"...","state":"..."}` | Cambio de estado de un microservicio |
| `error` | `{"type":"error","code":"...","message":"...","fatal":bool,"turn_id":"..."}` | Error (turno o sesión) |
| `pipeline_event` | `{"type":"pipeline_event","stage":"...","elapsed_ms":N,"turn":N}` | Solo con `"status"` en `output_mode`: cada etapa del pipeline con los ms desde la etapa anterior (§15). Diagnóstico; no lleva texto |
| `approval_requested` | `{"type":"approval_requested","id":"...","conversation":"...","kind":"exec"\|"plugin","title":"...","summary":"...","risk":"normal"\|"high","expires_at":"ISO 8601"}` | OpenClaw asks permission for a command or a plugin in an open conversation (§20). Also via `/events` |
| `approval_resolved` | `{"type":"approval_resolved","id":"...","conversation":"...","decision":"approved"\|"denied"\|"expired"\|"resolved","by":"..."\|null}` | That approval was closed (§20). Also via `/events` |

#### Frames binarios de audio

```
[0xA1][turn_seq uint16 BE][PCM16 24kHz LE mono]
```

Llegan entrelazados con los mensajes JSON. Identifica audio por el magic byte `0xA1` en el primer byte.

---

## 13. Timeouts y cierre de sesión

**Nuevo — issue #115 (v1.17.0).** El gateway acota cuatro esperas que antes eran indefinidas. Tres son visibles en el wire; la cuarta (hoy `SESSION_TEARDOWN_S`, #221) es puramente interna. **Nuevo — issue #130 (S3a).** Se añade una quinta, `PUSH_TTS_DRAIN_TIMEOUT_S`, que en el wire solo se nota como audio de un turno de push que se corta. **Nuevo — issue #130 (S2).** Se añade una sexta, `CLIENT_SEND_TIMEOUT_S` (última fila): si tu socket drena por debajo del ritmo al que el gateway escribe (un cliente parado, o uno que lee demasiado despacio), el gateway te cierra con el código **1013** (`client too slow`). Un cliente que lee a un ritmo razonable no se ve afectado: en la práctica solo ocurre si tu socket se queda parado o si hay más datos en vuelo que los buffers del sistema (varios MB, más de ~2 minutos de audio TTS enviado de golpe).

| Deadline | Valor por defecto | Qué provoca | Cómo lo ves |
|---|---|---|---|
| `HANDSHAKE_TIMEOUT_S` | 5s | No mandas el JSON de handshake a tiempo | Cierre WS 4900 (ver §1) |
| `TURN_TIMEOUT_S` | 120s, **idle-reset** | El orquestador deja de mandar nada durante un turno ya en marcha, normal o push (cuelgue real, no duración total) | `{"type":"error","code":"TURN_ERROR","message":"turn_timeout","fatal":false,"turn_id":"..."}` (ver §9) — la sesión sigue viva, solo ese turno se aborta |
| `TURN_QUEUE_MAX` | 1000 eventos | Eventos del orquestador que la conversación retiene mientras espera el ack de un `send` o a que se cierre el turno abierto; es un fallo interno raro, no depende de tu lectura del socket | Desde 5.0, el run que no cabe falla con `TURN_ERROR` `internal_error` (abre y cierra su turno, `reason: "error"`) y se aborta en OpenClaw, solo él; el fin de un push nunca se descarta. Antes, `TURN_ERROR` `turn_overflow` |
| `IDLE_TIMEOUT_S` | 300s (5 min) | No mandas **ningún** mensaje (ni audio ni texto) durante ese tiempo | Cierre WS con código 1000 (`session ended`), **sin ningún mensaje de error o aviso previo** |
| `silence_timeout_s` (por cliente, default 2 s) | ~2 s con el default | Mientras envías audio, el transcriptor no devuelve nada durante más de `silence_timeout_s`. No cuenta con un turno en curso ni sin audio entrante | Un solo `status` `transcriber` `degraded` (`code: "silence"`) por tramo de silencio, y su `restored` (mismo `code`) con la siguiente transcripción; **la sesión sigue abierta** (no se cierra nunca por silencio). El aviso se rearma tras una transcripción nueva, un turno, una pausa en el audio o una reconexión del transcriptor |
| `SESSION_REVALIDATE_INTERVAL_S` | 10s | Tu cliente se borra, se desactiva o se le rota la `token` con la sesión abierta; o su `allowed_agents` deja de incluir el agente de la conversación; o pierde `conversations:write` | Cierre WS 4200 (4020 si es el agente, 4011 si es el permiso) en la siguiente revalidación; antes recibes el `turn_end` (`closed`) del turno en curso, que sigue en el canal (§14) |
| `SESSION_TEARDOWN_S` | 5s | Interno — tope de cada paso cuando el gateway cierra una sesión (cerrar tu copia del turno en curso, cerrar servicios, mandarte los últimos mensajes). Sustituye a `SHUTDOWN_DRAIN_S`, que ya no se acepta | Ninguno directo. Un turno en curso **no se espera**: recibes su `turn_end` (`closed`) si el socket sigue abierto y el turno sigue en el canal de la conversación (§14; ver «Cierre de la sesión por el gateway» abajo) |
| `PUSH_TTS_DRAIN_TIMEOUT_S` | 30s, **sin progreso** | El TTS de un turno de push (iniciado por el agente) lleva 30s sin producir audio tras el `end` del agente (se reinicia con cada trozo, así que un push largo sonando a ritmo no se corta) | El audio restante de ese push se corta, el TTS se cierra y el `turn_end` se envía igualmente — la sesión sigue viva. Con el mismo tope se acotan las escrituras de texto al TTS de push y su `end()`: si vencen, el resto de ese push llega solo como `token` de texto, sin más audio, y el `turn_end` se envía igualmente. En los turnos normales el mismo tope acota cada operación con el TTS, y la espera del audio cuenta como tiempo **sin progreso** (se reinicia con cada chunk): si vence, el turno sigue solo con texto y también recibe su `turn_end` |
| `CLIENT_SEND_TIMEOUT_S` | 10s, **por envío** | El gateway no consigue escribirte un mensaje durante ese tiempo porque tu socket **drena por debajo del ritmo al que el gateway escribe**: o has dejado de leer, o lees muy por debajo del caudal de salida (el audio TTS PCM16 a 24 kHz son 48 KB/s). Es un umbral de caudal de drenado, del orden de unos pocos KB/s (teoría) a unas pocas decenas de KB/s (medidas de laboratorio en macOS), según kernel y tasa de producción, y **solo cuando hay más datos en vuelo que los buffers del sistema** (varios MB); con respuestas de tamaño normal y un cliente que lee, no se activa; un cliente que lee a un ritmo razonable no se corta | Cierre WS con código **1013** (`client too slow`) (mejor esfuerzo) si reanudas la lectura en los 2 s siguientes; si no, o si el close frame se pierde, la conexión se corta sin close frame (1006). Los mensajes pendientes se descartan; reconecta y abre una sesión nueva |

### Códigos de cierre

> **Incompatibilidad de protocolo — M19**
> Los cierres por motivo de aplicación tienen cada uno su código 4xxx, y **el código es el contrato**: el `reason` queda como texto corto en inglés para logs y personas (≤ 123 bytes) y puede cambiar; no lo compares. Antes casi todos eran 1008 y el cliente tenía que distinguirlos por el texto del `reason` (en español y en inglés). Migración, de lo que antes era 1008 + texto a lo que es ahora:
>
> | Antes | Ahora |
> |---|---|
> | 1008 `"Handshake invalido. Se esperaba JSON de configuración."` | 4000 |
> | 1008 `"Handshake invalido. Se esperaba texto."` | 4001 |
> | 1008 `"Handshake too large"` | 4002 |
> | 1008 `"Handshake timeout"` | 4900 |
> | 1008 `"Clave de cliente invalida o inactiva."` | 4010 |
> | 1008 `"Agent '{name}' not permitted for this client."` | 4020 (el `reason` ya no lleva el nombre) |
> | 1008 `"Agent '{name}' not available."` | 4021 (ídem) |
> | 1008 `"conversation not found"` | 4100 |
> | 1008 `"conversation agent mismatch"` | 4101 |
> | 1008 `"conversation opened elsewhere"` | 4102 (retirado en la 5.0: ya no se cierra) |
> | 1008 `"revoked"` | 4200 |
> | 1011 con `reason` en español (`"Problema estableciendo…"`, `"Servicio crítico…"`) | 1011, mismo código, `reason` en inglés |
> | 1000 tras un fallo interno con la sesión abierta | 1011 `internal error` (antes no se distinguía de la inactividad) |
>
> **La regla del cliente va por rango**, para que un código nuevo no te pille: **4000–4899, no reconectes solo** (díselo al usuario); **4900–4999, reconecta con espera**. Un 4xxx que no conozcas sigue esa regla.

Los códigos estándar se quedan donde el significado es de transporte y el estándar ya lo cubre (fin normal, fallo del servidor, «vuelve a intentarlo»); cada motivo de aplicación tiene el suyo, agrupado: **40xx** handshake y credencial, **41xx** conversación, **42xx** sesión (los tres, 4000–4899: no se reconecta solo) y **49xx** fallos pasajeros de aplicación (4900–4999: se reconecta con espera). Ningún cierre del gateway usa ya 1008. La tabla vive en `src/fogar_gateway/models/close_codes.py` y un test comprueba que coincide con esta.

«Reconectar» dice qué hacer: **con espera** (solo, con backoff creciente: 1 s, 2 s, 4 s… con tope), **al usarlo** (no es un fallo y no hace falta backoff: reabre la sesión cuando la necesites; si tu cliente solo habla cuando el usuario escribe o habla, al hacerlo; si vive de escuchar *pushes*, enseguida, ver `IDLE_TIMEOUT_S` abajo), o **no, hay que arreglar algo** (la clave, el handshake o la configuración: con la misma petición el resultado será el mismo).

| Código | `reason` | Cuándo | Reconectar |
|---|---|---|---|
| 1000 | `session ended` | Fin normal: inactividad (`IDLE_TIMEOUT_S`) | Al usarlo |
| 1011 | `session setup failed` | Handshake: falló un servicio interno al montar la sesión (o al abrir la conversación). También con la sesión abierta si la configuración del cliente en la BD es ilegible (`allowed_agents` corrupto, solo editándola a mano) | Con espera |
| 1011 | `orchestrator unavailable` | Handshake: OpenClaw no responde al health check (antes llega `status` `orchestrator` `unavailable`) | Con espera |
| 1011 | `internal error` | La sesión termina por un fallo interno del gateway (antes o después del `ready`). In `/speech/dictation` (§16) an STT failure mid-take also closes 1011, preceded by a `dictation_incomplete` `stt_failed` message: a client MUST explain it like a 4901 | Con espera |
| 1013 | `client too slow` | No lees al ritmo al que el gateway escribe (`CLIENT_SEND_TIMEOUT_S`); si no reanudas la lectura en 2 s, verás 1006 | Con espera |
| 4000 | `invalid handshake` | JSON inválido, campos incorrectos o sin `token` | No, hay que arreglar algo (bug del cliente) |
| 4001 | `handshake must be a text frame` | El primer mensaje es binario | No, hay que arreglar algo (bug del cliente) |
| 4002 | `handshake too large` | El handshake supera `HANDSHAKE_MAX_BYTES` | No, hay que arreglar algo (bug del cliente) |
| 4003 | `protocol version not supported` | El handshake no trae `protocol: 5` | No, hay que arreglar algo: actualiza el cliente a la versión 5 |
| 4010 | `invalid or inactive credential` | `token` no válido, o el cliente está desactivado o retirado | No, hay que arreglar algo: vuelve a emparejar (§0) |
| 4011 | `missing scope` | La credencial vale pero el aparato no tiene `conversations:write` o, en `/ws/ha`, `homeassistant:bridge` (§17) (§0, «Permisos»): en el handshake o, con la sesión abierta, porque se lo quitaron o bajaron el rol a su persona (`SESSION_REVALIDATE_INTERVAL_S`; antes recibes el `turn_end` (`closed`) del turno abierto). La clave sigue valiendo | No, hay que arreglar algo: que el administrador le dé el permiso, o iniciar sesión otra vez pidiéndolo |
| 4020 | `agent not permitted` | El agente no está en `allowed_agents` del cliente o de su persona, o es el agente propio de otra persona, en el handshake o, con la sesión abierta, porque el administrador lo quitó (`SESSION_REVALIDATE_INTERVAL_S`; antes recibes el `turn_end` (`closed`) del turno abierto). La clave sigue valiendo | No, hay que arreglar algo: otro agente, o que el administrador lo permita |
| 4021 | `agent not available` | El agente pedido no existe en OpenClaw | No, hay que arreglar algo: otro agente |
| 4100 | `conversation not found` | La conversación pedida no existe o no es tuya, o la eliminaron con la sesión abierta | No, hay que arreglar algo: olvida ese id; sin `conversation` o con `"new"` |
| 4101 | `conversation agent mismatch` | `agent` distinto del de la conversación pedida | No, hay que arreglar algo: no mandes `agent` al retomar |
| 4102 | — | **4102 — retirado en la 5.0, no se reutiliza** (era `conversation opened elsewhere`: desde la 5.0 una conversación puede estar abierta en varias sesiones, §14) | — |
| 4200 | `credential revoked` | Con la sesión abierta, tu cliente se borró, se desactivó o se rotó su clave (`SESSION_REVALIDATE_INTERVAL_S`; al momento si fue desde el panel o la CLI, también un dictado de `/speech/dictation`, §16); antes recibes el `turn_end` (`closed`) del turno abierto | No, hay que arreglar algo: vuelve a emparejar (§0) |
| 4201 | `ha bridge replaced or already taken` | Solo `/ws/ha` (§17): otra conexión del mismo aparato la sustituyó, o hay ya un puente vivo de otro aparato y esta se rechaza; no reconectes solo | No, hay que arreglar algo: deja la conexión que sobra (una sola instancia de la integración) |
| 4900 | `handshake timeout` | No mandas el handshake en `HANDSHAKE_TIMEOUT_S` (una red lenta, un cliente que se atascó al conectar) | Con espera |
| 4901 | `speech unavailable` | Only `/speech/dictation` (§16): the STT is `off`, it did not close a half-said phrase with its final after `end`, the same device opened another dictation, or the STT reported lost or truncated text during the take (the take still ran to its end and its `transcription`s were sent). **Always preceded by one `dictation_incomplete` message that says which (§16): a client MUST explain it to the person and never show an empty or cut box without saying why** | No: the client must **not** reopen the dictation by itself; a new take starts only when the person asks for it (the same for the 1011 of an STT failure there) |
| 4902 | `agent not ready` | El agente es tuyo, pero Fogar lo está comprobando y mientras no habla con nadie: recién creado, o un administrador cambió lo que puede usar. En el handshake o con la sesión abierta (antes recibes el `turn_end` (`closed`) del turno abierto). Suele durar segundos; si falla, hasta que un administrador lo arregle. Por HTTP, `422 agent_not_ready` al crear una conversación o un encargo y `403` con `reason: "agent_not_ready"` en `/v1` (antes `agent_not_permitted`) | Con espera; no olvides la conversación |

Cierres que no manda el gateway pero verás: **1006** (la conexión se cortó sin close frame: la red, o el abort tras un 1013), **1009** (un frame de más de 1 MiB: lo cierra el servidor WebSocket antes de que llegue al gateway; es un bug del cliente) y **1012** (el gateway se reinicia o se para). Ante 1006 o 1012, reconecta con espera.

### Cuidado con el ping de la librería WebSocket de tu cliente

Muchas librerías WebSocket (p. ej. `websockets` de Python: `ping_interval=20 s` y `ping_timeout=20 s` por defecto) cierran la conexión si no reciben el `pong` a tiempo. Con el pacing del audio (§6) el gateway solo tiene ~2 s de audio por delante, así que el `pong` ya no queda detrás de minutos de audio. Aun así, si tu cliente deja de leer el socket mientras reproduce, la librería puede quedarse sin `pong` y **cerrar ella misma la conexión** (1011/1006) sin que el gateway haga nada.

Qué hacer en el cliente: desactivar o ampliar el ping de la librería (`ping_interval=None` o un `ping_timeout` mayor), o leer del socket en una tarea aparte de la reproducción y poner el audio en una cola propia. Y, en cualquier caso, **reconectar ante cualquier cierre inesperado** (1006, 1011, 1012, 1013, EOF) abriendo una sesión nueva con handshake completo; ante un 4xxx, no (ver «Códigos de cierre»).

### `TURN_TIMEOUT_S` es "idle-reset", no un techo total

El reloj se reinicia con cada evento que llega del orquestador (cada token, cada evento de herramienta). Un turno con una respuesta larga pero activa (tool-use multi-paso, por ejemplo) nunca se corta por esto — solo se corta si el orquestador deja de mandar absolutamente nada durante 120s seguidos. No necesitas ningún cambio de cliente para esto: ya manejas `TURN_ERROR` (§9), y `turn_timeout` es simplemente un valor más de `message` dentro de ese mismo mecanismo.

### `IDLE_TIMEOUT_S` — la que sí te afecta si mantienes conexiones abiertas

Esta es la novedad más relevante para clientes de larga duración (dispositivos siempre-conectados, sesiones que solo reciben *pushes* del agente sin que el usuario hable):

- El contador se basa **solo en mensajes entrantes del cliente** (audio o texto) — nada que el gateway te mande a ti cuenta como actividad.
- **Se pausa mientras haya un turno o un push en curso**: si el orquestador está respondiendo activamente o hay un turno iniciado por el agente abierto, el cierre por idle no se dispara aunque hayan pasado los 5 minutos — el contador solo corre cuando de verdad no hay nada pasando en ninguna dirección.
- Si se dispara, el gateway cierra el WebSocket con 1000 (`session ended`, cierre normal) — **no** manda un `error` ni un `status` avisando antes. Lo distingues por el código: no es un fallo, y la tabla de «Códigos de cierre» dice reconectar **al usarlo**, sin backoff.
- No hay campo en `ready` que indique este valor — si tu cliente necesita conocerlo para decidir cuándo mandar un keep-alive, tiene que estar hardcodeado o configurado del lado del cliente (no se expone por protocolo todavía).

**Qué implica para tu cliente** («al usarlo» según lo que haga tu cliente):
- Si tu cliente solo habla cuando el usuario escribe o habla (el chat del panel), no reconectes tras el 1000: reabre la sesión cuando el usuario vuelva a usarlo.
- Si vive de escuchar *pushes* del agente sin que el usuario interactúe durante más de 5 minutos seguidos, para él «usarlo» es estar conectado: o manda algo periódicamente para resetear el contador (aunque sea un mensaje que el gateway ignore a nivel de negocio, cualquier frame válido cuenta), o reabre la sesión en cuanto recibe el 1000, sin backoff (no es un fallo).

### Cierre de la sesión por el gateway — informativo

No requiere ningún cambio de cliente si ya reconectas tras un cierre inesperado.

- **Turno en curso:** si el gateway cierra la sesión con un turno abierto, no se espera a que termine: recibes su `turn_end` (`closed`) antes del cierre si el socket sigue abierto, y el turno **sigue** en el canal de la conversación (desde la 5.0 no se cancela ni se aborta: lo ven las demás sesiones adjuntas, y una que se adjunte después lo recibe con el texto acumulado, §14). Nunca queda un `turn_start` sin su `turn_end` mientras puedas recibirlo. La inactividad (`IDLE_TIMEOUT_S`) y el silencio no cortan un turno en curso. Un push huérfano (abierto sin su fin) no la retiene: a los `TURN_TIMEOUT_S` sin progreso se cierra solo, con su `turn_end` (§10).
- **Reinicio o parada del gateway:** el servidor cierra cada WebSocket con el código **1012** (*service restart*) en cuanto empieza a apagarse; un turno en curso se corta en ese momento y su `turn_end` ya no te llega (el socket está cerrado). No hay ventana de gracia para terminar el turno. Trata el 1012 como un cierre esperado: reconecta (con una pequeña espera y reintentos, el gateway tarda unos segundos en volver) y abre una sesión nueva con handshake completo.
- **Revocación y agente retirado:** desde ese momento no te llega nada más (ni audio, ni tokens, ni avisos; tampoco lo que ya estaba en cola) salvo el `turn_end` del turno en curso (y de un push abierto), con `reason: "closed"`, y el `turn_start` de ese turno si aún no había salido (nunca un `turn_end` sin su `turn_start`; un `send` aceptado que no llegó a empezar recibe también su par, con `closed`); después, el cierre 4200 (revocada) o 4020 (el administrador quitó el agente de la sesión de `allowed_agents`). El turno no se aborta: si la conversación está abierta en otras sesiones, sigue en ellas (§14). Igual con el 1011 `session setup failed` de una sesión abierta cuya configuración en la BD resulta ilegible. Antes de M19 la revocación cerraba sin ese `turn_end`.

`SHUTDOWN_DRAIN_S` (antes 30 s) prometía esperar al turno en curso en un reinicio; en la práctica eso no ocurría (el servidor ya había cerrado el socket). Desde #221 no hacía nada y, desde 5.0, ya no se acepta: si sigue en `config.env` el gateway no arranca y `fogar-gw doctor` lo nombra; bórralo.

---

## 14. Conversaciones

**New in M19.** Every session talks in a **conversation**: an OpenClaw session with its history, which can be resumed another day. The gateway only keeps its index (which client it belongs to, with which agent, when it was last spoken in); what was said and the title live in OpenClaw (the gateway sets the title after the first message, see «Conversation titles»). The administrator sees them all in `/conversations` (see the [README](../README.md#admin-requiere-x-admin-token)).

Las reglas son las mismas para todos los clientes; el gateway no mira el tipo de cliente. Que tu cliente use una conversación del día o elija las suyas es una decisión de diseño de tu cliente:

- **Sin `conversation` en el handshake**, la sesión cae en la **conversación del día**: una por cliente, agente y día. El día empieza a las `CONVERSATION_DAY_START_HOUR` (5:00 por defecto) en la zona horaria del hogar (`timezone` en `GET /home`) o, si no la ha elegido, a la hora local del gateway. Se evalúa **al empezar cada turno tuyo**: una sesión que sigue abierta al pasar el corte (una tele con el socket abierto días) pasa a la conversación del día nuevo en su primer turno después, y lo verás en `turn_start.conversation`. `ready.conversation` es la del momento de conectar. Un push no cambia la conversación de la sesión.
- **Con `"conversation": "new"`**, el gateway crea una conversación nueva para tu cliente (solo si la sesión llega a `ready`: un handshake que acaba en 1011 no deja una conversación vacía); **con el `id` de una de tus conversaciones** (el que te dio `ready.conversation.id`), la retomas: OpenClaw sigue el hilo. Una sesión que eligió conversación **no cambia nunca de día** por sí sola. Solo puedes pedir conversaciones de tu propio cliente: cualquier otro id cierra con 4100 (`conversation not found`). Una conversación fija su agente (§1).
- **Varias sesiones en una conversación (5.0).** Una conversación puede estar abierta en varias sesiones a la vez (la misma del día en dos aparatos, el mismo id en dos pestañas, una reconexión antes de que caiga el socket viejo): ninguna cierra a otra (el 4102 se retiró, §9). Cada turno de la conversación, lo envíe quien lo envíe, llega a cada sesión con su propio `turn_start`/`turn_end` (su `turn_id`, su `turn_seq`); el audio, solo a la sesión que lo envió (el de un push, al dispositivo de avisos, §10). Una sesión que entra con un turno en marcha recibe su `turn_start` y el texto acumulado en un `token` (§5). Una sesión que se va no corta el turno para las demás. Un `cancel` («Parar») desde cualquiera de las sesiones para el turno de la conversación para todas (todas reciben su `turn_end` `cancelled`). La voz no corta nada (5.0, §7): ni una parcial ni una final cortan el turno, ni el de esa sesión ni el de otra, ni un push; un cliente de voz que oye la tele no le corta su turno. Un `send` durante un turno no lo corta: espera en la cola de OpenClaw y todas las sesiones ven su `message` `pending` (§4, §5); con `interrupt` corta el turno en curso (todas reciben su `turn_end` `interrupted`); `withdraw` quita un pendiente, sea de quien sea. Una sesión que entra recibe también los mensajes pendientes. Solo te adjuntas a conversaciones que puedes ver (abajo).
- **Archivos de Fogar:** el `turn_end` de cada sesión trae los mismos (§5), y quien entra después los ve en el historial (§16). Los ve quien puede ver la conversación, nadie más.
- **Push:** su texto llega a todas las sesiones que tienen abierta su conversación (cada una con su par); su audio, solo al dispositivo de avisos de la conversación (el de su dueña si es privada, el del hogar si es común). Si nadie la tiene abierta (o si suena en él), el texto llega también a la sesión del dispositivo de avisos, como un push de otra conversación, en cola detrás de su turno abierto (§10). Sin dispositivo de avisos, no suena en ningún sitio; sin nadie a quien llegar, se descarta.
- **Home Assistant (`/v1`)** sigue la misma regla del día para su cliente (con `Authorization: Bearer`).

> **Incompatibilidad de protocolo — M19**
> La sesión de OpenClaw ya no es una por cliente y agente para siempre: es la de la conversación. Un cliente que no manda `conversation` empieza conversación (y contexto) nuevo cada día a las `CONVERSATION_DAY_START_HOUR`. (En M19, abrir dos sesiones en la misma conversación cerraba la primera con 4102; desde la 5.0 conviven, ver abajo.)

> **Incompatibilidad de protocolo — 5.0**
> Una conversación ya no está abierta en una sola sesión: varias sesiones (del mismo cliente o de otros dispositivos que pueden verla) comparten la conversación y cada una recibe su par de cada turno. El 4102 se retiró y no se reutiliza. Un cliente que abre la conversación del día en dos sitios ya no se echa a sí mismo.

**Quién abre qué (4.0).** Una conversación es del hogar o de una persona, según el dispositivo que la crea: la de un dispositivo **personal** (con sesión) es privada de su usuario; la de uno **del hogar** (emparejado), del hogar. Desde un dispositivo del hogar se abren solo las del hogar; desde uno personal, las del hogar y las de su usuario, también las empezadas en otro de sus dispositivos. Pedir una que no se puede ver es 4100, igual que una que no existe. Un aviso (push) de una conversación privada nunca llega a un dispositivo del hogar ni a uno de otra persona: su dispositivo de avisos solo puede ser uno de los aparatos personales de su dueña. La web inicia sesión (`/auth/login`), entra con su token como `token`, crea sus conversaciones con `POST /conversations` (o `"conversation": "new"`) y las retoma por su id.

### Conversation titles (#451)

Every conversation gets a short title on its own, whatever the client: when the turn of the first user message starts (from a WebSocket session, over HTTP or from /v1) in a conversation with no title, the gateway sets one **in the background**, so the turn and its answer are never delayed or affected.

- **Where it shows up:** `title` of `GET /conversations` and `GET /conversations/{id}` (the same `sessions.list` read as `group`, cached 20 s and then answered from that read while a new one runs behind, so a title changed outside the gateway shows up one list later; `null` only if OpenClaw has not answered since the gateway started or since such a change, otherwise the last title read, also while OpenClaw is down; the gateway drops the cache after storing a title, so the next list shows it; `GET /conversations/{id}` never waits for that read, §16). It also appears in OpenClaw's Control UI. A client never sends or edits it (renaming from Fogar is not part of this).
- **Which title:** the agent's utility model summarises the first message (at most 1000 characters of it go to the model); without a utility model, or if that fails, the message's first sentence, capitalised and cut to 60 characters with «…».
- **When:** once per conversation. A conversation that already has a title (`label`, `displayName` or `autoLabel`) is never retitled or asked again, a first message that is a slash command (`/…`) is skipped (the next normal message is used), and a failed attempt is not retried until the gateway restarts, so a conversation can stay untitled (`title: null`).
- **Privacy:** the message text only goes to OpenClaw (the model); it is never logged.

### Archivar conversaciones (`conversation_archive`)

Archivar **solo quita la conversación de la lista**. No borra nada, no para el turno en curso y se sigue pudiendo abrir, leer y escribir. Lo guarda el gateway, no OpenClaw. En una de la casa vale para todos.

| Ruta | Permiso | Respuesta |
|---|---|---|
| `PUT /conversations/{id}/archive` | el de escribir en ella (`conversations:write`; la máquina, `403 user_required`) | `204`, también si ya lo estaba. La privada de otra persona, o una que no existe: `404` |
| `DELETE /conversations/{id}/archive` | el mismo | `204`: vuelve a la lista, también si ya estaba |
| `GET /conversations?archived=true` | `conversations:read` | solo las archivadas. Sin él, `GET /conversations` trae solo las demás |

- **`archived`** (`true`/`false`) viene en cada conversación de la lista y en `GET /conversations/{id}`.
- **Vuelve sola a la lista** cuando una persona escribe en ella, por WebSocket, por HTTP o por `/v1`, en cuanto se acepta el mensaje. Un aviso, un encargo programado o un mensaje del agente por su cuenta no la sacan. También la del día: el aparato la sigue usando y al escribir vuelve.
- **Eventos** por `/events`, solo a los aparatos que la ven y solo si algo cambió: `{"type": "conversation_archived", "conversation": "<id>"}` y `{"type": "conversation_unarchived", "conversation": "<id>"}`.

### Eliminar conversaciones (`conversation_delete`)

`DELETE /conversations/{id}` la borra **del todo y sin vuelta atrás**: sus mensajes en OpenClaw y su fila en Fogar. Si solo quieres quitarla de la lista, archívala.

**Quién.** Con `conversations:write`: una privada, solo su persona (para cualquier otra, también un administrador, `404`). Una de la casa, quien tenga el permiso `chat.delete` («Eliminar conversaciones de la casa»; de serie, dueños y administradores) y desde un aparato donde valga. La máquina no puede: `403 user_required`.

| Respuesta | Qué ha pasado | Qué hacer |
|---|---|---|
| `204` | OpenClaw confirmó que no queda nada y la fila se borró | Quítala de la pantalla |
| `404 Conversation not found` | No existe (también si ya se eliminó) o no la ves | — |
| `503 orchestrator_unavailable` | OpenClaw no responde o no contestó completo. No se borró nada | Repetir más tarde |
| `503 orchestrator_admin_required` | El gateway no tiene `operator.admin` en OpenClaw. No se borró nada | Lo arregla quien administra |
| `502 orchestrator_error` | OpenClaw lo rechazó (uno sin `purge`, por ejemplo). No se borró nada | — |
| `503 conversation_delete_unconfirmed` | **No se sabe** si se borró: OpenClaw no llegó a contestar. Sigue en la lista con `deleting: true`, cerrada a mensajes | Nada: el gateway lo termina solo la próxima vez que conecte con OpenClaw (o al reiniciarse) y sale `conversation_deleted`. Repetir el `DELETE` lo intenta ya |
| `409 agent_leaving` | Su agente está eliminado y aún se puede recuperar: OpenClaw no lo tiene y no se podría confirmar el borrado. No se borró nada | Nada: se borra con el agente, o cuando lo recuperen |
| `503 audit_unavailable` | No se pudo apuntar en la auditoría. No se borró nada | Repetir |

- **Puede tardar** (hasta unos minutos con OpenClaw cargado): dale un tiempo de espera largo. Si cortas la petición, el borrado sigue; repetirla mientras tanto se une a la que está en marcha.
- **Mientras se elimina, o si quedó sin confirmar**, no admite nada que escriba: `409 conversation_deleting` por HTTP y cierre 4100 en el WebSocket si se pide por su id. En `/v1`, con `X-Fogar-Conversation`, `404 conversation_not_found`; sin la cabecera se usa otra del día. Un mensaje que ya esperaba su turno cuando empezó el borrado no se envía: en el WebSocket recibe su `turn_start`, un `TURN_ERROR` `conversation_deleting` y su `turn_end`; en `/v1`, `502 conversation_deleting` (repetirlo sin la cabecera va a la nueva del día). Tras un fallo en el que seguro que no se borró nada vuelve a admitir mensajes, salvo que un intento anterior quedara sin confirmar. La del día vuelve a serlo si no hay ya otra.
- **`deleting`** (`true`/`false`) viene en cada conversación de la lista y en `GET /conversations/{id}`: se está eliminando, o quedó a medias. Se puede leer; no la enseñes como una normal.
- **El turno en marcha se para** y los mensajes en espera salen como `withdrawn`. Cada sesión abierta recibe su `turn_end` (`closed`). Después, la que **pidió esa conversación** por su id se cierra con **4100** (no reconectes con ese id); la que estaba en ella por ser **la del día** sigue abierta y pasa a una nueva. Si había turno en marcha se cortó antes de saber si OpenClaw aceptaría borrarla.
- **Evento** por `/events`, solo a los aparatos que la veían: `{"type": "conversation_deleted", "conversation": "<id>"}`.
- **Lo programado desde ella sigue**: temporizadores y recordatorios suenan igual, con `conversation: null`, y un encargo que seguía siempre en ese chat continúa en uno nuevo. Un encargo que se estaba haciendo en ella se corta. Sus aprobaciones pendientes se cierran.
- **Lo que no se borra:** lo que el agente guardó en su memoria, los archivos adjuntos enviados (`media/inbound` de OpenClaw), la copia que guarda Claude Code si el agente lo usa (`~/.claude/projects`), el texto de los avisos y recordatorios que salieron de ella, la copia que OpenClaw guardó al borrar su agente (si ya no existe), las copias de seguridad, y restos en las páginas libres y el WAL de las bases SQLite hasta que se reutilicen. La auditoría guarda quién la eliminó y si era de la casa, sin título ni texto.

### Grupos de conversaciones (5.18)

Los grupos son **los de OpenClaw**: el `category` de cada sesión y su catálogo (nombres y orden). El gateway no guarda ninguno; lo que se crea o se mueve en Fogar aparece en la Control UI de OpenClaw y al revés. **El catálogo es de todo el OpenClaw, no de cada persona**: quien puede listarlo ve también los nombres que crearon otros (y los de sesiones que no son de Fogar).

- **`group` en cada conversación** (`GET /conversations` y `GET /conversations/{id}`): el nombre de su grupo, o `null` (sin grupo, o OpenClaw no ha respondido desde que arrancó el gateway o desde un cambio; si ya respondió alguna vez, con OpenClaw caído sale el último leído; como `title`, de la misma lectura de `sessions.list`, en caché 20 s y luego servida de esa lectura mientras otra se hace detrás, salvo tras un cambio hecho por el gateway o un `conversation_groups`, que se ve en la lista siguiente; `GET /conversations/{id}` da el último conocido sin esperar esa lectura, §16).

| Ruta | Permiso | Respuesta |
|---|---|---|
| `GET /conversations/groups` | `conversations:read` | `200 {"groups": ["Transcriptor", "Otro trabajo"]}`, en el orden de OpenClaw |
| `POST /conversations/groups {"name"}` | `conversations:write` | `201 {"groups": [...]}`: añade un grupo vacío sin tocar los demás; si ya existe, no cambia nada |
| `PUT /conversations/{id}/group {"group": "x" \| null}` | `conversations:write`, de una que puede ver | `200 {"group"}`. `group` es obligatorio; `null` la deja sin grupo. Un grupo que no estaba en el catálogo entra en él solo. La privada de otra persona, o una que no existe: `404 Conversation not found` (como en todas las rutas, nunca se dice que existe). Una conversación sin ningún mensaje aún no tiene sesión en OpenClaw: `502 orchestrator_error` |
| `PATCH /conversations/groups/{name} {"name": "nuevo"}` | `manage`: owner/admin con `home:admin`, o la máquina | `200 {"groups": [...]}`. OpenClaw cambia también el grupo de **todas** sus sesiones, de cualquiera. `404 group_not_found`; `409 group_exists` si el nombre nuevo ya es otro grupo |
| `DELETE /conversations/groups/{name}` | `manage` | `200 {"groups": [...]}`; sus sesiones quedan sin grupo. `404 group_not_found` |

- **Nombre de un grupo:** se quitan los espacios de los extremos; luego de 1 a 512 caracteres contados en UTF-16 (como JavaScript, `String.length`), sin caracteres de control, de formato (bidi, anchura cero), separadores de línea, uso privado ni sin asignar. Si no cumple: `422`, sin repetir el nombre. En la ruta, `{name}` va codificado (`%2F` para `/`); solo identifica uno que ya existe.
- **Tope:** como mucho 100 grupos en el catálogo. Crear uno más, o poner en una conversación un grupo que no existe con el catálogo lleno: `409 too_many_groups`.
- **Errores de OpenClaw**, como en el historial: `503 orchestrator_unavailable` / `orchestrator_disconnected` (sin conexión) y `502 orchestrator_error` (OpenClaw lo rechazó). Renombrar o borrar sin fila de auditoría: `503 audit_unavailable` y no se hace.
- **Evento `conversation_groups`** (5.19) por `/events`: los grupos cambiaron, desde Fogar o desde OpenClaw. Vuelve a pedir `GET /conversations/groups` y `GET /conversations`. No lleva nombres ni ids. Un cambio del catálogo (crear, renombrar, borrar) llega a todos los aparatos. Mover una conversación llega solo a quien la ve. Una ráfaga se junta en un solo evento (medio segundo). OpenClaw puede perder alguno si va lento: al reconectar, vuelve a pedir la lista igualmente. Si la lista no se pidió en los últimos 20 s, esa relectura puede salir con la lectura anterior (la siguiente ya es actual); tras perder el gateway su conexión con OpenClaw, la primera lista espera una lectura nueva.

---

## 15. Diagnóstico del pipeline (`pipeline_event`)

Solo con `"status"` en `output_mode`. El gateway mide cada sesión por etapas (las mismas que enseña `/system/sessions` y que van al log a INFO) y, a un cliente que pide `"status"`, le manda cada una según ocurre:

```json
{ "type": "pipeline_event", "stage": "llm_first_token", "elapsed_ms": 2840, "turn": 3 }
```

| Campo | Descripción |
|-------|-------------|
| `stage` | La etapa (tabla siguiente) |
| `elapsed_ms` | Milisegundos (entero) desde la etapa **anterior de la sesión**, sea cual sea, no desde el inicio del turno. Para medir un tramo (fin de frase → primer audio), suma los de las etapas que lo forman |
| `turn` | El contador de turnos **del usuario** de la sesión (0 antes del primer `send`). No es el `turn_id` ni el `turn_seq`: un push no lo incrementa, y sus etapas llevan el del último turno del usuario |

No lleva texto (ni del usuario ni de la respuesta) ni los detalles que el gateway guarda para `/system/sessions` (longitudes, voz, tiempos internos del TTS): solo la etapa y los dos números.

| `stage` | Cuándo |
|---|---|
| `session_start` | Al empezar la sesión, justo después de `ready` |
| `transcription_partial` | Cada parcial de transcripción (`input_mode: "audio"`), después de su `transcription_partial` |
| `transcription_final` | La transcripción final, antes de su `transcription` |
| `transcription_incomplete` | El transcriptor cortó una final por saturación (`complete: false`, `reason` del transcriptor) o una reconexión cortó la frase en curso o la frase entera cayó mientras se reabría tras la anterior (`reason: "phrase_interrupted"`, la final no se entrega) |
| `llm_start` | Un turno del usuario sale hacia el orquestador (después de su `turn_start`) |
| `llm_first_token` | Llega el primer texto del orquestador, justo antes del primer `token` |
| `llm_done` | El orquestador terminó la respuesta |
| `tts_start` | Empieza la síntesis de voz del turno (con `"audio"`; también en un push) |
| `tts_first_chunk` | Primer audio del TTS, antes de su primer frame |
| `tts_done` | El TTS entregó todo el audio del turno |
| `push_tts` | Se cerró el TTS de un push (al terminar o al cortarse) |
| `session_end` | La sesión se cierra (si el socket aún puede recibirlo) |

Un push no tiene `llm_*`: solo `tts_*` y `push_tts` si hay audio. Las etapas de un cierre forzado (`client_slow`, `session_revoked`, `agent_revoked`, `session_setup_failed`) quedan en `/system/sessions` pero no llegan: el socket ya no las puede recibir o solo deja salir el `turn_end` (§13).

Van en el mismo orden total que el resto (§5), pero desde la 5.0 su posición respecto a los mensajes de turno solo es orientativa: el turno lo pinta cada sesión por su cuenta (§14), y un `pipeline_event` puede llegar antes del `turn_end` del turno anterior (p. ej. el `llm_start` de tu turno nuevo mientras aún sale el final del anterior). Pueden llegar fuera de un turno (`session_start`, `transcription_*`, `session_end`). Son diagnóstico: la lista de etapas puede crecer y un cliente no debe depender de ellas para funcionar (para enseñar en qué está un turno, `turn_progress`, §5). Ignora las etapas que no conozcas.

---

## 16. Chat por HTTP: `/events` y mensajes (5.0)

Para chatear no hace falta tener abierto el WebSocket: un stream SSE por aparato (`GET /events`) y un `POST` por mensaje. Usa el **mismo vocabulario** que el WebSocket (`message`, `turn_start`, `token`, `tool_call`, `turn_progress`, `error`, `turn_end`) y **el mismo canal** de cada conversación (§14): lo que escribe un aparato por HTTP lo ven los que la tienen abierta por WebSocket, y al revés. El WebSocket sigue siendo la vía para la voz.

Todo con `Authorization: Bearer <token>`. Leer (`/events`, `GET /conversations/{id}`) pide `conversations:read`; escribir, quitar y parar, `conversations:write` (§0, «Permisos»). La máquina (`X-Admin-Token`) no tiene aparato: `/events` y escribir le dan `403`.

### `GET /events`

Una conexión por aparato, abierta al arrancar el cliente. Lleva todo lo que pasa en **todas las conversaciones que el aparato puede ver** (las del hogar y, si es personal, las de su persona) y sus avisos. Cada evento es una línea `data:` con un JSON y un `id:` numérico que siempre sube; el JSON es el del WebSocket más `conversation` en todos (también en `token`, `tool_call`, `turn_progress`, `error` y `turn_end`).

```text
retry: 1000

id: 1795689600000001
data: {"type":"ready","protocol":5,"device_id":"…"}

id: 1795689600000002
data: {"type":"message","id":"run-1","conversation":"c1","text":"hola","from":{"source":"device","device_id":"…","name":"Mac","self":true},"state":"pending"}

id: 1795689600000003
data: {"type":"turn_start","turn_id":"9f3c…","conversation":"c1","origin":"user","by":{"device_id":"…","name":"Mac","self":true}}
```

- **El primer evento es `ready`.** Regla del cliente: **espera `ready` antes de su primer `POST`**; desde ese momento todo le llega.
- **`turn_id`** es el del turno de la conversación: el mismo en todos los aparatos y entre reconexiones (no es el `t-{n}` del WebSocket). Por SSE no hay `turn_seq` ni audio.
- **Sin carreras ni pérdidas.** Cada stream dura como mucho unos 25 s y el navegador reconecta solo (`retry: 1000`) con `Last-Event-ID`: el gateway reenvía lo que se perdió si sigue en el búfer del aparato (unos minutos, hasta 2000 eventos). Si no (un hueco largo, o el gateway se reinició), manda **`resync`**: vuelve a pedir el estado de las conversaciones que tengas abiertas (`GET /conversations/{id}`). Al reanudar, `ready` llega sin `id`; `ready` y `resync` en una conexión nueva llevan el id actual.
- Un lector demasiado lento se corta y reanuda igual. Cada ~15 s sin eventos llega un comentario `: ping`.
- **Cambios del aparato.** Si el administrador cambia la configuración del aparato (agentes permitidos, avisos…), el stream se corta al momento y, al reconectar, llega `resync` con la configuración nueva. Retirarlo, desactivarlo o rotar su clave lo corta igual, y al reconectar recibe `401`.
- **Cortar la conexión no para ningún turno** (§14). Para parar, `POST /conversations/{id}/cancel`.
- **`vocabulary_learned`**: lo que el gateway acaba de aprender del vocabulario de **tu persona**, solo a sus aparatos con `/events` (§16, «Learning»): `{"type":"vocabulary_learned","learned":[{"kind":"term","id":7,"term":"main"},{"kind":"rule","id":9,"from":"mina","to":"main"}],"retired":["r12"]}`. Con id y en el búfer, como los demás.
- **`conversation_groups`**: `{"type":"conversation_groups"}`, los grupos de conversaciones cambiaron (§14, «Grupos de conversaciones»). Con id y en el búfer.
- **`conversation_archived`, `conversation_unarchived`**: una conversación salió de la lista o volvió a ella (§14, «Archivar conversaciones»). Con id y en el búfer.
- **`conversation_deleted`**: una conversación que veías se eliminó (§14, «Eliminar conversaciones»). Con id y en el búfer.
- **`notice`, `notice_seen`, `automations_changed`**: temporizadores, recordatorios y sus avisos guardados (§21). Con id y en el búfer; tras un `resync`, `GET /notices` y `GET /automations`.
- **Eventos de aparatos** (`device_added`, `device_updated`, `device_removed`, `device_connected`, `device_disconnected`): solo si el aparato tiene `home:read`; ver §18.
- Los avisos siguen las reglas de §10 (`push_enabled`, agentes permitidos, privadas solo a su dueña). Un `/events` abierto recibe el texto del aviso, pero no cuenta como «alguien lo ve»: el dispositivo de avisos lo sigue recibiendo igual.

### Entrar en una conversación

`GET /conversations/{id}` devuelve la conversación (los campos de la lista) y su estado en vivo:

```json
{"id": "c1", "...": "...", "turn": {"type":"turn_start","turn_id":"9f3c…","conversation":"c1","origin":"push","by":null,"text":"Lo que lleva","steps":[{"type":"turn_step","turn_id":"9f3c…","step":1,"name":"web_search","state":"done","ms":1800}]}, "pending": [{"type":"message","id":"run-2","state":"pending","...":"..."}], "as_of": 1795689600000003}
```

`turn` es el turno en curso con el texto que lleva y, en `steps`, los `turn_step` que lleva, tal cual (5.9; o `null`); `pending`, sus mensajes pendientes; `as_of`, el id del último evento que incluye. **Descarta los eventos de esa conversación con `id` ≤ `as_of`**: ni duplicados ni huecos. El historial terminado: `GET /conversations/{id}/messages` (cada mensaje con su `id` estable; `?before=<id>&limit=N` pagina hacia atrás dentro de los últimos 1000).

**Abrir en una sola petición: `GET /conversations/{id}?messages=N`** (1 a 1000; fuera de rango, `422`). La misma respuesta con dos campos más, con la forma exacta de `GET /conversations/{id}/messages?limit=N`:

```json
{"id": "c1", "...": "...", "turn": null, "pending": [], "as_of": 1795689600000003, "messages": [{"id": "a1", "role": "assistant", "text": "Hecho.", "timestamp": "2026-12-23T10:00:00Z", "steps": null}], "has_more": true}
```

- **El gateway lee primero el estado (`turn`, `pending`, `as_of`) y después el historial.** Un turno que acaba entre las dos lecturas sale en `turn` y su respuesta también en `messages`; su `turn_end` llega por `/events` con `id` > `as_of`. No se pierde nada, pero no lo pintes dos veces: si trae `message_id` (§5), es el `id` de esa respuesta en `messages`; si no lo trae pero sí `attachments` (solo mandó archivos), es el `message_id` de cada uno.
- **Errores:** si OpenClaw no da el historial, falla la petición entera como `/messages`: `503 orchestrator_unavailable` / `orchestrator_disconnected` o `502 orchestrator_error`. Sin `messages` el estado se sigue pudiendo leer.
- Sin el parámetro, la respuesta no cambia. Un gateway anterior lo ignora: si la respuesta no trae `messages`, pide `/messages`, después del estado.

`title` y `group` salen aquí sin esperar a OpenClaw: los últimos que conoce el gateway, que se refrescan detrás. Pueden ir por detrás de un cambio hecho fuera del gateway, o ser `null` si aún no los ha leído (recién arrancado); la lista (`GET /conversations`) es la que manda.

### Escribir, quitar y parar

| Petición | Respuesta |
|---|---|
| `POST /conversations/{id}/messages {"text"?, "attachments"?, "interrupt"?, "speak"?, "dictation_id"?, "speaker_role"?}` | `202 {"message_id"}` en cuanto OpenClaw lo acepta (el `id` de su `message`). `interrupt: true` es «enviar ahora» (§4). `speaker_role`: quién habla en el aparato, como en el `send` (§4); si no es texto, `422` de validación (`null` = sin campo). Sin texto (falta, vacío o solo espacios) y sin archivos → `422 empty_message` (antes, `""` daba el `422` de validación); con archivos, abajo; agente no permitido → `403 agent_not_permitted`; OpenClaw lo rechaza → `502` con su código (§9); si un `/v1` ocupa la conversación más de `TURN_TIMEOUT_S` → `503 turn_timeout` |
| `POST /conversations {"agent"?, "message"?, "speaker_role"?}` | `201`, la conversación y, con `message`, su `message_id` (`speaker_role`, el de ese mensaje, §4) |
| `DELETE /conversations/{id}/messages/{message_id}` | `204`; `404 not_pending` si ya no está pendiente (§4, «Quitar») |
| `POST /conversations/{id}/cancel {"turn_id"?}` | `200 {"cancelled": bool}`: para el turno en curso para todos o, sin turno, el siguiente mensaje que aún no empezó (como `cancel`, §4). Con `turn_id` (el de `/events` y de `GET /conversations/{id}`, no el `t-{n}` del WebSocket) solo para **ese** turno: si ya no es el abierto (acabó, o hay otro), no para nada, tampoco el siguiente pendiente, y responde `200 {"cancelled": false}`. Úsalo para «enviar ahora» un pendiente: si su turno de delante acaba justo antes de que llegue la petición, sin `turn_id` pararías el propio mensaje. Sin cuerpo, como siempre |

El mensaje, su estado (`pending`, `delivered`, `withdrawn`) y el turno que lo responde llegan por `/events`, reconocibles por ese `message_id`.

### Archivos en un mensaje

Solo si `features` de `GET /auth/me` trae `attachments` (§1): un gateway anterior rechaza el campo con `422`. Solo por HTTP: ni `send` de `/ws/stream` ni `/v1` los llevan.

```json
{"text": "¿Qué pone aquí?", "attachments": [{"name": "nota.jpg", "mime": "image/jpeg", "data": "<base64>"}]}
```

`data` es base64 normal, sin saltos de línea ni prefijo `data:`. `text` puede faltar o ir vacío si hay al menos un archivo.

**Qué se admite.** El gateway mira el contenido, no el `mime` que dices:

| Tipo | Tope (`attachment_limits`) |
|---|---|
| JPEG, PNG, WebP | 250 000 bytes (`image_bytes`) **y** 1200 px de lado mayor (`image_side`) |
| PDF | 5 MiB (`pdf_bytes`) |
| Texto UTF-8 con nombre `.txt`, `.md`, `.csv` o `.json` | 256 KiB (`text_bytes`) |
| Todos juntos | 4 archivos (`count`), 6 MiB (`total_bytes`), ya decodificados |

Lee los topes de `attachment_limits`, junto a `features`, en vez de escribirlos en tu app.

**Qué tiene que hacer tu app antes de enviar:**

- **Reduce siempre las fotos** a 1200 px de lado mayor y guárdalas en JPEG bajando la calidad hasta que bajen de 250 000 bytes. No es capricho: por encima, el modelo puede no recibir la imagen **sin que nadie avise**.
- **Convierte HEIC a JPEG** (las fotos del iPhone) y aplica la orientación a los píxeles.
- **Un PDF se lee por su texto.** Uno escaneado (fotos de páginas) puede no verse: ofrece mandar las páginas como imágenes. Depende además de un plugin de OpenClaw (`document-extract`): si quien lo administra no lo permite, el agente no ve el PDF y nadie avisa.
- **Word, Excel y demás no se admiten:** que la persona los exporte a PDF.

**Errores.** No se envía nada, y nunca repiten el nombre ni el contenido. `index` es la posición del archivo en tu lista:

| Respuesta | Qué significa |
|---|---|
| `413 {"detail": {"code": "attachment_too_large", "limit": "image_side", "max": 1200, "index": 0}}` | Pasa de un tope; `limit` es su nombre en `attachment_limits`. `count` y `total_bytes` son de todos: sin `index` |
| `422 {"detail": {"code": "unsupported_attachment", "index": 0}}` | No es de un tipo admitido, o su cabecera está rota |
| `422 {"detail": {"code": "invalid_attachment", "index": 0}}` | Base64 mal formado o archivo vacío |
| `413 {"detail": "request body too large"}` | El cuerpo entero pasa de 9 MiB, o `text` de 1 MiB. Aquí `detail` es un texto, no un objeto: también lo recibes en lugar de `total_bytes` si te pasas por mucho |
| `413 {"detail": "message_too_large"}` | No cabe en lo que OpenClaw acepta de una vez |
| `408 {"detail": "body_timeout"}` | El cuerpo tardó más de 120 s en llegar |
| `429 {"detail": "too_many_transfers"}` + `Retry-After` | Ya tienes 2 subidas (o 2 descargas) en marcha, contando todos tus aparatos. Reintenta pasados esos segundos |
| `503 {"detail": "transfers_busy"}` + `Retry-After` | El gateway ya tiene ocupados todos sus huecos de subida (4) o de descarga (8). Reintenta igual |

Antes de un `429` o un `503` el gateway espera hasta 10 s a que quede un hueco. Solo cuentan las subidas de más de 1 MiB: un mensaje de texto, o con una foto reducida, nunca espera por ellas. Y si retiran tu aparato o pierdes el permiso mientras subes, el mensaje no se envía (`401`, `403` o `404`, como siempre).

**Cómo se ven después.** El `message` (por `/ws/stream`, `/events` y en `pending` de `GET /conversations/{id}`) y el mensaje de la persona en el historial traen `attachments`; en vivo, el campo solo está si hay archivos, y en el historial es `null` sin ellos:

```json
{"id": "m1", "role": "user", "text": "", "attachments": [{"index": 0, "name": "nota.jpg", "mime": "image/jpeg", "size": 202312, "width": 1000, "height": 750}]}
```

`text` puede ser `""`: **no pintes una burbuja vacía**. `name` admite hasta 1024 caracteres al enviar y llega limpio (sin rutas ni caracteres de control, 100 caracteres como mucho) y puede no ser el que enviaste; un archivo que entró por otra vía puede traer `mime` `application/octet-stream` y `size` 0.

**Verlos: `GET /conversations/{id}/messages/{message_id}/attachments/{index}`** (`conversations:read`), con el `Bearer` de siempre (un `<img src>` no lo manda: pide los bytes y píntalos tú). `message_id` es el `id` del historial o el que te dio el `POST`, también mientras el mensaje espera su turno. Devuelve los bytes. Las imágenes van `inline`; lo demás, como descarga. Baja como mucho 2 a la vez. Los errores, y qué enseñar en cada uno, en «Si un archivo no se puede ver». Guarda una copia en tu app si quieres enseñarlos siempre: OpenClaw no promete conservarlos.

### Archivos en una respuesta

Solo si `features` trae `reply_attachments`. Los archivos que Fogar crea o encuentra para la persona (una gráfica, un PDF, una tabla) van en su mensaje del historial con la forma de los de la persona, y `null` sin ellos; en vivo, en `turn_end` (§5):

```json
{"id": "a7", "role": "assistant", "text": "Aquí lo tienes.", "steps": null, "attachments": [
  {"index": 0, "name": "gastos.png", "mime": "image/png", "size": 83211, "width": 1280, "height": 720},
  {"index": 1, "name": "plano.svg", "mime": "application/octet-stream", "size": 0, "error": "attachment_not_allowed"}]}
```

- **`index` lo pone el gateway:** el orden de los archivos en el mensaje ya guardado, desde 0, contando también los que fallaron. Es `null` solo en `attachment_pending`; en cuanto es un número, no cambia mientras el mensaje exista: guarda tu copia por conversación, `message_id` e `index`.
- **`text` puede ser `""`:** una respuesta que es solo un archivo es un mensaje entero, con sus `steps`. No pintes una burbuja vacía ni ofrezcas escucharla (`/speech` da `422 empty_message`).
- **El sitio del archivo dentro del texto no viaja:** píntalos detrás del texto.
- **`name`** llega limpio, como los de la persona. **`mime`** es `image/jpeg`, `image/png`, `image/webp`, `application/pdf`, `text/plain`, `text/markdown`, `text/csv`, `application/json` o, para lo demás (Word, Excel, audio…), `application/octet-stream`: eso se descarga, no se abre. Decide por `mime`, no por la extensión: OpenClaw puede convertir una imagen grande a JPEG y dejarle el nombre `.png`. `size` 0: vacío o sin saber.
- **Puede haber más de 4.** Los topes de `attachment_limits` son para enviar. Como mucho van 200 por mensaje en el historial y 200 en cada `turn_end`; los demás no salen.
- **`error`** solo está si ese archivo no se puede ver, con un código de la tabla de abajo: enséñalo con su nombre y la frase, sin pedir los bytes. Trata uno que no conozcas como `attachment_not_delivered`. Con `error`, `mime` puede ser `application/octet-stream` y `size` 0, sin medidas.
- **Un archivo anunciado nunca desaparece sin más,** salvo en un turno que se paró, que ya lo dice con su `reason`. Si el agente lo entregó y OpenClaw no lo guardó, el mensaje lleva su nombre (nunca la ruta) con uno de estos dos errores:
  - `attachment_pending`: el turno sigue abierto, o acabó hace menos de 10 s. Aún puede llegar: usa lo que traiga su `turn_end` y, si sigue pendiente o ya no lo esperas, vuelve a pedir el historial a los 12 s.
  - `attachment_not_delivered`: pasó ese tiempo y no está. No sigas esperándolo.
- Los bytes, por la misma ruta, con el mismo permiso y las mismas cabeceras.

> **Cambio aditivo.** Un cliente que no conoce `attachments` en una respuesta lo ignora. Lo único nuevo para él: una respuesta que es solo un archivo, que antes no salía en el historial, ahora sale con `text: ""`.

### Si un archivo no se puede ver

`detail` es siempre uno de estos textos, estable, y nunca repite el nombre ni da más pistas. Los de `error` son los mismos.

| Respuesta | Qué ha pasado | Qué enseñar | ¿Reintentar? |
|---|---|---|---|
| `404 attachment_not_found` | No hay tal archivo en los últimos 1000 mensajes. **En uno de la persona**, también si OpenClaw ya no lo guarda | «Este archivo ya no está disponible.» | No |
| `410 attachment_deleted` | De una respuesta: el mensaje sigue, pero OpenClaw ya no tiene el archivo | «Este archivo se ha borrado. Pídele a Fogar que lo haga otra vez.» | No |
| `410 attachment_expired` | De una respuesta: era temporal y OpenClaw dice que caducó | «Este archivo ha caducado. Pídele a Fogar que lo haga otra vez.» | No |
| `413 attachment_too_large` | Pasa de 6 MiB, o del tope de OpenClaw. De la persona o de una respuesta | «Solo se abren y se guardan archivos de hasta 6 MB. Si lo tienes en el Mac, ábrelo desde ahí; si lo hizo Fogar, pídele uno más pequeño.» | No |
| `422 attachment_not_allowed` | De una respuesta: OpenClaw no deja entregar o descargar ese archivo (por su tipo, su origen o su configuración) | «OpenClaw no permite este archivo. Puedes probar a pedírselo a Fogar en otro formato.» | No |
| `409 attachment_pending` | De una respuesta: OpenClaw aún lo está guardando | «El archivo todavía no ha llegado» | Los bytes, no: vuelve a pedir el historial a los 12 s |
| `404 attachment_not_delivered` | De una respuesta: Fogar quiso entregarlo y no llegó (no existía o falló) | «El archivo no ha llegado. Pídeselo otra vez.» | No |
| `502 orchestrator_error` | OpenClaw rechazó la petición por otra causa | «No se ha podido abrir el archivo.» | Sí, si la persona lo pide |
| `503 orchestrator_unavailable`, `orchestrator_disconnected` | OpenClaw no responde | «Fogar no puede traer el archivo ahora.» | Sí, pasados unos segundos |
| `429 too_many_transfers`, `503 transfers_busy` | Demasiadas descargas a la vez | Nada: sigue cargando | Sí, tras `Retry-After` |

- **Borrado y caducado casi nunca se distinguen.** De un archivo normal, OpenClaw solo dice que no lo encuentra: es `attachment_deleted`. `attachment_expired` queda para cuando lo diga él.
- **Quien no puede ver la conversación** recibe lo mismo que en cualquiera de sus rutas, exista o no el archivo.
- Un código que no conozcas: enséñalo como `orchestrator_error`.
- **Cambio:** antes, un archivo de la persona de más de 6 MiB daba `502 orchestrator_error`.

**Eliminar no borra los archivos.** Viven en OpenClaw, no en el gateway: quitar un mensaje o eliminar una conversación no garantiza que se borren de su disco.

### Voz sin el WebSocket de conversación (5.0)

Un cliente que chatea por HTTP puede dictar y oír la respuesta sin abrir `/ws/stream` (que sigue siendo la vía para la voz continua, manos libres). Todo pide `conversations:write`: usa el STT y el TTS, que pueden costar dinero.

**Dictar: WebSocket `/speech/dictation`**, abierto solo mientras se graba. Transcribir **no inicia ningún turno ni toca ninguna conversación**: el cliente enseña el texto y, si quiere, lo envía con `POST /conversations/{id}/messages`.

1. Conecta y manda `{"protocol": 5, "token": "…"}`. Los cierres del handshake son los de `/ws/stream` (4000, 4001, 4002, 4003, 4010, 4011, 4900; §13), y 1011 `session setup failed` si la configuración del aparato es ilegible.
2. Envía el audio en frames binarios (PCM float32 LE mono a 16 kHz, el formato de §3) y `{"type": "end"}` al terminar la toma.
3. Recibes `transcription_partial` y `transcription` (`{"type", "text"}`, como en §12, incluido el campo opcional `applied_replacements` de la `transcription`). Una toma larga puede traer varias `transcription` (una por frase): el texto dictado es su concatenación (todas llevan el mismo `dictation_id`, si lo hay). Tras `end`, el gateway cierra con **1000** en cuanto no queda una frase a medias: si el STT ya había cerrado la última frase antes de `end`, cierra enseguida **sin repetir** esa `transcription`; una toma sin habla cierra 1000 sin ninguna.

With no audio for 10 s, or past 310 s (120 s until 5.19), the take ends as with `end`. With the STT `off`, or if a half-said phrase (one that already got a `transcription_partial`) gets no final within 10 s after `end`: close **4901 `speech unavailable`** (retry with backoff). **The same 4901 closes a take whose text may be incomplete** (#542): the STT reported lost or truncated text during it (the STT connection dropped and a phrase was cut, with the fogar transcriber or with ElevenLabs, or a final came with `complete:false`). After `end` only the final that answers it settles the take: a phrase the transcriber closed by itself (endpointing, silence timeout) is sent as a `transcription` but does not close the take, so the last phrase is not lost (#599); if the final of the phrase left open never comes, the take is 4901 `no_final` as above. The take is not cut: the rest of the dictation is transcribed and every `transcription` is sent as usual, and only the close is 4901 instead of 1000. An STT failure in the middle of a take: **1011 `internal error`**, explained like a 4901 (`stt_failed`, below). Each connection is one take, and there is **one dictation per device**: opening another closes the previous one with 4901. Removing, disabling or rotating the device's key closes its dictation at once with **4200**.

**Every 4901 and every 1011 of a take is explained** (additive; a client that does not know the type ignores it). Right before the close the gateway sends exactly one message, and none on a clean take (1000):

```json
{"type": "dictation_incomplete", "reason": "phrase_lost", "text_sent": true}
```

| `reason` | Meaning |
|---|---|
| `phrase_lost` | The transcriber connection dropped and a phrase was cut: the gateway withholds it (neither its `transcription` nor its partials) because it could say the opposite of what was said |
| `phrase_truncated` | The transcriber lost audio (back-pressure, `complete:false`): the `transcription` of that phrase did arrive, but part of it is missing |
| `no_final` | A half-said phrase got no final within 10 s after `end` |
| `speech_off` | The STT is `off` (the message comes before anything else; nothing was heard) |
| `replaced` | Another dictation of the same device took over this one |
| `stt_failed` | The STT failed in the middle of the take (the close is 1011, not 4901) |

`text_sent` is `true` if at least one `transcription` was sent in this take, `false` if none was (so the review box is empty). Ignore reasons you do not know and treat them as «the text may be incomplete».

**A client MUST, on this message, or on any 4901 or 1011 after it sent `end` (an older gateway sends no message), tell the person in plain words what happened and offer to repeat the dictation.** Never show an empty or a cut review box without saying why, and never send such a take by itself. Do not reopen the dictation on your own either (no automatic retry, with or without backoff): the person decides whether to repeat it. Suggested text (`es`): with `text_sent: true`, «Se perdió parte de lo que dijiste. Revisa el texto y complétalo, o repite el dictado»; with `text_sent: false`, «No se pudo transcribir lo que dijiste. Repite el dictado»; with `speech_off`, «La voz no está disponible ahora».

**Oír la respuesta: `speak: true`** en `POST /conversations/{id}/messages {"text", "speak": true}`. La voz del turno que responde a ese mensaje va **solo a tu aparato, por tu `/events`**, como eventos `audio` mezclados con sus `token`:

```json
{"type": "audio", "turn_id": "9f3c…", "conversation": "c1", "data": "<PCM16 LE mono 24 kHz en base64>"}
```

- Llegan al ritmo de reproducción y siempre **antes de su `turn_end`**.
- No llevan `id` ni se reenvían al reanudar. Mientras tu stream se reabre (cada ~25 s) el gateway los guarda, en orden, hasta que vuelve (como mucho 3 s desde que se cerró): llegan enteros, con el retraso de tu reconexión y luego algo más deprisa hasta recuperar el adelanto. No vacíes lo que estás reproduciendo al reconectar. En un corte más largo se pierde ese audio, nunca el texto; también lo pierde un stream que se reabre mientras otro del mismo aparato sigue abierto.
- Sin `/events` abierto no hay voz. Sin `speak`, el turno es solo texto.
- Como el `turn_end` de un turno con voz espera a su audio, el `turn_start` del siguiente turno de la misma conversación puede llegar antes. Separa por `turn_id` (por WebSocket esto nunca pasa).
- **Avisos con voz:** abre el stream con **`/events?audio=1`**. Si tu aparato es el dispositivo de avisos de una conversación (§10), su aviso suena ahí. También suenan ahí las frases de `POST /home/devices/{id}/say` (§18), con `conversation: null`. `audio` vale para el aparato: si abre dos streams, manda el último.

**Escuchar una respuesta ya terminada: `POST /conversations/{id}/messages/{message_id}/speech`**, con el `id` de esa respuesta en el historial: el `message_id` de su `turn_end` (§5, #465) si lo trae, o si no el de `GET …/messages`. El `message_id` de un `POST …/messages` (y el `id` de su `message` por `/events`) es el de tu mensaje, no el de la respuesta, y aquí da 404. Devuelve en streaming el audio como cuerpo de la respuesta (`audio/L16;rate=24000;channels=1`, el mismo PCM). No pasa por `/events`. El TTS solo se paga cuando alguien pulsa «escuchar». `404 message_not_found` si no es una respuesta del agente que puedas ver; `422 empty_message` si es solo un archivo, sin texto; `503 tts_unavailable` con el TTS `off` o caído. Si el TTS deja de dar audio 30 s (`PUSH_TTS_DRAIN_TIMEOUT_S`), el cuerpo termina ahí.

### Learning: the gateway pairs a dictation with the message it became

The gateway learns the person's vocabulary on its own; **no client has to report anything** (the TV, the phone or the Mac learn without a change). It works for any client that uses the Fogar Transcriber. There is no endpoint to call (`POST /me/vocabulary/corrections` of earlier drafts is not served: it answers **405**, like any other POST to a path the gateway does not have).

- **What it does.** Each final `transcription` of a **personal device** whose session went through the Fogar Transcriber with vocabulary support is kept **in the gateway's memory** as a pending dictation (its text, the person, the device, the `applied_replacements`). When that person sends a message through the gateway (`POST /conversations/{id}/messages`, `send` on `/ws/stream` or `POST /v1/chat/completions`), the gateway takes the pending dictation, and in the background (never delaying the send) asks the transcriber which changes between the dictation and the message look like a mis-heard word. A term is learned the second time the same change is made, a replacement rule the third; what is learned and unused for 60 days is forgotten.
- **Who and when.** Without more, only a dictation of **the same device**, at most **10 minutes** old, and **once** (taken by the first message). Several finals in a row from one device (a long take) are joined until the message is sent. With ElevenLabs, a fallback to it, an older transcriber, `off`, or a household device (no person) nothing is kept. If either text is over **2048 bytes** nothing is learned from that pair; a message that is the dictation unchanged is skipped.
- **`dictation_id` (optional, additive).** The final `transcription` carries `"dictation_id":"…"` (opaque; the same id for the joined finals of a take). A client that sends it back (`{"text":…,"dictation_id":"…"}` in the body of `POST …/messages` or in the `send` frame) pairs without guessing, even from another device of the same person. An id that is not that person's, unknown or expired pairs nothing (it is not a 4xx: the message is sent as usual). In the `send` frame only `[A-Za-z0-9_-]` ids of 1 to 64 characters count: any other `dictation_id` is ignored, as if the frame had none. `/v1/chat/completions` has no field for it: same device only.
- **The notice «Aprendido · Deshacer».** What was learned arrives on the person's `/events` as `vocabulary_learned` (§16, `GET /events`): `learned[].id` is the row id of `/me/vocabulary` / `/me/vocabulary/replacements`, so **Deshacer** is a `DELETE` of that row (it also blocks that pair for 60 days); `retired` are the `r<id>` of the **learned** rules the person undid twice in a row (deleted now and not relearned for 60 days; a manual rule is never deleted by undoing it, so it is never listed). The list in the dashboard «Mi vocabulario» shows the same, marked «Aprendida».
- **Privacy.** The dictation lives **only in memory**, at most 10 minutes or until the message that takes it, and a restart forgets it; it is never written to disk, a log or `audit_events`. The message is not kept anywhere by the learning (the conversation goes its normal way through OpenClaw). The pair travels to the transcriber over `http` on the loopback/LAN and the transcriber neither stores nor logs it. Only the changed words (counters, `vocabulary_candidates`) and what is learned are stored.

---

## 17. Puente de Home Assistant (`/ws/ha`)

Lo usa la integración `fogar` de Home Assistant (una sola instancia por gateway). No es una sesión de conversación: no hay agente, canal, voz ni turnos, y no depende de OpenClaw (con OpenClaw caído el puente se abre igual). La conexión la abre siempre la integración hacia el gateway. Se identifica, queda conectada y, desde la I2 (#462), abre por el mismo socket un túnel hacia la API WebSocket de Home Assistant (ver «Túnel de la API de Home Assistant» más abajo).

### Permiso y cómo se concede

`/ws/ha` pide el scope **`homeassistant:bridge`**. Solo puede tenerlo un aparato **del hogar** de tipo **`ha`**: una persona no, ni siquiera el dueño, y otro tipo de aparato tampoco. Se concede al abrir el código, que aprueba un administrador: `fogar-gw pair --type ha` propone por defecto `conversations:read`, `conversations:write`, `home:read`, `homeassistant:bridge` y `home:announce` (§18) (en el panel, la casilla «Puente de Home Assistant» marca el código como de tipo `ha` y le añade el permiso; con otro tipo, 422 `scope_not_allowed`). Un aparato `ha` que ya existía (p. ej. el de la 5.1) no lo gana solo y su `/ws/ha` cerrará con 4011: dale el permiso con `fogar-gw clients edit <ref> --set 'scopes:=["conversations:write","home:read","homeassistant:bridge","home:announce"]'` (con `home:announce`, el de §18) o empareja uno nuevo. Si cambias el tipo de un aparato `ha` a otro, pierde también el permiso guardado. El permiso efectivo es el guardado ∩ el tope de hoy, así que cambiar el tipo del aparato o quitarle el scope corta el puente en la siguiente revalidación.

### Handshake

Primer mensaje, JSON de texto, con los mismos límites que `/ws/stream` (`HANDSHAKE_MAX_BYTES`, `HANDSHAKE_TIMEOUT_S`):

```json
{"protocol": 5, "token": "fgr_…", "ha_version": "2026.11.2", "integration_version": "0.3.0"}
```

- `protocol` debe ser 5; otro valor cierra con 4003 antes de validar nada.
- `token`: la credencial del aparato (la de `POST /pair`).
- `ha_version` e `integration_version`: opcionales, hasta 32 caracteres (`[\w.+-]`); se enseñan en el estado del gateway. Un valor más largo, con otros caracteres o de otro tipo (un número, una lista…) se guarda como `null` y no rechaza el handshake. Los campos desconocidos se ignoran.

### `ready`

```json
{"type": "ready", "gateway": "mi-servidor", "version": "5.2.0", "protocol": 5}
```

### Tras el `ready`

- El gateway no manda nada hasta que la integración abre el túnel (`ha_ws_opened`); entonces le manda órdenes de HA. El keepalive es el ping/pong de la librería WebSocket; **no hay cierre por inactividad**.
- Lo que mande el cliente y no sea del túnel se ignora sin cerrar: `pong`, tipos desconocidos, frames binarios y JSON inválido. Los mensajes del túnel mal formados también se ignoran (ver más abajo).
- **Revalidación:** cada `SESSION_REVALIDATE_INTERVAL_S` el gateway vuelve a comprobar la credencial: borrada, desactivada o con la clave rotada, cierre 4200; sin `homeassistant:bridge`, 4011. Retirar, desactivar o rotar la clave desde el panel o la CLI lo cierra al momento con 4200.
- **Una sola conexión por gateway:** si conecta otra **del mismo aparato**, la anterior se cierra con **4201** y la nueva entra. Si conecta una **de otro aparato** mientras hay un puente vivo, se rechaza **la que entra**: cierre **4201** antes del `ready` (el vivo no se toca; el gateway lo anota con un WARNING y lo cuenta en `handshake_rejected.bridge_busy`). No reconectes solo ante 4201: hay una instancia de más. **Para cambiar de instancia de Home Assistant** basta con emparejar la nueva: al canjearse un código que crea un aparato `ha` del hogar, el gateway **retira los puentes `ha` anteriores** de ese hogar, los `ha` con `homeassistant:bridge` guardado (como `DELETE /home/devices/{id}`: clave inservible y `device_removed` por `/events`), y su puente, si estaba vivo, se cierra con **4200**; el gateway lo libera antes de cerrar su socket, así que el nuevo entra sin 4201 aunque el viejo aún no haya terminado de cerrar. Un `ha` sin ese permiso (p. ej. la clave que la 5.1 usaba como token del agente OpenAI de HA, `/v1`) no se toca. Solo afecta al tipo `ha`; emparejar otro tipo no toca nada, y la regla del 4201 sigue protegiendo de un token robado (un `ha` creado de otra forma, por `POST /home/devices`, no revoca el anterior). `fogar-gw pair --type ha` y el panel avisan antes («Sustituye al Home Assistant emparejado ahora (<nombre>)»). Un puente cuyo socket ya murió pero que el gateway aún no ha dado por caído también cuenta como vivo hasta que se detecta.
- Si el gateway se reinicia o se para, cierra con 1012: reconecta con espera.

### Túnel de la API de Home Assistant (I2)

Tras el `ready`, la integración abre una conexión WebSocket con HA **dedicada al túnel** y reenvía por `/ws/ha` los mensajes de la API de HA en los dos sentidos. El gateway es el cliente de esa API: con ella mantiene una copia viva de la casa (plantas, áreas, dispositivos, entidades con su estado, etiquetas) y la sirve en `/home/ha` (solo lectura). Ningún token de HA pasa por el gateway: la integración nunca reenvía `auth_required`, `auth` ni `auth_ok`.

| Sentido | Mensaje | Qué es |
|---|---|---|
| integración → gateway | `{"type": "ha_ws_opened", "ha_version": "2026.11.2"}` | La integración abrió la API de HA y se autenticó (`auth_ok`). Desde aquí el gateway manda órdenes; los `id` empiezan en 1. `ha_version` opcional, hasta 32 caracteres (otro valor es `null`). Cada `ha_ws_opened` reinicia el túnel y la sincronización |
| integración → gateway | `{"type": "ha_ws_closed", "reason": "auth_invalid" \| "disabled" \| "unavailable"}` | La conexión interna con HA se cayó, se rechazó o se cortó a propósito: las órdenes pendientes fallan y la copia se borra. `auth_invalid` (HA rechazó al usuario «Fogar») deja la copia `auth_invalid` y es lo único que hay que arreglar en HA; `disabled` (I3, #464: el interruptor de la integración) la deja `disabled`; cualquier otro `reason` (o ninguno) cuenta como `unavailable` y la deja `disconnected` |
| los dos sentidos | `{"type": "ha_ws", "payload": {…}}` | Un mensaje de la API de HA tal cual (`result`, `event`; las órdenes del gateway: `subscribe_events`, `config/…/list`, `get_states`…). `payload` es un objeto |
| integración → gateway | `{"type": "ha_ws_part", "data": "…", "last": false}` | Un trozo de un `ha_ws` que serializado pasaría de 1 MiB |

**Reglas**

- **Conexión dedicada, `id` del gateway.** La integración no manda nada propio por esa conexión (ni `ping`, ni suscripciones, ni `supported_features`: sin `coalesce_messages`) y reenvía los `id` sin tocarlos. Si necesita la API para otras cosas, abre otra conexión.
- **Trozos.** La integración serializa el mensaje completo (`{"type":"ha_ws","payload":…}`) y lo parte por **caracteres Unicode** (nunca por bytes) en trozos de como mucho **200 000** caracteres, para que cada frame quede bajo el tope de 1 MiB en UTF-8. El gateway concatena los `data` hasta `last: true` y procesa el resultado como un `ha_ws`. Tope de un mensaje reunido: `HA_WS_MAX_MESSAGE_BYTES` (32 MiB); las órdenes del gateway son pequeñas y nunca se parten.
- **El usuario «Fogar» de HA es administrador**: `homeassistant/expose_entity/list` lo exige. Si HA rechaza esa orden, la sincronización sigue y las entidades llevan `exposed: null`.
- **La exposición a Assist se relee** (I3, #464): HA no avisa cuando cambia, así que con la copia `ready` el gateway vuelve a pedir `homeassistant/expose_entity/list` cada **30 s** y también tras cada `entity_registry_updated` (con la relectura de esa lista). Un cambio de exposición hecho en HA tarda, por tanto, hasta unos 30 s en llegar a Fogar. Si una relectura falla, **todas** las entidades pasan a `exposed: null` hasta la siguiente lectura buena, y mientras tanto los miembros y los aparatos del hogar no pueden actuar (ver «Control de la casa»). Si la exposición cambia, el SSE manda un `snapshot` nuevo.
- **Sincronización** en cada `ha_ws_opened`: suscripción a `state_changed` y a los cinco `*_registry_updated`, luego las listas (`floor`, `area`, `device`, `entity`, `label`), `get_states` y `expose_entity/list`; la copia se cambia de golpe, nunca se sirve a medias. Un `*_registry_updated` vuelve a pedir esa lista (ráfagas agrupadas en 1 s); un `entity_registry_updated` que cambia qué entidades hay o qué está expuesto vuelve a pedir además el registro de aparatos y `get_states`, y una lista de exposición que cambia, los registros de aparatos y entidades y `get_states`, en la misma ronda agrupada: así lo recién expuesto llega con su estado y lo que se deja de exponer desaparece, aunque la integración solo deje pasar lo expuesto. Las entidades que un `entity_registry_updated` da de alta, de baja o renombra (`entity_id`, `old_entity_id`) salen de la copia hasta aplicar la lista nueva: mientras no se sabe qué hay detrás, `404 entity_not_found`. Si un paso falla, la copia queda `unavailable` y se reintenta con espera (1 s hasta 60 s) mientras el túnel siga abierto. Cada orden espera su `result` `HA_WS_REQUEST_TIMEOUT_S` (10 s); de un error de HA el gateway solo conserva su `code`.
- **Aliases and platform of the copy.** Each entity carries `platform` (the integration domain, e.g. `mobile_app`; `null` if HA gives none or it is not shaped like a domain, `[a-z0-9_]{1,64}`) and `aliases` (what the user typed in HA; at most 10, each trimmed and cut to 64 characters; HA's `null` entry, "the computed name", is skipped). Each area carries `aliases` with the same bounds. `platform` and the area aliases come with `config/entity_registry/list` and `config/area_registry/list`; entity aliases do **not** (HA only puts them in the extended entry), so the gateway asks `config/entity_registry/get_entries` for the enabled entities, 200 ids per request, after the exposure read, at every sync and with every entity registry refetch. A failed or odd reply (including `not_allowed` from an integration that does not allow the command yet) is **no aliases**, never a failed sync: aliases only help to find an entity. Each entity also carries `registry_id`, HA's internal registry id (`null` for an entity outside the registry): it survives a rename and tells apart two devices that had the same `entity_id`.
- **La integración solo deja pasar estas órdenes** (lista blanca, fogarhome/fogar-home-assistant#22): `get_states`, `unsubscribe_events`, `config/{floor,area,device,entity,label}_registry/list`, `config/entity_registry/get_entries`, `homeassistant/expose_entity/list`, `subscribe_events` solo con `state_changed` o un `*_registry_updated` de esos cinco, y `call_service` solo con los pares dominio/servicio del catálogo de acciones (I3). Cualquier otra no llega a HA: vuelve un `result` con `success: false` y `code: not_allowed`. **Ampliar lo que el gateway pide por el túnel o el catálogo obliga a ampliar esa lista en la integración.**
- **La copia solo guarda atributos de una lista permitida** de 25: los 11 de la I2 (`unit_of_measurement`, `device_class`, `state_class`, `icon`, `brightness`, `color_mode`, `current_temperature`, `temperature`, `hvac_action`, `current_position`, `percentage`) y los 14 que la I3 (#464) necesita para validar una acción y pintar su control (`supported_features`, `supported_color_modes`, `min_color_temp_kelvin`, `max_color_temp_kelvin`, `color_temp_kelvin`, `rgb_color`, `hvac_modes`, `min_temp`, `max_temp`, `target_temp_step`, `volume_level`, `is_volume_muted`, `code_format`, `code_arm_required`). Nunca `entity_picture`, tokens de cámaras, los `media_*` de contenido (título, artista, imagen) ni otro atributo. Tampoco guarda las entidades deshabilitadas. Vive solo en memoria, nunca en la BD.
- **Reintento de la integración.** Tras `ha_ws_closed`, la integración reintenta sola con espera y manda otro `ha_ws_opened` al volver. Una integración que no manda `ha_ws_opened` sigue conectada; la copia queda `disconnected`.

**Qué ignora y cuenta el gateway (el puente no se cierra)**

- Mensajes del túnel de un puente sustituido (`frames_ignored.stale`) y mensajes mal formados (`ha_ws` sin `payload` objeto, `ha_ws_part` sin `data` texto y `last` booleano: `frames_ignored.invalid`).
- Un `ha_ws` o `ha_ws_part` antes de `ha_ws_opened` (`dropped.before_open`) o con un `id` desconocido (`dropped.unknown_id`). No cuentan como desconocidos los `result` de las bajas (`unsubscribe_events`) que manda el gateway al resincronizar, ni el `result` tardío o los `event` de una suscripción cuyo `result` no llegó a tiempo: esa suscripción también se da de baja en la siguiente resincronización.
- Un mensaje reunido que supera el tope (`dropped.too_large`), o un `ha_ws` que llega con un mensaje partido a medias o un reensamblado que no es un `ha_ws` (`dropped.interrupted`): se descarta y se resincroniza. Si pasa durante una sincronización, esa sincronización falla (`unavailable`, `syncs.failed`) y se reintenta con la misma espera; con la copia lista, la primera resincronización es inmediata y otra antes de 60 s espera el doble que la anterior (1 s hasta 60 s), así que un mensaje que siempre llega demasiado grande nunca provoca un bucle.
- Contadores en `gateway_stats` (`home_assistant`): túneles abiertos y cerrados, sincronizaciones `ok`/`failed`, órdenes con plazo vencido, trozos recibidos.

**Estado y API de lectura.** La copia está `disconnected` (sin puente o sin túnel), `syncing`, `ready`, `unavailable` (falló, reintentando), `auth_invalid` o `disabled` (cortado desde Home Assistant con el interruptor de la integración; I3). `auth_invalid` y `disabled` duran hasta el siguiente `ha_ws_opened`; si entretanto el puente se desconecta, la copia pasa a `disconnected` (una integración que reconecta con el interruptor apagado vuelve a mandar `ha_ws_closed` `disabled`). `/system/state` `home_assistant.tunnel` da `{status, synced_at, entities}`; `fogar-gw status` lo resume como `N entidades`, `sincronizando`, `sin túnel` (`disconnected`), `HA no responde` (`unavailable`), `HA rechazó al usuario Fogar` (`auth_invalid`) o `cortado desde HA` (`disabled`). Fuera de `ready` no hay copia: el panel deja de enseñar la casa anterior y, lista, dice cuándo se sincronizó. Con `home:read` **o** `home:control` (quien controla la casa tiene que verla; sin ninguno, `403 missing_scope` con `scope="home:read"`):

- `GET /home/ha`: `{status, ha_version, synced_at, counts: {floors, areas, devices, entities}}`, siempre 200.
- **Quién ve qué:** la máquina ve la copia entera. Nadie más ve lo personal, esté expuesto o no: `person.*`, `device_tracker.*`, `zone.*` y las entidades de la app del móvil y de las integraciones de ubicación (`mobile_app`, `icloud`, `life360`, `owntracks`, `gpslogger`, `traccar`) y de las que dicen dónde está alguien o cuánto tarda en llegar (`proximity`, `bermuda`, `private_ble_device`, `ibeacon`, `mqtt_room`, `waze_travel_time`, `google_travel_time`, `here_travel_time`), ni los aparatos que solo tienen eso; es la misma regla que aplican las herramientas del agente. Un sensor configurado por YAML sin `unique_id` no tiene registro ni, por tanto, plataforma: no se reconoce como personal. Un aparato con `home:admin` ve el resto de la copia; cualquier otro (`home:read` o `home:control` sin `home:admin`) solo ve las entidades con `exposed: true` (expuestas a Assist), tanto en `GET /home/ha/home` y en los `snapshot` del stream como en sus eventos `state`; de `devices` solo le llegan los aparatos de esas entidades; una entidad con `exposed: null` (HA no dijo) tampoco le llega. `counts.entities` de `GET /home/ha` sigue siendo el total.
- `GET /home/ha/home`: la copia (`as_of`, `floors`, `areas`, `devices`, `entities`, `labels`; cada entidad con `state`, `last_changed`, `attributes` permitidos, `area_id` efectivo, `exposed`, `hidden`, `platform`, `aliases`…; cada área, además, `aliases`). Si no está `ready`: `503 {"detail": {"code": "ha_unavailable", "status": "…"}}`; el mensaje de HA nunca sale.
- `GET /home/ha/stream` (SSE, `retry: 1000`): primero `status` y, si está `ready`, `snapshot`; luego `state` (`{entity_id, state, last_changed, attributes}` o `removed: true`; no se manda si la entidad que ve el cliente queda igual, p. ej. cambia solo un atributo que no se guarda), un `snapshot` nuevo tras cada cambio de listas, de exposición o resincronización, y también (uno por ráfaga, al segundo) cuando una entidad aparece o vuelve (una integración recargada, una entidad sin registro) o le cambia algo que un `state` no lleva (su nombre por `friendly_name`, su `device_class`), `status` al cambiar y `controls` (sin más campos) cuando cambia el ajuste de una entidad (`PUT`/`DELETE /home/ha/policies`): lo que dice `GET /home/ha/controls` puede haber cambiado para cualquiera, vuelve a pedirlo. Cada stream dura como mucho **10 minutos** (`HA_STREAM_MAX_S`, 600 s); se corta antes si el aparato se retira, se desactiva o cambian sus permisos o los de su persona (al reconectar ve lo que le toca ahora), si el lector va lento o si el gateway se apaga.
- **Reanudar sin bajar la casa otra vez.** `snapshot`, `state`, `status` posteriores y `controls` llevan `id:` (un número que siempre sube, también entre reinicios; el primer `status` de cada conexión no lleva). Reconecta con `Last-Event-ID: <el último id recibido>`: si lo perdido sigue en el historial de la copia (lo emitido desde la última foto, hasta 1000 eventos), el gateway manda `status` y solo esos eventos, sin `snapshot`, y el cliente sigue con la copia que tenía. Si no se puede (hubo una foto nueva después, el hueco es más largo, el id es de otro proceso o no es un número, o al aparato se le cortó el stream por un cambio de permisos), manda `status` y un `snapshot` entero, como en una conexión nueva. Sin `Last-Event-ID`, siempre la foto. `fetch` no manda la cabecera solo (`EventSource` sí): el cliente guarda el id y la pone él.

### Control de la casa (I3)

Desde la I3 (#464) Fogar también **actúa** sobre Home Assistant: el panel (vista «Casa») y cualquier cliente con la API. No es una pasarela de servicios de HA: solo existe un catálogo cerrado de acciones, cada orden toca **una** entidad y una política decide quién puede qué. El gateway nunca recibe ni manda un `code` de alarma o cerradura.

**Permiso.** Actuar pide **`home:control`** (§0, «Permisos»):

- lo incluye `home:admin` (dueños y administradores que iniciaron sesión pidiéndolo) y nada más lo incluye; la máquina (`X-Admin-Token`) puede siempre;
- un **miembro** puede tenerlo (su tope es `conversations:*` + `home:control`) y un **aparato del hogar** de cualquier tipo también (tope: `conversations:*`, `home:read`, `home:control`);
- nadie lo gana solo: un login lo pide en `scopes`; a un aparato del hogar se lo da un administrador al abrir el código (`fogar-gw pair --scope home:control`, o la casilla «Controlar la casa» del panel) o editándolo. Un código de emparejamiento no lo propone por defecto, tampoco `pair --type ha`.

**Catálogo (v1).** Cada acción es el servicio de HA del mismo nombre en el dominio de la entidad. Lo que no está aquí no existe para Fogar (ni otro servicio, ni otro parámetro):

| Dominio | Acción | Parámetros | Nivel |
|---|---|---|---|
| `light` | `turn_on` | opcionales: `brightness_pct` entero 0–100 (si la luz regula), `color_temp_kelvin` entero en el rango de la entidad (si tiene el modo `color_temp`; sin rango publicado, 2000–6535), `rgb_color` `[r, g, b]` enteros 0–255 (si tiene un modo de color) | cotidiana |
| `light` | `turn_off`, `toggle` | — | cotidiana |
| `fan` | `turn_on`, `turn_off`, `toggle` | — | cotidiana |
| `switch`, `input_boolean` | `turn_on`, `turn_off`, `toggle` | — | **delicada**, clasificable |
| `fan` | `set_percentage` | `percentage` entero 0–100 | cotidiana |
| `cover` | `close_cover`, `stop_cover` | — | cotidiana |
| `cover` | `open_cover`, `set_cover_position` | `position` entero 0–100 (solo `set_cover_position`) | según su `device_class`: cotidiana con `blind`, `curtain`, `shade` o `awning`; **delicada** con `garage`, `gate` o `door`; **delicada**, clasificable, con cualquier otra (`shutter`, que puede ser un garaje, `window`, `damper`…) o sin ninguna |
| `climate` | `set_temperature` | `temperature` número entre `min_temp` y `max_temp` de la entidad (sin ellos, 5–35) | cotidiana |
| `climate` | `set_hvac_mode` | `hvac_mode`, uno de los `hvac_modes` de la entidad | cotidiana |
| `climate` | `turn_on`, `turn_off` | — | cotidiana |
| `media_player` | `media_play`, `media_pause`, `media_stop`, `media_next_track`, `media_previous_track`, `turn_on`, `turn_off` | — | cotidiana |
| `media_player` | `volume_set` | `volume_level` número 0–1 | cotidiana |
| `media_player` | `volume_mute` | `is_volume_muted` booleano | cotidiana |
| `scene`, `script` | `turn_on` | — | **delicada** (lo que hacen puede cambiar después: no se clasifican) |
| `button`, `input_button` | `press` | — | **delicada**, clasificable |
| `lock` | `lock` | — | cotidiana |
| `lock` | `unlock`, `open` | — | **delicada** |
| `alarm_control_panel` | `alarm_arm_home`, `alarm_arm_away`, `alarm_arm_night` | — | cotidiana |
| `alarm_control_panel` | `alarm_disarm` | — | **delicada** |
| `valve` | `close_valve` | — | cotidiana |
| `valve` | `open_valve`, `set_valve_position` | `position` entero 0–100 (solo `set_valve_position`) | **delicada** |
| `siren` | `turn_off` | — | cotidiana |
| `siren` | `turn_on` | — | **delicada** |
| `vacuum` | `start`, `pause`, `stop`, `return_to_base` (cada una solo si la entidad tiene su bit de `supported_features`: 8192, 4, 8 y 16) | — | cotidiana |

Una entidad de la integración `switch_as_x` de HA (un interruptor que HA enseña como luz, ventilador, persiana, cerradura, sirena o válvula: puede ser el relé de un portón) no tiene el nivel de su dominio: **todas** sus acciones son **delicadas** y clasificables, como un `switch`. El suelo de seguridad (abrir una cerradura, un garaje, una cancela o una puerta) sigue sin poder rebajarse.

- **Lo que la entidad soporta lo decide el gateway, no HA:** una acción que pide un bit de `supported_features` que la entidad no tiene (posición de una persiana, volumen de un reproductor, `lock.open`…) no existe para esa entidad. Sin `code`: armar una alarma con `code_arm_required: true` o desarmar una con `code_format` tampoco existe. Una cerradura que pide código no se sabe de antemano: HA la rechaza y sale `ha_action_failed`.
- **Parámetros:** salvo en `light.turn_on`, el parámetro de una acción es obligatorio. Los tipos son estrictos: un entero es un entero JSON (`40`, no `"40"` ni `40.0` ni `true`); un número, entero o decimal finito. Uno desconocido, de más, fuera de rango o que la entidad no admite es `invalid_params`; a HA solo llegan los parámetros validados.
- Ampliar el catálogo es un cambio deliberado del gateway.

**Política.** Cada acción es cotidiana o delicada (el riesgo está en la acción: cerrar una cerradura es cotidiano, abrirla es delicado). La decisión es `allow`, `confirm` o `deny` con su motivo:

| Quién llama | Acción cotidiana | Acción delicada |
|---|---|---|
| La máquina, o un aparato con `home:admin` | `allow` | `confirm` |
| Un aparato con `home:control` y sin `home:admin` (un miembro, un aparato del hogar, o el de un dueño que no pidió `home:admin`) | `allow` solo si la entidad está expuesta a Assist (`exposed: true`); si no, para él no existe (404 en el `POST`; la política en sí diría `deny` `not_exposed`) | `deny` `delicate_requires_admin` |

- **Admin lo decide el aparato, no la persona:** cuenta tener `home:admin` entre los permisos efectivos de ese aparato.
- **Suelo de seguridad física y sus límites.** Aparte del catálogo, el gateway nunca deja por debajo de delicada (`sensitive`) `lock.unlock`, `lock.open`, `alarm_control_panel.alarm_disarm` y `open_cover`/`set_cover_position` de un `cover` con `device_class` `garage`, `gate` o `door`. Ese suelo se basa en el dominio y el `device_class`. Lo que podría abrir algo por otra vía (un garaje expuesto como `switch` o `button`, un `cover` sin `device_class`, un `script` o una `scene`) es delicado en el catálogo. **No cubre** `siren.turn_off` (callar una sirena) ni una entidad que Home Assistant presente con otro tipo (un relé convertido en `light` o en persiana con «Cambiar el tipo de dispositivo», o un grupo que lo envuelva; también el interruptor de la propia integración): para esas, un admin pone el ajuste `all_delicate` o `blocked` (abajo).
- **Lo desconocido pide permiso.** Las acciones «clasificables» de la tabla son delicadas solo porque el gateway no sabe qué hay detrás. Un admin puede marcar esa entidad como `everyday` («Cotidiana») y entonces cuentan como cotidianas. Vale solo para ellas (nunca baja una cerradura, una alarma, una válvula, una sirena, un garaje, una escena ni un script, aunque la fila se escriba a mano en la BD) y solo mientras la entidad sea la misma: el gateway guarda el id interno que HA le da en su registro, y si otro aparato acaba con el mismo `entity_id`, vuelve a pedir permiso.
- **El interruptor de la integración de Fogar** (un `switch` cuya `platform` es `fogar`, el que corta el acceso a la casa) está siempre bloqueado desde Fogar (`entity_blocked`), tenga el `entity_id` que tenga y diga lo que diga su ajuste.
- **Ajuste por entidad** (lo pone un admin, `/home/ha/policies`): `blocked` = nadie actúa sobre ella desde Fogar, tampoco un admin ni la máquina (`deny` `entity_blocked`; se sigue viendo); `all_delicate` = todas sus acciones cuentan como delicadas; `everyday` = lo clasificable cuenta como cotidiano. Sin ajuste manda el catálogo.
- **Reglas de la casa** (`/home/ha/rules`): lo que una regla prohíbe a quien llama es `deny` `house_rule`, también si es admin, y no se arregla confirmando ni aprobando. La entidad se sigue viendo.
- **Falla cerrado:** `exposed` `false` o `null` (HA no dio la lista, o su relectura falló) es `not_exposed` para quien no es admin (en la política; en el `POST` ya es un 404, ver abajo); un ajuste guardado con un modo que el gateway no conoce cuenta como `blocked`; cualquier fallo al decidir es `deny` `policy_error`.
- **Confirmación:** una acción `confirm` solo se manda a HA si el cuerpo trae `"confirm": true`. Es la confirmación de intención de la persona en pantalla (el cliente pregunta y repite la orden), no una segunda credencial. En una acción `allow`, `confirm` se ignora.

**`POST /home/ha/entities/{entity_id}/actions`** (`home:control`)

```json
{"action": "turn_on", "params": {"brightness_pct": 40}, "confirm": false}
```

`action` es obligatoria; `params` (objeto) y `confirm` (booleano) son opcionales; cualquier otra clave se rechaza. A HA se manda `call_service` con ese dominio y servicio, `service_data` = los parámetros validados y `target.entity_id` = la entidad. La respuesta no trae el estado nuevo: llega por el `state` del SSE de siempre. Las comprobaciones van en este orden y gana la primera que falla; los errores son `{"detail": {"code": …, …}}` salvo `missing_scope`, que conserva su forma (§0):

| Caso | Respuesta |
|---|---|
| Sin credencial válida | 401 |
| Sin `home:control` | 403 `{"detail": "missing_scope"}` (`WWW-Authenticate` con `scope="home:control"`) |
| `entity_id` que no tiene la forma `dominio.objeto` en minúsculas (`[a-z0-9_]+\.[a-z0-9_]+`) | 404 `entity_not_found`, sin mirar la copia, la BD ni HA |
| La copia no está `ready` | 503 `ha_unavailable` + `status` |
| La entidad no está en la copia, o quien llama no es admin (sin `home:admin`) y la entidad no está expuesta a Assist (`exposed` `false` o `null`): para él no existe, igual que `/home/ha/home`, el stream y `controls` | 404 `entity_not_found` (idéntico en ambos casos, antes de mirar el cuerpo, la acción o la política; sin fila en el registro) |
| El cuerpo no es JSON, le falta `action`, trae una clave de más o un tipo equivocado (`"confirm": 1`) | 422 `invalid_params` + `field` (`action`, `params`, `confirm` o `body`) y `error` (`missing`, `unknown` o `type`) |
| La acción no está en el catálogo para ese dominio, o la entidad no la soporta | 422 `unsupported_action` (gana a los parámetros) |
| Parámetros inválidos | 422 `invalid_params` + `field` (el nombre del parámetro, o `params`) y `error` (`missing`, `unknown`, `type`, `range` o `choice`); nunca el valor |
| La política deniega | 403 `action_not_allowed` + `reason` (`delicate_requires_admin`, `entity_blocked`, `house_rule` o `policy_error`; `not_exposed` ya no sale en este `POST`: lo no expuesto es 404 para quien no es admin, y la política sigue denegándolo por si acaso) |
| La política pide confirmación y no llega `confirm: true` | 409 `confirmation_required` (no se manda nada a HA) |
| Un acto delicado (`sensitive`) confirmado, y el gateway no puede apuntarlo en la auditoría antes de mandarlo | 503 `audit_unavailable` (no se manda nada a HA; se puede repetir) |
| HA no contesta en `HA_WS_REQUEST_TIMEOUT_S` (10 s) | 504 `ha_timeout` |
| El túnel se cerró, se reabrió o se resincronizó con la orden en vuelo (o la copia dejó de estar lista justo antes de mandarla) | 503 `ha_unavailable` + `status`, enseguida, sin esperar el plazo |
| HA devuelve un error | 502 `ha_action_failed`, con `ha_code` solo si el código de HA tiene la forma `[a-z_]{1,64}`; el mensaje de HA nunca sale |
| Hecho | 200 `{"ok": true}` |

- **Un solo hogar:** la copia de HA es una por gateway y los ajustes y el registro son del hogar único. Un aparato de otro hogar recibe `403 {"detail": {"code": "ha_other_home"}}` en la acción, `controls`, `policies` y `actions`.
- **Un 504 o un 503 con la orden ya enviada no dice que no se ejecutó:** HA pudo recibirla y hacerla. El cliente no debe repetirla a ciegas (un `toggle` repetido deshace el anterior); que mire el estado que le llega por el SSE.
- La entidad se vuelve a mirar justo antes de decidir: si desaparece o deja de estar expuesta entre el `GET /home/ha/controls` y el `POST`, la respuesta es la de ese instante (404, 403), nunca un 500.
- Una orden que falla solo afecta a esa orden: ni el puente ni la copia cambian por ella.

**`GET /home/ha/controls`** (`home:read` o `home:control`). Lo que quien llama puede hacer ahora mismo, para pintar los controles:

```json
{"entities": {"light.salon": [{"action": "turn_on", "level": "everyday", "decision": "allow", "reason": null}],
              "lock.entrada": [{"action": "lock", "level": "everyday", "decision": "allow", "reason": null},
                               {"action": "unlock", "level": "delicate", "decision": "confirm", "reason": null}]}}
```

Solo aparecen las entidades con alguna acción del catálogo que soporten, y de cada una solo esas acciones. `level` es `everyday` o `delicate` (el del catálogo, sin el ajuste: una entidad marcada «Cotidiana» sale `delicate` con `allow`); `decision`, lo que respondería la política (`allow`, `confirm`, `deny`) y `reason`, su motivo si es `deny`. Quien no es admin (`home:admin`) no ve las entidades que no están expuestas a Assist: no aparecen (como en `/home/ha/home`), en vez de salir con `deny` `not_exposed`. A quien ve la casa con `home:read` pero **sin `home:control`** todas las filas le llegan `deny` con `reason: "missing_scope"`. Si la copia no está `ready`, `503 ha_unavailable`. Es una foto: vuelve a pedirla cuando el SSE mande un `snapshot` (cambió la exposición o las listas) y tras cambiar un ajuste; el `POST` decide siempre de nuevo.

**`/home/ha/policies`** (`home:admin`): el ajuste por entidad. Es configuración y vive en la BD (a diferencia de la copia).

- `GET /home/ha/policies` → `{"policies": [{entity_id, mode, updated_at, updated_by_actor, updated_by, known}], "classifiable": [entity_id…], "unclassified": [entity_id…]}`. Las dos últimas listas son de la copia de ahora (vacías sin ella) y no traen las entidades ocultas en HA: `classifiable`, las que admiten `everyday`; las dos llegan vacías a quien no puede abrir puertas (`house.open`). `unclassified`, las que piden permiso solo por ser desconocidas y no tienen un ajuste que valga (una `everyday` dada a otra entidad del registro tampoco vale). Los ajustes van por `entity_id`. `mode` es lo guardado tal cual; `known: false` señala un valor fuera del contrato (que la política trata como `blocked`). `updated_by_actor` dice quién lo puso: `"machine"` (la máquina) o `"device"` (un aparato); `updated_by` es `{id, name}` de ese aparato, o `null` si fue la máquina o si el aparato ya no existe (se borró a su persona): con `updated_by_actor: "device"` y `updated_by: null`, fue un aparato borrado, no la máquina. Incluye los ajustes de entidades que ya no están en HA (se conservan: pueden volver), para poder borrarlos.
- `PUT /home/ha/policies/{entity_id}` con `{"mode": "all_delicate" | "blocked" | "everyday"}` → `{"ok": true}`. Pide además poder abrir puertas (`house.open`), igual que el `DELETE`. La entidad tiene que estar en la copia: `404 entity_not_found` (también con un id de forma rara), `503 ha_unavailable` sin copia, `422 invalid_params` (`field: "mode"`, `error: "choice"`, o el cuerpo mal formado). Con `everyday`, además, `422 not_classifiable` (nada de esa entidad es clasificable) y `422 no_registry_id` (HA no le da un id propio, p. ej. un interruptor de YAML sin `unique_id`).
- `DELETE /home/ha/policies/{entity_id}` → `{"ok": true}` y vuelve a mandar el catálogo; `404 entity_not_found` si no había ajuste. No mira la copia.

**`/home/ha/rules`** (`home:admin` y el permiso «Roles»): qué no puede tocar cada persona o cada rol.

- `GET` → `{"rules": [{id, user_id, role, target, entity_id, registry_id, device_id, area_id, domain, effect, created_at, people, household}]}`. `people`, las personas a las que alcanza hoy; `household`, si alcanza a los aparatos y las conversaciones del hogar (el rol `member`).
- `POST` con `user_id` o `role` (`admin`, `member` o el id de uno propio), `target` (`entity`, `device`, `area_domain`, `area`, `domain` o `all`), justo los campos de ese objetivo y `effect` (`deny` o `allow`) → 201 con la regla. `422 invalid_params` con `field` (también algo que no está en la copia), `404 entity_not_found`, `503 ha_unavailable` sin copia, `422 owner_has_no_rules`, `409 rule_exists` (mismo sujeto y objetivo; para cambiar el efecto, quita la otra), `409 too_many_rules`, `409 role_changed`.
- `DELETE /home/ha/rules/{id}` → 204, o `404 rule_not_found`.
- `GET /home/ha/rules/reach` con `user_id` o `role` (uno de los dos: `422 invalid_params`, `field: "subject"`) → `{"can": [entity_id…], "cannot": [entity_id…], "restricted", "speaks"}`: lo que esa persona, o quien tenga ese rol, puede tocar ahora con todo contado (el rol, las reglas, lo bloqueado y la exposición a Assist), no solo por las reglas. `can`, si alguna de sus acciones no es `deny` (también si pide confirmar). `restricted`, tiene alguna prohibición; `speaks`, sus reglas la dejan escribir en las conversaciones del hogar. Pide además ver la casa (`house.view`), y quien no ve lo no expuesto tampoco lo ve aquí. `503 ha_unavailable` sin copia; `404` si no existe.
- 403: `own_role` (las propias), `owner_only` (las de un administrador), `beyond_you`, `permissions_not_yours` (levantar una prohibición sin poder con la casa).

**`GET /home/ha/actions?before=&limit=`** (`home:admin`): el registro de órdenes, lo más reciente primero.

```json
{"actions": [{"id": 812, "at": "2026-12-01T20:14:03.120000+00:00", "entity_id": "lock.entrada", "action": "unlock",
              "outcome": "denied", "reason": "delicate_requires_admin", "actor": "device",
              "device": {"id": "…", "name": "Tele del salón"}, "user": null}]}
```

- `limit`: por defecto 50; se recorta a 1–200 (no entero → `422 invalid_params`). `before`: el `id` de la última fila recibida, para la página siguiente (solo las de `id` menor; no es un entero positivo → `422 invalid_params`).
- `outcome`: `ok`, `denied` (con su `reason`), `confirmation_required`, `ha_timeout`, `ha_unavailable`, `audit_unavailable` (el acto delicado no se mandó: no se pudo auditar) o `ha_action_failed` (`reason` = el `ha_code`, si lo hubo). `actor` dice quién dio la orden: `"machine"` (la máquina, `X-Admin-Token`) o `"device"` (un aparato). `device` y `user` son `{id, name}` o `null`: los dos son `null` para la máquina, `user` es `null` en un aparato del hogar, y los dos pasan a `null` cuando se borra a la persona (que se lleva sus aparatos personales). Por eso «fue la máquina» se lee solo de `actor`: una fila con `actor: "device"` y `device: null` es de un aparato que ya no existe.
- **Solo se apunta lo que llega a la política** (entidad y acción válidas): un 401, un 403 por permiso, un 404 o un 422 no dejan fila, y tampoco un `503 ha_unavailable` anterior a la política (la copia dejó de estar lista justo antes de decidir y mandar); el `503` de una orden ya enviada sí se apunta (`ha_unavailable`). **Sin parámetros**, nunca.
- Se guarda 90 días o 10 000 filas, lo que llegue antes (se poda al arrancar y una vez al día).

**Privacidad.** El `entity_id` es contenido de Home Assistant: los logs del gateway a INFO llevan solo `client_id`, dominio, acción, resultado y duración, y el log de acceso HTTP enmascara lo que sigue a `/home/ha/entities/` y `/home/ha/policies/` (y quita la query). Los contadores de `gateway_stats` (`home_assistant.actions` por resultado, `policy_errors`) tampoco llevan entidades. El `entity_id` solo se guarda donde hace falta: en los ajustes y en el registro.

**Corte desde Home Assistant.** Si la integración manda `ha_ws_closed` con `reason: "disabled"` (su interruptor), la copia se borra y queda `disabled`: las lecturas y las órdenes responden `503 ha_unavailable` con `status: "disabled"`, el panel dice «Cortado desde Home Assistant» y `fogar-gw status`, `cortado desde HA`. Vuelve con el siguiente `ha_ws_opened`; el gateway nunca reabre un túnel por su cuenta.

### Cierres

| Código | Cuándo |
|---|---|
| 4000, 4001, 4002, 4003 | Handshake mal formado, binario, demasiado grande o con otro `protocol` (como `/ws/stream`) |
| 4010 | Credencial inválida o aparato inactivo |
| 4011 | El aparato no tiene `homeassistant:bridge`, en el handshake o al revalidar |
| 4200 | Credencial revocada con la conexión abierta |
| 4201 | Sustituida por una conexión más nueva del mismo aparato, o rechazada porque hay un puente vivo de otro aparato; sin reconexión automática |
| 4900 | No llega el handshake a tiempo; reconecta con espera |
| 1011 | Error interno del gateway (al montar el puente o después) |
| 1012 | El gateway se reinicia o se para |

El significado y el comportamiento de cada uno está en §13. En `/system/state` el puente aparece como `home_assistant` (`connected`, `device`, `since`, `ha_version`, `integration_version`), en el panel y en `fogar-gw status`.

---

## 18. Aparatos: quién está conectado y hablar por ellos (#471, #473)

Lo que necesita la integración de Home Assistant para enseñar cada aparato de Fogar con un sensor de conexión de verdad y para su acción `notify` («di esto por el altavoz de la cocina»). Vale para cualquier cliente con los permisos de cada parte.

### Quién está conectado (`/home/devices`)

`GET /home/devices` y `GET /home/devices/{id}` (`home:read`; los aparatos personales solo los ve un admin/owner con `home:admin`, ver §0 «Quién ve qué») traen dos campos más:

| Campo | Qué es |
|---|---|
| `connected` | `true` si el aparato tiene **ahora** alguna conexión viva con el gateway |
| `connected_since` | Desde cuándo (ISO 8601, UTC), o `null` si no está conectado |

Cuenta como conexión viva:

- una sesión de `/ws/stream` (desde el handshake hasta que se cierra);
- el puente `/ws/ha` (desde su `ready`);
- un stream de `/events` abierto. Como cada stream dura unos 25 s y el cliente reconecta solo, al cerrarse el último el gateway espera **10 s** antes de darlo por desconectado: una reconexión dentro de ese margen no corta la racha ni cambia `connected_since`.

No cuentan un dictado (`/speech/dictation`) ni las peticiones HTTP sueltas (`/v1`, `POST …/messages`). Es un dato de la memoria del gateway, no de la BD: tras un reinicio todos empiezan desconectados hasta que vuelven a conectar. `last_seen_at` (de la BD) se actualiza al abrir `/ws/stream`, `/ws/ha` o un `/events` nuevo (no en cada reconexión de 25 s) y al iniciar sesión.

### Eventos de aparatos (`/events`)

Por el `/events` de cada aparato (§16) llegan, **solo si ese aparato tiene `home:read`** (quien puede leer `/home/devices`; `home:admin` lo incluye), estos eventos. Los de un **aparato personal** solo los recibe quien puede leer los aparatos personales (admin/owner con `home:admin`); un aparato del hogar recibe los de los aparatos del hogar. No llevan `conversation`. Van con `id` y en el búfer como el resto: al reanudar con `Last-Event-ID` se reenvían; tras un `resync`, vuelve a pedir `GET /home/devices`.

| Evento | Cuándo | Campos |
|---|---|---|
| `device_added` | Se da de alta un aparato: desde el panel o la CLI, al emparejarse con un código o al iniciar sesión una persona (también el que vuelve tras retirarse o cerrar sesión, con su mismo `device_id`) | `device_id`, `device` |
| `device_updated` | Un administrador lo cambia (`PATCH /home/devices/{id}`: nombre, tipo, activo, permisos…), o su persona vuelve a iniciar sesión en él sin haberla cerrado, o se empareja otra vez sin haberse retirado (`installation_id`) | `device_id`, `device` |
| `device_removed` | Se retira (panel o CLI, la persona lo retira o cierra sesión) o se borra con su persona | `device_id` |
| `device_connected` | Pasa a tener alguna conexión viva | `device_id`, `connected_since` |
| `device_disconnected` | Ya no le queda ninguna (con el margen de 10 s de `/events`) | `device_id` |

```json
{"type": "device_connected", "device_id": "c3f1…", "connected_since": "2026-12-03T09:15:02.481Z"}
{"type": "device_disconnected", "device_id": "c3f1…"}
{"type": "device_added", "device_id": "9a0b…", "device": {"id": "9a0b…", "name": "Altavoz cocina", "connected": false, "...": "..."}}
```

- `device` es el aparato tal cual lo da `GET /home/devices/{id}` (nunca su clave: la huella `key_fp`).
- **`scopes` y `effective_scopes`:** `scopes` son los permisos guardados y los que cambia `PATCH` (la lista entera); `effective_scopes`, los que valen hoy, porque el rol de su persona puede dejar menos. Enseña los segundos y edita los primeros: si devuelves en el `PATCH` los efectivos, se pierden los demás. Solo lectura; no miran si el aparato o su persona están desactivados. Cambian sin evento cuando cambia el rol de su persona o lo que ese rol permite: para verlo, vuelve a pedir `GET /home/devices`.
- Un `device_updated` no llega por un cambio de clave de un administrador (`rotate-key`) ni por cambios de su persona.
- El propio `/events` del aparato cuenta como conexión: al abrirlo puede llegarle su propio `device_connected`.
- Los permisos que se miran son los del aparato al abrir su stream (cada ~25 s); un cambio del aparato en `/home/devices` le corta el stream al momento.
- Como el resto de `/events`, un cliente ignora los tipos de evento que no conoce.

### Hablar por un aparato: `POST /home/devices/{device_id}/say`

Dice un texto por un aparato del hogar **sin pasar por el agente**: no abre un turno en OpenClaw ni queda en ninguna conversación. Es solo voz.

**Permiso: `home:announce`.** Ninguno lo incluye (tampoco `home:admin`) y nadie lo gana solo. Lo pueden tener dos:

- **El aparato de una persona**, si lo pide al iniciar sesión (`scopes`) y su rol tiene «Hablar por los altavoces» (`house.announce`): el dueño y el administrador de serie lo tienen, el miembro de serie no, y un rol propio o ajustado, si se le marca. Míralo en `permissions` de `/auth/me`. Un aparato que ya había entrado sin pedirlo tiene que volver a iniciar sesión. Con `house.announce` se ven también los aparatos del hogar en `GET /home/devices` (pide `home:read`), para elegir dónde suena.
- **Un aparato del hogar de tipo `ha`** (otro tipo, no): se concede al abrir el código, que aprueba un administrador (`fogar-gw pair --type ha` y la casilla «Puente de Home Assistant» del panel lo proponen), o editando el aparato. A un aparato `ha` que ya existía: `fogar-gw clients edit <ref> --set 'scopes:=["conversations:write","home:read","homeassistant:bridge","home:announce"]'`. Si cambia de tipo, pierde también este permiso.

La máquina (`X-Admin-Token`) puede siempre.

```json
POST /home/devices/c3f1…/say
{"text": "La lavadora ha terminado"}
```

`text` es obligatorio: una cadena con algo más que espacios, de hasta **1000** caracteres; cualquier otra clave se rechaza.

**Destino.** Un aparato del hogar (nunca el aparato personal de una persona) con los avisos encendidos (`push_enabled`) y que pueda sonar ahora. Suena por **uno** de estos dos caminos, en este orden: su `/events?audio=1`, si lo tiene abierto (o se está reabriendo), aunque también tenga una sesión de voz; si no, su sesión de `/ws/stream` más reciente cuyo `output_mode` lleve `audio`. Un aparato por llamada: para varios, una llamada por aparato.

**Cómo le llega al aparato.** Como un aviso (§10) que no es de ninguna conversación, con su propio par. Por `/events?audio=1`, con los eventos de siempre (§16) y `conversation: null` en todos: `turn_start`, un `token` con el texto, sus `audio` y `turn_end` `done`. Los de `/say` van de uno en uno, pero pueden mezclarse con un turno de una conversación: sepáralos por `turn_id`. No hay `cancel` para ellos: el aparato deja de reproducirlo. Por `/ws/stream`:

```json
{ "type": "turn_start", "turn_id": "t-7", "turn_seq": 7, "conversation": null, "origin": "push", "by": null }
{ "type": "token", "turn_id": "t-7", "text": "La lavadora ha terminado" }
// el audio: [0xA1][turn_seq u16][PCM16…], con la voz y la velocidad del aparato
{ "type": "turn_end", "turn_id": "t-7", "reason": "done" }
```

- El `token` llega solo si la sesión pide `text`; el audio, con el TTS del gateway (§6).
- **Nunca encima de otro turno:** si la sesión tiene un turno abierto, el aviso espera detrás de su `turn_end`; un turno que empiece mientras suena espera al suyo (#202).
- Un `cancel` (o un `send` con `interrupt`) de la sesión mientras suena lo corta solo ahí (`turn_end` `cancelled`); no hay nada que parar en OpenClaw.
- Si la sesión se cierra a medias, recibe su `turn_end` `closed`. Si el TTS se cae a mitad, el aviso queda solo en texto.
- Un cliente que ya pinta los avisos no necesita nada nuevo: `conversation: null` es la forma de un aviso que no es de ninguna conversación de Fogar.

**Respuestas.** Se comprueban en este orden y gana la primera que falla. Los errores son `{"detail": {"code": …}}`, salvo `missing_scope`, que conserva su forma (§0):

| Caso | Respuesta |
|---|---|
| Sin credencial válida | 401 |
| Sin `home:announce` | 403 `{"detail": "missing_scope"}` (`WWW-Authenticate` con `scope="home:announce"`) |
| El cuerpo no es un objeto JSON, trae otra clave, falta `text`, no es una cadena, está vacío (o solo espacios) o pasa de 1000 caracteres | 422 `invalid_params` + `field` (`body` o `text`) y `error` (`type`, `unknown`, `missing`, `empty` o `range`); nunca el valor |
| El aparato no existe, está retirado o es de otro hogar | 404 `device_not_found` |
| Es el aparato personal de una persona | 403 `device_not_allowed` |
| Tiene los avisos apagados (`push_enabled: false`) | 409 `push_disabled` |
| El TTS del gateway está apagado (`TTS_PROVIDER=off`) o caído (si no está conectado, el gateway lo sondea antes, hasta 5 s, y solo responde esto si la sonda falla) | 503 `tts_unavailable` |
| No tiene ninguna conexión viva (`connected: false`) | 409 `device_offline` |
| Está conectado, pero no puede sonar (su `/events` no lleva `audio=1` y ninguna sesión suya de `/ws/stream` pide `audio`) | 409 `device_no_audio` |
| Ya tiene ahí 3 avisos sin acabar de sonar | 429 `busy` |
| Aceptado | 202 `{"ok": true}` |

- **Tope de la cola:** cada sesión (o `/events`) admite como mucho 3 avisos `say` pendientes (esperando turno o sonando). El cuarto recibe `429 {"detail": {"code": "busy"}}` y no se encola; cuando alguno acaba de sonar, vuelve a caber. Reintenta después de unos segundos (sin `Retry-After`) o no reintentes: un aviso viejo ya no suele valer.
- El 202 dice que el aviso quedó en su cola, no que ya sonó: puede esperar detrás de otro, y el aparato decide qué hace con él (Fogar TV, apagada, lo guarda en «sin ver»; de noche o con un vídeo, lo enseña sin voz).
- `device_offline` y `device_no_audio` no se reintentan solos: el aparato tiene que conectarse (los eventos `device_connected` lo avisan).
- El texto nunca va a los logs del gateway (solo su longitud); `gateway_stats.announcements` cuenta los resultados por código.

**Los avisos guardados (§21)** llegan igual a la sesión del aparato donde deben sonar: un turno `origin: "push"` con `conversation: null`, uno detrás de otro, al tocar y al volver a conectar. Un temporizador pedido en ese aparato suena aunque tenga los avisos apagados. Cuentan como vistos cuando su audio termina, o si el cliente los para con `cancel`; si no llegaron a sonar enteros, el gateway los repite. El cliente no tiene que marcar nada. Salvo en una conexión que declaró `notices`: por ella no se dicen ni se marcan, lo hace el aparato (§21).

---

## 19. Herramientas para el agente (#480)

Un aparato puede ofrecer herramientas al agente de OpenClaw (la tele, las `tv_*`). El aparato las declara al gateway; el plugin «Fogar» de OpenClaw (su lado, en [`openclaw-protocol.md`](openclaw-protocol.md)) se las enseña al agente; cada llamada vuelve por el gateway, que comprueba los permisos y la registra, y llega al aparato por su `/events`:

```text
agente → plugin Fogar → gateway ── /events: tool_call ──▶ aparato
                        ◀── POST /tools/calls/{call_id} ──
```

Solo se ofrecen en conversaciones de Fogar (las que el gateway tiene indexadas): un `sessionKey` de otro canal (cron, WhatsApp…) no recibe herramientas Fogar. Y solo en las que tuvieron actividad en los últimos 7 días (como mucho 200; ver [`openclaw-protocol.md`](openclaw-protocol.md)).

### Permiso: `tools:provide`

`PUT /tools/catalog` y `POST /tools/calls/{call_id}` lo piden, y **solo los puede llamar un aparato** (la máquina, `X-Admin-Token`, recibe `403 {"detail": {"code": "device_required"}}`). No incluye ni lo incluye ningún otro; entra en el tope de los aparatos del hogar y en el de todos los roles (§0, «Permisos»).

- **Al emparejar:** el aparato lo pide en `scopes` de `POST /pair` y se le concede si el administrador lo aprobó al abrir el código. En el panel, la casilla «Ofrece herramientas al agente» de ese código viene **desmarcada**; con `fogar-gw pair`, `--scope tools:provide`. Si el código no lleva `scopes` y es de tipo `screen`, **propone** `conversations:read`, `conversations:write` y `tools:provide`; cualquier otro tipo, solo `conversations:*`. Un aparato dado de alta a mano no lo trae.
- **A un aparato que ya existe:** un administrador lo añade editando el aparato (en el panel, elegir el tipo «Pantalla» marca la casilla) o con `fogar-gw clients edit <ref> --set 'scopes:=["conversations:write","tools:provide"]'` (la lista **reemplaza** la guardada: incluye también los scopes que ya tenía).
- Sin él: `403 {"detail": "missing_scope"}` con su `WWW-Authenticate` (§0).

### Declarar el catálogo: `PUT /tools/catalog`

El aparato lo manda **al abrir su `/events` y cada vez que cambie**; cada `PUT` reemplaza el catálogo entero del aparato.

```json
PUT /tools/catalog
{
  "family": "tv",
  "tools": [
    {"name": "tv_netflix", "description": "…", "input_schema": {"type": "object", "properties": {}}, "confirm": false, "timeout_s": 20, "level": "operate"}
  ],
  "profiles": [{"id": "netflix:carmen", "label": "Netflix · Carmen"}]
}
```

| Campo | Requerido | Regla |
|---|---|---|
| `family` | ✓ | Una familia que el plugin instalado conoce (hoy `tv`). Los nombres de cada familia van con el plugin: el gateway solo acepta de un aparato nombres de la lista de su familia |
| `tools[].name` | ✓ | Uno de los de la familia; sin repetidos |
| `tools[].description` | ✓ | Texto de hasta 2 KiB (UTF-8) |
| `tools[].input_schema` | ✓ | JSON Schema (2020-12) de tipo `object`, de hasta 16 KiB, solo con palabras clave de coste pequeño (el gateway valida cada llamada): `type`, `properties`, `required`, `additionalProperties`, `items`, `prefixItems`, `enum`, `const`, `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum`, `minLength`, `maxLength`, `minItems`, `maxItems`, `minProperties`, `maxProperties`, `propertyNames` y `anyOf`, más las anotaciones `description`, `title`, `default`, `examples`, `format`, `$comment`, `deprecated`, `readOnly`, `writeOnly` y `$schema`. Topes: 6 niveles; 32 propiedades, `required` o valores de `enum` por nodo; `enum` y `const` solo con valores simples (texto, número, booleano o `null`); `anyOf` de 1 a 4 ramas sencillas (solo las palabras clave de un valor: `type`, `enum`, límites…), en un nodo sin `properties`, `items` ni `additionalProperties` y nunca dentro de `items` o `additionalProperties`; `propertyNames` también sencillo. Sin `$ref`, `pattern`, `uniqueItems`, `allOf`, `oneOf`, `not`, `if`, `contains`, `multipleOf`… Lo que genera `zod` (`z.toJSONSchema`) para objetos, textos, números, enumerados, `record` y un valor sencillo `nullable` cabe; un `nullable` dentro de un `record` o de una lista, un objeto `nullable` y `z.string().regex()`/`.email()` no |
| `tools[].confirm` | — | `false` por defecto. Una herramienta `confirm: true` queda en el catálogo pero **nunca se ofrece al agente**; si una llamada llegase, el gateway responde `not_allowed` |
| `tools[].timeout_s` | — | Entero de 1 a 60; 20 por defecto. Es lo que espera el gateway al aparato |
| `tools[].level` | — | `read`, `operate`, `sensitive` o `manage` (ver «Niveles»). Opcional: un aparato 5.3 que no lo manda sigue funcionando (sus herramientas conocidas valen su mínimo). El aparato **no decide su nivel**: el efectivo es el más alto entre el declarado y el mínimo que el gateway tiene para esa herramienta. Un valor que no es uno de los cuatro (también un tipo que no es texto) la deja en `sensitive`; `null` cuenta como no declarado |
| `profiles` | — | Hasta 32 perfiles personales del aparato (Netflix…), `id` con la forma `[a-z0-9:_-]{1,64}` y `label` de 1 a 64 caracteres; sin `id` repetidos. Ver «Visibilidad y perfiles» |

Hasta 64 herramientas por catálogo (`MAX_TOOLS`). Un campo que no se conoce se ignora.

| Respuesta | Qué significa |
|---|---|
| `200 {"warnings": []}` | Aceptado. `warnings` lleva `"family_in_use"` o `"family_not_allowed"` si la familia no se registró (ver «Una familia por aparato»): el 200 es del `PUT`, no de que el catálogo valga. Con `family_in_use` no hace falta reintentar en bucle: reinténtalo en tu próxima reconexión (un admin puede darte la familia; entonces el gateway te corta el `/events` para que vuelvas a declarar) |
| `401 {"detail": "not_authenticated"}` | Retirado o desactivado entre la autenticación y la petición; la clave ya no vale (§0, «Cuando la clave deja de valer») |
| `403` `missing_scope` / `device_required` | Sin `tools:provide` / no es un aparato |
| `422 {"detail": {"code": "invalid_body"}}` | El cuerpo no es un objeto JSON |
| `422 {"detail": {"code": "invalid_catalog", "field", "error"}}` | `field` es la ruta (`family`, `tools[2].input_schema`, `profiles[0].id`…) y `error`, uno de `unknown_tool` (nombre o familia que el plugin no conoce, **también con el plugin sin instalar**: entonces toda familia lo es), `invalid`, `out_of_range`, `too_large`, `too_many`, `not_object`, `invalid_schema`, `unsupported_keyword` (una palabra clave o un tope fuera de lo admitido en `input_schema`; también un `$ref`, que antes era `remote_ref`) o `duplicate`. Nunca el valor |
| `409 {"detail": {"code": "events_not_open"}}` | El aparato no tiene un `/events` abierto: nadie recibiría las llamadas. Ábrelo (espera su `ready`, §16) y vuelve a declarar |
| `503 {"detail": {"code": "tools_unavailable"}}` | El gateway arrancó sin el registro de herramientas |

**Carrera conocida en el `PUT`.** El gateway comprueba la familia antes de sincronizar los perfiles y la vuelve a decidir al registrar: si otro aparato la toma entre medias, el `PUT` devuelve `family_in_use` pero los perfiles del rechazado ya se han añadido (sin enlazar, nunca se borran) y se limpian cuando el aparato se retira. No cambia lo que se sirve.

**Disponibilidad.** Las herramientas de un aparato valen **mientras su `/events` está abierto**. Al cerrarse el último stream siguen en el catálogo, marcadas como desconectadas, **5 s** (el hueco de la reconexión de cada ~25 s): una llamada en ese hueco espera hasta 3 s a que el aparato vuelva; pasados los 5 s se pierde el catálogo y hay que volver a hacer el `PUT`. Un aparato retirado, desactivado o con la clave rotada lo pierde al momento, sin gracia; otro cambio de su configuración le corta el `/events` (§16) y cuenta como una desconexión normal.

**Una familia por aparato, y nadie se la quita a otro.** Cada familia la tiene **un solo aparato**. Cambia respecto a 5.3, donde el último en declararla desplazaba al anterior:

- Si otro aparato ya la tiene, el `PUT` no registra nada: `200` con `warnings: ["family_in_use"]`. La conserva el que la tenía, que no se entera. No se sincronizan los perfiles del rechazado. El gateway lo apunta como aviso (solo la familia y el id del aparato).
- Una familia **del hogar** (hoy `tv`) no la ofrece un aparato **personal**: `200` con `warnings: ["family_not_allowed"]`, sin registrar. Un aparato personal sigue pudiendo ofrecer otras familias en el privado de su dueño.
- **Una familia del hogar la asigna un admin** (abajo, «Familias del hogar») o, si **nunca ha tenido dueño** en ese hogar, es del **primer aparato del hogar que la declara**. Las dos cosas quedan **guardadas**: sobreviven a la gracia, a que la tele esté apagada una noche y a un reinicio del gateway (otra pantalla del hogar recibe `family_in_use`; las herramientas de la dueña caída no se sirven: `device_offline`). Una tele que se reinicia o reconecta (mismo aparato) la mantiene; desactivarla o rotar su clave, también. La pierde si un admin la da a otro; **retirar el aparato** o que un admin la deje libre la dejan **vacante**: ningún aparato la toma por declararla (`family_in_use`: ni registra ni recibe llamadas), tampoco tras un reinicio, hasta que un admin la asigne.
- **Cambiar de tele:** un admin le da la familia a la nueva desde el panel (ficha del aparato, «Familias del hogar») (retirar la anterior no basta: la deja vacante); la nueva la recibe al volver a declarar su catálogo.
- Una familia que no es del hogar la tiene el aparato que la declaró mientras sigue vivo (conectado o en la gracia de 5 s); pasada la gracia ya no bloquea, y no se guarda.

### Niveles y el techo del agente

Cada herramienta tiene un **nivel** (`read` < `operate` < `sensitive` < `manage`), el mismo vocabulario que el resto del gateway (§0, «Quién ve qué»). El efectivo es `max(declarado, mínimo del gateway)`; sin `level` vale el mínimo y, sin mínimo (una herramienta nueva que el gateway aún no conoce), `sensitive`: hasta que se le dé un mínimo, el agente no la usa. Un `confirm: true` la deja desactivada siempre, con o sin `level`.

| Mínimo del gateway (familia `tv`) | Herramientas | Por qué |
|---|---|---|
| `read` | `tv_state`, `tv_events`, `tv_activity`, `tv_links` | solo cuentan el estado de la tele |
| `sensitive` | `tv_screenshot`, `tv_show_html`, `tv_click_at`, `tv_click_text` | ven o actúan sobre la pantalla, también en sesiones de cuentas ya abiertas (capturas, pulsar, pintar HTML propio) |
| `manage` | `tv_admin_link` | da acceso de administración a la tele |
| `operate` | `tv_type`, `tv_open` | teclear y abrir una URL, para que el agente pueda buscar y abrir páginas. Riesgo aceptado: una inyección de prompt podría escribir en una cuenta con la sesión abierta en la tele |
| `operate` | las demás (`tv_channel`, `tv_close`, `tv_idle`, `tv_key`, `tv_media`, `tv_nav`, `tv_netflix`, `tv_open_app`, `tv_power`, `tv_present`, `tv_source`, `tv_spotify`, `tv_toast`, `tv_update`, `tv_volume`, `tv_youtube`) | mando cotidiano y reversible; los datos personales de Netflix los protege el `audience`/`profile` |

La tabla es una constante del gateway (`TOOL_FLOORS`). Una herramienta nueva se añade a ella con su nivel. Lo que sí decide un admin es **desactivar** una herramienta de un aparato (abajo, «Lo que decide un admin»).

**El agente tiene un techo: `operate`.** El gateway decide cada llamada con `authorize` y un actor del canal `agent`: `read` y `operate` se sirven; `manage` **nunca** (`not_allowed`, y la fila de auditoría con `agent_ceiling`), tampoco a un owner en su conversación privada.

**`sensitive`, solo con aprobación humana (plugin Fogar ≥ 0.5.0).** The gateway sends `sensitive` tools to the plugin only if its `fogar.hello` lists `capabilities: ["sensitive_approval"]`. Before one runs, the plugin asks OpenClaw for a native approval (`severity: critical`, the tool's name and description, never its arguments), which reaches the chat as a high-risk approval (§20): an admin or owner with `home:admin` answers. Approving it grants **that one call** (its `toolCallId`, within 30 s, once): the gateway runs it **as whoever approved it**, with the role and scopes they have when it runs (audited with their name and `tools.call.sensitive`), with the conversation's audience. Approved in OpenClaw's Control UI instead, it runs as the machine (`system`, trace `openclaw-approval`): an OpenClaw operator is root for Fogar. A `sensitive` call with no approval behind it (an older plugin, a skipped hook) is refused with `not_approved`.

The actor is **who is speaking**, not the device that provides the tool: in a household conversation, a call with no open turn (a scheduled task) or from a run other than the open turn's is `unknown` (member); in a private one with a turn, its owner with the role **they have right now**, and at most what the scopes of the device that started the turn allow. The visibility rules below still apply.

**Se revalida en la llamada** que el aparato siga activo, no retirado y con `tools:provide` (no basta con que lo tuviera al declarar): si no, `not_allowed`.

### Una llamada: `tool_call` y `POST /tools/calls/{call_id}`

Cuando el agente usa una herramienta del aparato, le llega por su `/events` (§16) un evento **en vivo, sin `id` y sin búfer**: como el audio, nunca se repite al reconectar. Si el aparato no estaba conectado, esa llamada ya falló.

```json
{"type": "tool_call", "call_id": "9f3c…", "tool": "tv_netflix", "args": {"action": "watching"}, "audience": {"kind": "person", "user_id": "u1", "profile": "netflix:carmen", "role": "member"}, "conversation": "c1", "deadline_ms": 1796312345678}
```

| Campo | Qué es |
|---|---|
| `call_id` | Id de esta llamada (el del gateway); con él se contesta |
| `tool`, `args` | La herramienta y sus argumentos: un objeto que ya cumple su `input_schema` (el gateway lo valida antes de mandarlo, hasta 64 KiB) |
| `audience` | Para quién es: `{"kind": "household", "role"}` en una conversación del hogar, o `{"kind": "person", "user_id", "profile", "role"}` en una privada, con el `id` del perfil del aparato enlazado a esa persona o `null` (también `null` si habla un invitado). `role` (`owner`, `admin` o `member`; **nuevo, opcional: un aparato 5.3 lo ignora**) es el rol efectivo de quien habla: `member` en el hogar o sin turno abierto, y en una privada el de su dueño en ese momento, acotado: `admin`/`owner` solo si el aparato que originó el turno tiene `home:admin`, si no `member` (y `member` si habla un invitado). Es una segunda barrera para la tele; el gateway ya ha decidido la llamada |
| `conversation` | La conversación de Fogar |
| `deadline_ms` | Hora límite (epoch en milisegundos): `timeout_s` de la herramienta desde que salió |

> **No es el `tool_call` de §5.** Aquel (opt-in, `tool_calls_enabled`) cuenta lo que hace el agente en un turno y lleva `turn_id` y `phase`; este lleva `call_id` y no lleva `phase`. Un cliente que solo pinta turnos puede ignorarlo; uno que ofrece herramientas distingue por `call_id`.

El aparato contesta con `POST /tools/calls/{call_id}` (`tools:provide`, y solo el aparato al que se mandó):

```json
{"ok": true, "result": {"…": "cualquier JSON"}}
{"ok": false, "error": "personal_data"}
```

| Respuesta | Qué significa |
|---|---|
| `204` | Recogida |
| `404 {"detail": {"code": "call_not_found"}}` | La llamada no existe, ya está cerrada (pasó `deadline_ms`, o se cayó OpenClaw), ya se contestó o es de otro aparato. Nunca se resuelve dos veces |
| `422 invalid_body`, `403 missing_scope`/`device_required` | Como arriba |

Un resultado de más de **64 KiB** se rechaza: el agente recibe `device_error` con `code: "result_too_large"` y el POST sigue siendo `204`. En `error`, solo cuenta un código con la forma `[a-z_]{1,64}`; con otra forma, el agente recibe `device_error` sin `code`.

### Visibilidad y perfiles

Una herramienta hereda la visibilidad del aparato que la publica, y el gateway lo comprueba en **cada llamada** (el plugin solo filtra por comodidad):

- Las de un **aparato del hogar** (la tele) valen en cualquier conversación de ese hogar, la del hogar o la privada de una persona.
- Las de un **aparato personal**, solo en las conversaciones privadas de su dueño; nunca en las del hogar.

Para los datos personales dentro de una herramienta del hogar (`watching`, `history`… de Netflix), el `audience` de `tool_call` dice de quién se piden. El aparato debe **rechazarlos con un error (`personal_data`) si `profile` es `null`**, y usar **ese** perfil, no el de por defecto, cuando viene.

Los **perfiles** son del aparato (`profiles` del catálogo); el gateway añade los nuevos **sin enlazar**, actualiza `label` y `seen_at` de los que siguen y no borra los que faltan (pueden volver). Un administrador los enlaza con personas; una persona tiene como mucho un perfil por aparato y familia de perfil (el prefijo de `id` antes de `:`). Rutas **solo de administrador** (`home:admin`; el aparato personal de un dueño, solo un dueño o la máquina, `403 owner_only`), con errores de perfil (`profile_not_found`, `profile_conflict`, `invalid_user`) como `{"detail": {"code"}}`, mientras que `403 owner_only`, `403 beyond_you` (el aparato, la persona que recibe el perfil o la que lo tenía pueden más que quien lo pide), `409 user_changed` y el `404` de un aparato inexistente o retirado (`detail` `"Client not found"`) llevan un string:

| Petición | Respuesta |
|---|---|
| `GET /home/devices/{id}/profiles` | `[{"id", "label", "seen_at", "present", "user": {"id", "name"} \| null}]`; `present` = el último catálogo del aparato lo incluía |
| `PUT /home/devices/{id}/profiles/{profile_id}` `{"user_id": "…" \| null}` | `204` (`null` lo deja sin enlazar); `404 profile_not_found`, `422 invalid_user` (la persona no existe, está de baja o no es del hogar), `409 profile_conflict` (ya tiene otro perfil de esa familia en el aparato); `403 beyond_you`, `403 owner_only` (el perfil ya está enlazado a otra persona: cambiarlo es solo de un dueño o la máquina; uno libre, o el tuyo, lo enlaza un admin), `409 user_changed` |
| `DELETE /home/devices/{id}/profiles/{profile_id}` | `204`; `404 profile_not_found`; `403 beyond_you`, `403 owner_only` (enlazado a otra persona; retirar el aparato con perfiles de otra persona, `DELETE /home/devices/{id}`, también), `409 user_changed` |

Si la persona se borra, su perfil queda sin enlazar; si el aparato se retira, se borran sus perfiles. En ambos casos el `audience` pasa a `profile: null`. `GET /home/devices/{id}` (`home:read`) trae además `tools`: `{"family", "tools": [{"name", "confirm", "level", "enabled"}], "online"}` (`level` es el efectivo; `enabled: false` = un admin la desactivó), o `null` si el aparato no declaró nada o caducó; `online` es si tiene un `/events` abierto.

### Lo que decide un admin: herramientas y familias del hogar

Rutas **solo de administrador** (`home:admin` y rol admin/owner, o la máquina; cada cambio deja su fila en la auditoría en la misma transacción). El panel las enseña en la ficha del aparato a quien tiene `manage` en los `levels` de `/auth/me`; quien decide es el gateway.

| Petición | Respuesta |
|---|---|
| `PUT /home/devices/{id}/tools/{tool}` `{"enabled": bool}` | `204`. Desactivada, la herramienta **no se ofrece al agente** (`fogar.catalog` no la lleva) y una llamada que llegase es `not_allowed`; se guarda aunque el aparato aún no la declare y no la reactiva volver a declararla. `422 {"detail": {"code": "invalid_tool"}}` si el nombre no tiene la forma `[A-Za-z0-9_.-]{1,64}`; `404`/`403 owner_only` como los perfiles. Se reenvía el catálogo al plugin al momento |
| `GET /home/tools/families` | `[{"family": "tv", "device_id": "…" \| null, "assigned": bool}]`: cada familia del hogar, el aparato que la tiene (`null` = sin dueño: nunca lo tuvo, o vacante) y si la eligió un admin (`false` = la tomó el primero que la declaró) |
| `PUT /home/tools/families/{family}` `{"device_id": "…" \| null}` | `200` con la fila nueva. El anterior deja de servirla al momento; a los dos se les corta el `/events` (§16) para que vuelvan a declarar su catálogo: el nuevo la registra y el anterior recibe `family_in_use`. **`null` la deja libre, es decir, vacante:** el aparato que la tenía deja de recibir esas herramientas (y el agente de poder usarlas) y ningún aparato la toma por declararla hasta que un admin la asigne. `404 {"detail": {"code": "family_not_found"}}` (no es una familia del hogar), `404` (aparato inexistente, retirado o de otro hogar), `422 {"detail": {"code": "family_not_allowed"}}` (un aparato personal), `422 {"detail": {"code": "device_cannot_provide"}}` (desactivado o sin `tools:provide`: no podría servirla). Como string: `403 beyond_you` (el que la recibe o el que la tenía puede más que quien lo pide) y `409 device_changed` (uno de los dos, o quién la tiene, acaba de cambiar) |

Retirar un aparato deja vacantes sus familias y borra sus herramientas desactivadas.

### Qué recibe el agente

El plugin devuelve al agente, como texto JSON, `{"ok": true, "result": …}` o `{"ok": false, "error": "<código>", "code"?: "…"}`. Los códigos son estables (nunca texto de una excepción):

| `error` | Cuándo |
|---|---|
| `not_allowed` | Los permisos no lo dejan: conversación desconocida, herramienta `confirm` o desactivada por un admin, otro hogar, aparato personal de otra persona, herramienta `manage` (techo del agente), quien aprobó una `sensitive` sin el nivel para ello, o un aparato que ya no está activo o no tiene `tools:provide` |
| `not_approved` | A `sensitive` tool with no approval in Fogar behind that very call, or approved by someone who can no longer enter (whoever approved is read again when it runs; with a lower role, `not_allowed`) |
| `device_offline` | Ningún aparato conectado la ofrece (o no volvió en los 3 s de la gracia) |
| `invalid_args` | Los argumentos no cumplen el `input_schema` (o no son un objeto, o pasan de 64 KiB) |
| `device_busy` | El aparato ya tiene 8 llamadas en vuelo |
| `timeout` | El aparato no contestó en `timeout_s` |
| `device_error` | El aparato contestó `ok: false`, con su `code` si cumple `[a-z_]{1,64}` (o `result_too_large`) |
| `fogar_unavailable` | Lo genera el plugin: no tiene al gateway |

En el registro (abajo) cada llamada acaba con `ok` o uno de estos códigos; solo ahí aparece además `orchestrator_disconnected`: se cayó la conexión del gateway con OpenClaw con la llamada en vuelo (no se reintenta ni se le contesta al plugin, que la da por vencida a `timeout_s` + 5 s).

### Límites

| Límite | Valor |
|---|---|
| Herramientas por catálogo (`MAX_TOOLS`) | 64 |
| `description` / `input_schema` | 2 KiB / 16 KiB |
| Perfiles; su `label` | 32; 64 caracteres |
| `timeout_s` | 1–60 s (20) |
| `args` de una llamada; resultado | 64 KiB cada uno |
| Llamadas en vuelo por aparato | 8 |
| Gracia de reconexión; espera de una llamada en ella | 5 s; 3 s |
| Cuerpo de cualquier petición HTTP | 1 MiB (`413`); un mensaje con archivos, 9 MiB (§16) |

### Registro y estado

- `GET /home/tools/calls?before=&limit=` (`home:admin`): el registro, lo más reciente primero (`limit` 1–200, 50 por defecto; `before` = solo los `id` menores). Cada fila: `id`, `at`, `conversation_id` (`null` si es la conversación privada de otra persona o una común con un agente que no puedes usar, como en `GET /home/audit`), `masked` (`true` en ese caso), `tool`, `outcome`, `ms`, `device` y `user` (`{"id", "name"}` o `null`). **Sin argumentos ni resultados.** Se guarda 90 días o 10 000 filas.
- `/system/state` trae el bloque `tools`: `status` (`ok`, `missing` = plugin no instalado, `unknown` = OpenClaw sin conexión, `error`), `version`, `families`, `unknown_tools` (lo que un aparato declaró y el plugin no conoce), `devices`, `latest` (la última versión publicada del plugin que conoce el gateway, o `null`; nunca consulta GitHub por esto) y `job` (la instalación en curso o la última, ver abajo, o `null`); `gateway_stats` cuenta las llamadas por `outcome` (`tools.calls`). `fogar-gw status` y `fogar-gw doctor` lo dicen en una frase (con «hay plugin X.Y.Z · fogar-gw plugin update» si `latest` es más nueva que `version`).
- **Auditoría:** cada llamada del agente deja además una fila en `audit_events` (canal `agent`): actor (`unknown` o la persona), `conversation_id`, `provider_device_id`, `target` (la herramienta), `call_id` (el del plugin), `run_id`, `agent_id`, `trace_id` (el id del turno, o el de la llamada sin turno), efecto, motivo (`agent_ceiling`, `not_visible`, `missing_scope`…), `outcome` y duración. Una llamada sin conversación del gateway ni herramienta resuelta no tiene nivel y se apunta como `tools.call.manage` (el más alto, falla cerrado). Nunca argumentos ni resultados. `tool_calls` (el registro de arriba) se sigue escribiendo igual.
- Los argumentos, los resultados y las etiquetas de perfil **nunca van a un log** del gateway (a DEBUG, solo longitudes).

### Actualizar el plugin Fogar

El gateway compara la versión del plugin instalada (la que contesta `fogar.hello`) con las publicadas como GitHub Releases de `fogarhome/fogar-openclaw` (repo fijo, API pública sin token; caché de 6 h) y puede instalar una. Las tres rutas son `manage` (owner/admin con `home:admin`, o la máquina); un member, un aparato del hogar o un admin sin `home:admin` reciben `403 {"detail": "missing_scope"}`.

| Ruta | Respuesta |
|---|---|
| `GET /system/orchestrator/plugin` (lectura, auditada) | `{"installed", "latest", "available": [{"version", "published_at", "notes"}], "can_install", "reason"?, "job", "checked_at", "warning"?}`. `available` va de la más nueva a la más vieja y solo trae versiones `X.Y.Z` de releases publicadas (ni borrador ni pre-release) con sus dos ficheros: `fogarhome-openclaw-plugin-fogar-X.Y.Z.tgz` y `SHA256SUMS`. `installed` es `null` si el plugin no está o OpenClaw no está conectado. `reason` (con `can_install: false`): `remote_orchestrator` (OpenClaw está en otra máquina: `OPENCLAW_HOST` no es loopback) u `openclaw_not_found` (ni `OPENCLAW_BIN`, ni `openclaw` en el `PATH` del servicio, ni `node` con `~/.openclaw/git-install/openclaw-launcher.mjs`). `warning: "github_unavailable"`: GitHub no contestó (10 s de plazo) y la lista es la última que había, con su `checked_at` (`null` si nunca se leyó) |
| `POST /system/orchestrator/plugin/check` (lectura, auditada) | Lo mismo, preguntando ya a GitHub; como mucho una vez por minuto (antes, la caché) |
| `POST /system/orchestrator/plugin/install` `{"version": "X.Y.Z", "confirm": true, "accept_capabilities"?: true}` | `202 {"job": {"version", "status": "installing", "started_at"}}`. Sin `confirm: true` → `409 {"detail": {"code": "confirmation_required"}}`. OpenClaw no está aquí → `503 cannot_install`. Ya hay una en curso → `409 install_in_progress`. Una versión que no está en `available` (también una URL o una ruta: no se descarga nada) → `422 unknown_version`; un campo de más o `confirm` que no sea booleano → `422` de validación. La fila de auditoría se escribe **antes** de empezar: si no se puede, `503 audit_unavailable` y no se instala nada |

**El trabajo** (uno cada vez, en memoria: no sobrevive a un reinicio del gateway) descarga el paquete y `SHA256SUMS` (≤ 5 MB, solo de `github.com` y `*.githubusercontent.com`, también al redirigir), comprueba el sha256, ejecuta `openclaw plugins install npm-pack:<tgz> --force` en esta máquina (sin shell, 5 min de plazo; de su salida solo se guarda el código) y vuelve a hacer `fogar.hello` (que reenvía el catálogo) cada 6 s durante unos 90 s, porque OpenClaw tarda hasta ~60 s en recargar el plugin. `job`: `{"version", "status", "reason"?, "started_at", "finished_at"?}`; `status` pasa de `installing` a `done` (el plugin contesta la versión pedida) o `failed` con `reason`: `download_failed`, `too_large`, `checksum_mismatch` (no se instala nada), `consent_required` (ver abajo), `install_failed` (OpenClaw salió con error, también si la versión no es compatible), `install_timeout`, `not_applied` (OpenClaw la guardó pero el plugin sigue en otra versión: se aplica al reiniciar OpenClaw) o `internal_error`. Se ve en esta ruta y en `/system/state` (`tools.job`), con su stream. `SHA256SUMS` garantiza la integridad de la descarga, no su autenticidad (viene de la misma release): quien pueda publicar releases en `fogarhome/fogar-openclaw` controla lo que se instala.

**Permisos nuevos.** Si la versión añade capacidades, OpenClaw no la instala hasta que alguien las acepta. El trabajo acaba en `failed` con `reason: "consent_required"` y `consent: {"tools": [...], "other": [...]}`: las herramientas que declara el paquete y el plugin instalado no tiene, y las demás claves de su manifiesto que dan capacidades. **Enséñaselo a la persona** y, si lo acepta, repite el `POST` con `accept_capabilities: true`. Solo vale para el paquete que se enseñó (mismo sha256): si no se había enseñado, o ha cambiado, vuelve a salir `consent_required`. La auditoría lo apunta (`target`: `X.Y.Z accept_capabilities`).

---

## 20. Approvals in the chat

When OpenClaw needs permission to run a command (`exec`) or for a plugin action (`plugin`) in a Fogar conversation, the gateway passes it to the chat and lets any device that sees that conversation answer. **An approval is only ever created by code** (OpenClaw), never by the agent: the agent has no tool or method to create or answer them.

A message that OpenClaw would take as one of its orders (`/approve <id> …` among them) leaves only from whoever may answer a high-risk approval in that conversation (an admin or owner with `home:admin`, as `POST /approvals/{id}` decides it), never from a guest (`speaker_role` §4) or a household device; anyone else gets `command_not_permitted` (§9) and nothing reaches OpenClaw.

### Receiving them

- **Live:** `approval_requested` and `approval_resolved` (§12) reach every `/ws/stream` session and every `/events` stream that has that conversation open, in order with the rest of the messages. They belong to no turn: they carry no `turn_id`.
- **On opening a conversation:** `GET /conversations/{id}/approvals` (`conversations:read`) returns the pending ones, shaped like `approval_requested`. `404` if the caller cannot see that conversation.
- **All of them, across conversations:** `GET /approvals` (`conversations:read`) returns every pending one the caller can see, the one that expires first on top, at most 64 (the gateway's limit), shaped like `approval_requested`. It uses the same filter as `/events`: conversations the caller can see (never another member's private one) and, for a device with `allowed_agents`, only those of its agents; the machine (`ADMIN_TOKEN`) sees all. (`GET /conversations/{id}/approvals` applies the same filter: `[]` for a person's own conversation whose agent they may no longer use. So does answering: `POST /approvals/{id}` is a `404` `approval_not_found` for an agent outside the device's `allowed_agents`.) For an inbox: call it on start and after a `resync`, then follow `/events`. Seeing one does not mean the caller may answer it (`risk`, below). Example:

  ```json
  [{"type":"approval_requested","id":"9f2c…","conversation":"c-1","kind":"exec","title":"Ejecutar un comando","summary":"ls -la /tmp","risk":"high","expires_at":"2026-12-15T18:02:00+00:00"},
   {"type":"approval_requested","id":"41ab…","conversation":"c-7","kind":"plugin","title":"Enviar el correo","summary":"","risk":"normal","expires_at":"2026-12-15T18:05:00+00:00"}]
  ```
- When it guards an action of the gateway itself (the house, `ha_act`), its `summary` starts with where it was asked from: «Desde «Tele del salón»» (and «, un invitado» if a guest spoke on that device, `speaker_role` §4, whose `title` also starts with «Invitado · »), or «Sin aparato detrás (una tarea o un aviso)».
- The `id` is the gateway's; OpenClaw's never leaves. `title` and `summary` (the command, for an `exec`) come from OpenClaw already stripped of control, bidi and invisible characters, and truncated (120 and 500 characters). Render them as text, never as Markdown or HTML.
- `risk: "high"`: **every `exec`** (a command on OpenClaw's machine) and every plugin whose severity is not `info` or `warning` (OpenClaw's default): `critical`, an unknown value or none. Only an admin or owner can approve it (see below).
- They expire when OpenClaw says so (`expires_at`); the gateway sets no deadline of its own. While the conversation has a pending one, its turn does not expire by `TURN_TIMEOUT_S`.
- They live in memory: on reconnecting to OpenClaw the missing pending ones are recovered; after a gateway restart all come back, with a new `id`.
- The command is shown on one line, with no repeated blanks, so nothing can be hidden behind line breaks or spaces.

### Answering: `POST /approvals/{id}`

Needs `conversations:write`. Strict body: `{"decision": "approve" | "deny"}`. The first answer wins, whether from a device or from OpenClaw's Control UI; afterwards everyone receives `approval_resolved`.

| Response | When |
|---|---|
| `200 {"id", "decision": "approved" \| "denied"}` | Answered in OpenClaw |
| `422 invalid_params` (`field`, `error`) | Malformed body, `decision` missing or invalid, extra fields |
| `404 approval_not_found` | It does not exist, or belongs to a conversation the answerer cannot see |
| `409 already_resolved` | Another answer, OpenClaw or the expiry won |
| `403 missing_scope` | The answerer may not: see below |
| `403 role_not_allowed` | In a household conversation, a person whose role may not write there (a custom role with «Hablar con Fogar» and without «Controlar la casa»): deciding for the household's agent is speaking for the household |
| `503 audit_unavailable` | A high-risk one that could not be recorded in the audit log first: it is not answered |
| `503 orchestrator_unavailable` | Could not answer in OpenClaw; it stays pending and can be retried |

**Who may:** decided by the authorization layer (§0, "Who sees what") with the answerer:
- `risk: "normal"` (only plugins with `info` or `warning`): level `operate`, the person in the conversation (in a household one, any household device, and a person only if they may write there).
- `risk: "high"`: level `sensitive`, only an admin or owner with `home:admin`; clicking "Approve" is their confirmation. When it guards a call to a `sensitive` tool of a Fogar device (§19), that call then runs as them, once. The machine (`ADMIN_TOKEN`) may too. In a member's private conversation nobody else sees it, so it is blocked: answer it from OpenClaw's Control UI or let it expire.

Each applied answer is recorded in the audit log (`approvals.resolve` or `approvals.resolve.sensitive`, with its outcome). Neither the command nor the title go to the logs.

**Limits:** at most 8 pending per conversation, 16 per requester (a person across their private conversations; a household device across the conversations it opened) and 64 in the gateway (the rest are only visible in OpenClaw). The 30 s grants of approved Fogar tool calls have the same 16 per requester: past it, that requester's oldest goes. No push: an approval only reaches a device that has the chat or `/events` open (or asks `GET /approvals`).

---

## 21. Timers, reminders, orders and notices

The gateway keeps timers and reminders itself, with no agent involved: they survive a restart and fire on time with OpenClaw down. When one is due it leaves a **notice**, kept until somebody marks it as seen.

Reading needs `conversations:read`; creating, cancelling, marking as seen and the voice need `conversations:write`. Only a device may call (the machine gets `403 device_required`).

**Who sees them.** Each one belongs to a person (`owner: "person"`) or to the household (`owner: "home"`). A personal device sees its person's and the household's; a household device only the household's. One created in a household conversation is also hidden from whoever may not use that conversation's agent. Nobody else sees a person's, not even an admin: for them it is the same `404` as one that does not exist.

**Older gateways.** One without this section answers `/automations` with `404`, or, when it serves the web panel, with `200` and an HTML page. Treat both (any answer that is not JSON) as "not available".

**A `kind` you do not know** (in `/automations`, `/notices` or a `notice` event): skip that item, never the list. Orders arrived after timers and reminders.

Every instant is UTC with whole seconds (`2026-12-26T08:00:00Z`). `now` is the gateway's clock: count down from it, not from the device's.

### `GET /automations`

The active ones the device sees, the next one first.

```json
{"now":"2026-12-25T18:00:00Z","timezone":"Europe/Madrid","automations":[
  {"id":"5b1c…","kind":"timer","text":"pasta","next_at":"2026-12-25T18:10:00Z","duration_s":600,
   "local_time":null,"days":[],"owner":"person","conversation":"c-1",
   "device":{"id":"d-1","name":"Mac","self":true},"created_at":"2026-12-25T18:00:00Z"},
  {"id":"77ab…","kind":"reminder","text":"sacar la basura","next_at":"2026-12-28T08:00:00Z","duration_s":null,
   "local_time":"2026-12-26T09:00:00","days":["mon","thu"],"owner":"home","conversation":null,
   "device":null,"created_at":"2026-12-25T18:00:00Z"}]}
```

- `timezone`: the household's (`PATCH /home`), or `null` if nobody chose one.
- `text`: `null` in a timer that has none.
- `duration_s`: what was asked with `in_s`; `null` if it was asked with `at`. `local_time`: the household's local time asked with `at`; `null` with `in_s`.
- `device`: where it was asked, or `null` if it is unknown or no longer there.

### `POST /automations`

```json
{"request_id":"6f0e…","kind":"reminder","text":"sacar la basura","at":"2026-12-26T09:00:00","days":["mon","thu"],"conversation":"c-1"}
```

| Field | |
|---|---|
| `request_id` | Required: 1–128 visible ASCII characters, new for each order. Repeating it from the same device returns the one already created (`200`), so a retry never creates two |
| `kind` | `timer` or `reminder` |
| `text` | Up to 500 characters. Required in a reminder, optional in a timer |
| `in_s` | Whole seconds from now, from 1 up to a year. The only way for a timer |
| `at` | Only in a reminder, instead of `in_s`: the household's local time, with no offset (`2026-12-26T09:00:00`), up to a year ahead |
| `days` | Only with `at`: `mon`…`sun`, repeats at that time on those days, from that date on |
| `conversation` | Optional. Decides whose it is: the conversation's owner, or the household. Without it, the device's person (or the household) |

`201` (or `200` if repeated) with the automation. Errors, always `{"detail": "<code>"}`:

| Response | When |
|---|---|
| `422 invalid_automation` | Malformed body: a missing, unknown or invalid field |
| `422 in_the_past` | `at` has already passed (with no `days`) |
| `409 timezone_not_set` | `at` in a household with no time zone. Timers and `in_s` do not need one |
| `409 automations_limit` | 100 active ones already for that person, or for the household |
| `404 Conversation not found` | `conversation` does not exist or the device cannot see it |

Local time is kept as such: "at 9:00" stays at 9:00 through a clock change or a new time zone. A time skipped by the clock change goes to the first valid moment; a repeated one, to the first.

### Scheduled orders (`kind: "order"`)

Something the agent does by itself later, once or regularly, in the name of the person who asked. Only a person's, never the household's, and only from a device of theirs: anything else is `422 private_only`. The result stays in the order's own chat, and a notice says how it ended.

```json
{"request_id":"91ce…","kind":"order","name":"Correo","text":"Mira el correo y dime si hay algo urgente",
 "at":"2026-12-27T08:00:00","days":["mon","tue","wed","thu","fri"],"options":{"notify":"news","voice":"short"}}
```

| Field | |
|---|---|
| `name` | Required, up to 80 characters: what is shown and said |
| `text` | Required, up to 2000 characters: what the agent has to do |
| `in_s`, `at`, `days` | As in a reminder |
| `every_h` | Every so many hours, 1 to 168, from now or from `at`; not with `in_s` or `days`. Elapsed time: a clock change does not move it |
| `options` | Optional, a closed list; what is left out takes its default |
| `conversation` or `agent` | Optional: which agent does it. Without either, the device's usual one. `422 agent_not_available` or `agent_not_permitted` |

| Option | Default | Otherwise |
|---|---|---|
| `notify` | `always` | `news`: no notice when the agent has nothing new to tell |
| `voice` | `none`: the notice does not sound | `short`: says it is done. `full`: reads the result, up to 500 characters. It rings on the person's notice device |
| `card` | `auto`: the device puts the card away by itself; the notice stays unseen in the list | `sticky`: it stays until dismissed |
| `permission` | `wait`: if a step needs approval and nobody answers, it stops and waits for the person | `skip`: the agent goes on without that step and says so |
| `chat` | `same`: always the same chat | `new`: one for each run |

An order in `GET /automations` has these fields too. It is also listed while `paused`, and a one-off one while its run has not ended:

```json
{"kind":"order","name":"Correo","every_h":null,"options":{"notify":"news","voice":"short","card":"auto","permission":"wait","chat":"same"},
 "chat":"c-9","status":"active","pause_reason":null,
 "run":{"id":"r-1","status":"done","error":null,"due_at":"2026-12-28T07:00:00Z","ended_at":"2026-12-28T07:00:41Z"}}
```

- `chat`: the conversation of its last run; `null` before the first.
- `pause_reason`: `person`, or why it can no longer run: `device_gone` (the device it was asked from was removed or its person deactivated), `not_allowed` or `agent_not_allowed`. The person's permissions are read again before every run. Pausing does not cut a run that is going on; losing access does. `{"paused":false}` from another device of theirs moves it to that device.
- `run`: the last one, or `null`. `status`: `pending` (its time came, it has not started), `running`, `waiting` (for a permission), `done`, `failed` or `unconfirmed` (it was cut short and it is not known how much was done: it is **never** repeated by itself). `error` is a code; show a general text for one you do not know: `not_started`, `too_long`, `stopped`, `permission_timeout`, `dismissed`, `cancelled`, `paused`, `interrupted`, the pause reasons and those of §9.

**Limits**, for everyone and not configurable: 10 orders per person counting the paused ones (`409 orders_limit`), 24 runs a day per person, 15 minutes per run without counting the time a permission is pending, and as always no more than 2 minutes without any progress from the agent (it ends `unconfirmed`). A run whose turn comes while the previous one has not ended is skipped. With OpenClaw down, or while the person's own agent is not ready, it waits until the next time (a one-off one, a day). After the gateway was off only the last missed one runs.

| Request | |
|---|---|
| `PATCH /automations/{id}` | Only what changes: `name`, `text`, `options` (those not named stay), the time (`in_s`, `at`, `days`, `every_h`: replaced as a whole) and `paused`. `200` with the order. `422 in_the_past` when resuming a one-off one whose time has gone, with no new time |
| `POST /automations/{id}/run` | Runs it now, apart from its schedule. `200`; `409 order_running` or `runs_limit` |
| `POST /automations/{id}/continue` | Goes on with one that is `waiting`: the agent carries on in the same chat and asks for the permission again, so it must be answered then. `200`; `409 order_not_waiting`. After 24 hours waiting it ends `failed` |

All three: `404 automation_not_found` for one that is not an order, does not exist or is not visible. From then on the order runs in the name of the device that called.

### `DELETE /automations/{id}`

Cancels it, and cuts the run of an order that is going on: `204`, also if it was already cancelled. `404 automation_not_found` if it does not exist, is not visible, or has already ended. Cancelling and firing at the same time ends in one of the two, never both.

### `GET /notices`

The unseen ones the device sees, oldest first. Call it on start, on every reconnection and after a `resync`.

```json
{"now":"2026-12-25T18:10:01Z","notices":[
  {"id":"a90d…","automation_id":"5b1c…","kind":"timer","text":"pasta","due_at":"2026-12-25T18:10:00Z","late":false,"ring":true,
   "ring_until":"2026-12-25T18:20:00Z","owner":"person","conversation":"c-1"}]}
```

- `automation_id`: the timer or reminder it comes from, as in `GET /automations`; `null` if it is no longer kept. A timer leaves that list when it fires: this tells the one that ended from the one that was cancelled. Older gateways do not send it.
- `ring`: whether it is **this** device's turn to sound: through its audio session on `/ws/stream` if it has one open and the voice is available (`ready.live_capabilities.tts`, then `status`): the gateway says the notice there and the device must not sound on its own as well. Otherwise, voice down or off included, on its own; if the voice comes back meanwhile, it goes quiet while a push with `conversation: null` speaks on `/ws/stream` and for good on `notice_seen`; a `status` alone is not enough, the gateway may take minutes to retry. Once someone attends it, it sends `POST /notices/{id}/seen`, or the gateway will say it again. A timer rings on the device where it was asked; even with its notices off; if that one is no longer valid (retired, disabled, or not allowed to read notices), on the notice device of its owner (the person's or the household's, §10). A reminder always rings on the notice device. With none chosen, with its notices off, or when it cannot see that notice or may not read any, it rings nowhere and is only shown. The other devices show it in silence.
- **A device that handles its notices** declares `notices` in the `capabilities` of the handshake (§1). On that connection the gateway neither says a notice nor marks it as seen: when `ring` is `true` the device shows it, asks for its voice with `POST /notices/{id}/speech` and sends `seen` only when somebody attends it. It counts per connection: with another audio session open without `notices`, the gateway speaks there. An older gateway ignores it and still speaks. Pushes from the agent and `/say` (§10, §18) do not change.
- `ring_until`: a timer rings up to 10 minutes after its time; from then on `ring` is `false`. `null` in a reminder.
- `late`: more than a minute has passed since its time (the gateway or the device was off). Of a repeated one that was missed several times, only the last one leaves a notice. And when it fires again, its earlier notices nobody saw become seen (`notice_seen`): there is never more than one unseen notice per automation.

- **Of an order**, `kind` is `order`, `text` is its name and there are two more fields: `card` (`auto` or `sticky`, above) and `outcome`: `done`, `failed`, `unconfirmed`, `waiting` (it needs a permission: offer `continue`), `paused` (it can no longer run) or `limit` (no runs left today; said once a day per order). `conversation` is the chat with the result. Said aloud by the gateway, it stops ringing but stays unseen.

### `POST /notices/{id}/seen`

`204`, also if it was already seen. Marking a `waiting` one as seen, or snoozing it, gives that run up. For everyone who sees it: the others receive `notice_seen` and must stop sounding. `404 notice_not_found` if it does not exist or is not visible: hide it.

### `POST /notices/{id}/snooze`

`{"in_s":600,"request_id":"…"}`: marks it as seen and creates one just like it, once, `in_s` seconds from now. Both or neither. It keeps its `kind` (an order's comes back as a reminder: nothing runs again), text, conversation and owner (a household notice stays the household's); the device that snoozes becomes its `device`. A repeating reminder keeps its own schedule.

`201` with the automation, or `200` with the same one if `request_id` is repeated for that notice. `404 notice_not_found`; `409 notice_seen` if somebody already dealt with it or a newer one replaced it (hide it, it is not an error for the person); `422 invalid_automation` and `409 automations_limit` as in `POST /automations`. The others receive `notice_seen` and `automations_changed`.

A notice the gateway says through an audio session counts as seen when its voice ends or a `cancel` stops it: from then on it answers `409`. If another device marks it as seen while the voice is speaking, the voice finishes the notice; only a `cancel` or a `send` with `interrupt` cuts it (the latter does not count as seen). To snooze it, send this first and the `cancel` after.

### `POST /notices/{id}/speech`

The voice of the notice, as the one of a message (§16): streaming PCM16 at 24 kHz. A timer with no text says «Ha terminado el temporizador». `503 tts_unavailable` with no TTS: the device plays its own sound.

### Events (`/events`)

| Event | When |
|---|---|
| `{"type":"notice","notice":{…}}` | One has just fired: the notice as in `GET /notices`, with the `ring` of this device. A device with its notices off (`push_enabled: false`) only gets the timer that was asked on it; the rest it can still list |
| `{"type":"notice_seen","id":"a90d…"}` | Somebody marked it as seen, or a newer notice of the same automation replaced it: hide it and stop sounding. It may name a notice this device never received: ignore it |
| `{"type":"automations_changed"}` | The list changed (created, cancelled, fired or a new time zone): ask for `GET /automations` again |

A notice may arrive both by `/events` and in `GET /notices`: tell them apart by `id`.

**At most 200 unseen notices** per person, and as many for the household: past that, the oldest goes.

**Kept for 30 days** once seen, cancelled or ended (a notice never seen, 30 days after it was left). Deleting a person deletes theirs. The text never reaches a log or the audit.
