"""Copia viva de la casa de Home Assistant (#462, I2), `app.state.ha_home`.

Por el túnel `ha_ws` de `/ws/ha`: en cada `ha_ws_opened` se suscribe a los eventos,
pide plantas, áreas, dispositivos, entidades, etiquetas, estados y exposición a Assist,
monta la copia entera y la cambia de golpe (nunca se sirve una a medias). Después la
mantiene al día con `state_changed` y los `*_registry_updated`, y avisa a sus oyentes
(el SSE de `/home/ha/stream`).

I3 (#464): `entity`/`entities` para leer, `call_service` para mandar una orden por el túnel,
la exposición a Assist releída cada `EXPOSE_REFRESH_S` (HA no avisa cuando cambia; si la
lectura falla queda `exposed: null`, que la política trata como «no expuesta») y el estado
`disabled` (la integración cortó el túnel con su interruptor).

Cuando cambia lo expuesto (un `entity_registry_updated` o la lista de exposición) se vuelven a
pedir los estados, con el mismo rebote que los registros: una integración que solo deja pasar lo
expuesto no manda el estado de lo que se acaba de exponer ni la baja de lo que se deja de exponer.

Nada de HA cierra el puente: `on_text` es la frontera y nunca lanza. A INFO solo van
recuentos y duraciones; a DEBUG, tipos, ids y longitudes. Las formas están en `model.py`.
"""

import asyncio
import functools
import json
import logging
import time
from collections import deque
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from fogar_gateway.core.config import settings
from fogar_gateway.models.schemas import ha_version_or_none
from fogar_gateway.services.authz import ACTIONS
from fogar_gateway.services.authz.declare import publishes
from fogar_gateway.services.ha import model
from fogar_gateway.services.ha.client import HaClient, HaError, Sender
from fogar_gateway.services.ha.tunnel import MessageTooLarge, Reassembler
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.stats import gateway_stats
from fogar_gateway.services.teardown import Teardown

logger = logging.getLogger(__name__)

REGISTRY_DEBOUNCE_S = 1.0
RETRY_BASE_S = 1.0
RETRY_MAX_S = 60.0
LISTENER_QUEUE_MAX = 1000
# Eventos `state`/`status`/`controls` recordados desde la última foto para que un `/home/ha/stream` que
# reconecta con `Last-Event-ID` reciba solo lo que se perdió (unos minutos con una casa movida).
HISTORY_MAX = 1000
# Cada cuánto se relee la exposición a Assist con la copia lista: un cambio en HA tarda como
# mucho esto en llegar.
EXPOSE_REFRESH_S = 30.0

Status = Literal["disconnected", "syncing", "ready", "unavailable", "auth_invalid", "disabled"]

# Orden fijado: primero las suscripciones, luego las listas (en este orden).
_REGISTRIES: dict[str, str] = {
    "floor": "config/floor_registry/list",
    "area": "config/area_registry/list",
    "device": "config/device_registry/list",
    "entity": "config/entity_registry/list",
    "label": "config/label_registry/list",
}
_REGISTRY_EVENTS = {f"{kind}_registry_updated": kind for kind in _REGISTRIES}
_EVENTS = ("state_changed", *_REGISTRY_EVENTS)
_EXPOSE = "homeassistant/expose_entity/list"
# `config/entity_registry/list` has no aliases (HA only puts them in the extended entry).
_ENTITY_ENTRIES = "config/entity_registry/get_entries"
# En `_dirty`, junto a los registros: hay que volver a pedir los estados.
_STATES = "states"


def _now() -> datetime:
    return datetime.now(UTC)


def _only_exposed(snap: dict) -> dict:
    """Lo que ve quien solo ve lo expuesto a Assist: esas entidades y los aparatos de ellas (un aparato
    cuyas entidades no se ven enseña el nombre, el fabricante y el modelo de algo que no existe para él)."""
    ents = [e for e in snap["entities"] if e["exposed"] is True]
    seen = {e["device_id"] for e in ents}
    return {**snap, "entities": ents, "devices": [d for d in snap["devices"] if d["id"] in seen]}


def _without_personal(snap: dict) -> dict:
    """Lo que ve quien no es la máquina: sin lo personal (`model.is_personal`) ni los aparatos que
    solo tienen eso (el móvil de una persona)."""
    ents, personal_devices = [], set()
    for e in snap["entities"]:
        if model.is_personal(e):
            personal_devices.add(e["device_id"])
        else:
            ents.append(e)
    personal_devices -= {e["device_id"] for e in ents}
    devices = [d for d in snap["devices"] if d["id"] not in personal_devices]
    return {**snap, "entities": ents, "devices": devices}


def _sees(listener: "HomeListener", seen_by_limited: bool, personal: bool) -> bool:
    """Si a ese oyente le llega un evento `state` (en vivo o al reanudar): lo personal, solo la
    máquina; lo no expuesto, solo quien ve toda la casa."""
    return (listener.personal or not personal) and (seen_by_limited or not listener.exposed_only)


def _view(snap: dict, exposed_only: bool, personal: bool) -> dict:
    snap = snap if personal else _without_personal(snap)
    return _only_exposed(snap) if exposed_only else snap


@dataclass
class _Copy:
    floors: list[dict]
    areas: list[dict]
    devices: dict[str, dict]
    registry: dict[str, dict]
    disabled: set[str]
    labels: list[dict]
    states: dict[str, dict]
    exposed: dict[str, bool] | None
    entities: dict[str, dict]
    # Las entidades cuyo registro cambió en HA y aún no se ha vuelto a leer (`_pending` de la casa).
    # No están en la copia mientras tanto: qué hay detrás de ese `entity_id` decide si pide permiso.
    pending: Mapping[str, int]

    def set_registry(self, kind: str, result: object) -> None:
        if kind == "floor":
            self.floors = model.floors(result)
        elif kind == "area":
            self.areas = model.areas(result)
        elif kind == "device":
            self.devices = model.devices(result)
        elif kind == "entity":
            self.registry, self.disabled = model.entity_registry(result)
        else:
            self.labels = model.labels(result)

    def set_aliases(self, aliases: dict[str, list[str]]) -> None:
        for entity_id, reg in self.registry.items():
            reg["aliases"] = aliases.get(entity_id, [])

    def build(self, entity_id: str) -> dict | None:
        if entity_id in self.disabled or entity_id in self.pending:
            return None
        return model.build_entity(
            entity_id,
            self.registry.get(entity_id),
            self.states.get(entity_id),
            self.devices,
            self.exposed,
        )

    def rebuild(self, registry_stale: bool = False) -> None:
        """`registry_stale`: the entity registry is being re-read; a new entity without its entry is
        left out until then (without its `platform` it cannot be told personal)."""
        entities = {}
        for entity_id in sorted(self.registry.keys() | self.states.keys()):
            if registry_stale and entity_id not in self.registry and entity_id not in self.entities:
                continue
            if (entity := self.build(entity_id)) is not None:
                entities[entity_id] = entity
        self.entities = entities


class HomeListener:
    """Un oyente de la copia: cola acotada; si se llena, queda `overflowed` y deja de recibir."""

    def __init__(
        self,
        home: "HomeAssistantHome",
        exposed_only: bool = False,
        client_id: str | None = None,
        personal: bool = False,
    ) -> None:
        self._home = home
        # Quien no es admin solo ve las entidades expuestas a Assist (`exposed is True`).
        self.exposed_only = exposed_only
        # Solo la máquina ve lo personal (`model.is_personal`).
        self.personal = personal
        self.client_id = client_id  # el aparato que escucha (None: la máquina)
        # (id, evento): el id va en el `id:` del SSE (`Last-Event-ID` al reconectar).
        self.queue: asyncio.Queue[tuple[int, dict]] = asyncio.Queue(maxsize=LISTENER_QUEUE_MAX)
        self.overflowed = False
        self.closed = False  # cortado desde fuera (`close_client`): el stream acaba

    def put(self, event_id: int, event: dict) -> None:
        if self.overflowed:
            return
        try:
            self.queue.put_nowait((event_id, event))
        except asyncio.QueueFull:
            self.overflowed = True

    def close(self) -> None:
        self._home._listeners.discard(self)

    def cut(self) -> None:
        """Corta al oyente ya: deja de recibir y despierta a su stream para que termine."""
        self.closed = True
        self.close()
        if not self.queue.full():  # llena: el stream ya tiene eventos con los que mirar `closed`
            self.queue.put_nowait((0, {}))  # solo despierta el `get`


class HomeAssistantHome:
    def __init__(self) -> None:
        self._owner: object | None = None
        self._client: HaClient | None = None
        self._reassembler = Reassembler(settings.HA_WS_MAX_MESSAGE_BYTES)
        self._gen = 0
        self._copy: _Copy | None = None
        # Eventos `state_changed` llegados mientras se sincroniza, ya reducidos (`_buffered`);
        # None: no se sincroniza.
        self._buffer: list[dict] | None = None
        # Los mismos, llegados mientras se vuelven a pedir los estados con la copia lista (`_read_states`).
        self._states_buffer: list[dict] | None = None
        # Cuántos había en el búfer activo cuando llegó la respuesta de `get_states`: los de después
        # son posteriores a ella y van encima sin comparar marcas (una baja puede venir sin estado viejo).
        self._buffer_cut: int | None = None
        self._dirty: set[str] = set()
        # `entity_id` → el número del último aviso de su registro; sale cuando se aplica una lista
        # pedida después de ese aviso.
        self._pending: dict[str, int] = {}
        self._registry_seq = 0
        self._sync_task: asyncio.Task[None] | None = None
        self._refetch_task: asyncio.Task[None] | None = None
        self._snapshot_task: asyncio.Task[None] | None = None
        self._expose_task: asyncio.Task[None] | None = None
        # Lecturas de la exposición: la que empezó antes nunca pisa a una posterior.
        self._expose_seq = 0
        self._expose_applied = 0
        self._listeners: set[HomeListener] = set()
        # Ids de los eventos: siempre suben, también entre reinicios (base: µs al arrancar), así
        # que un `Last-Event-ID` de otro proceso nunca se reanuda.
        self._seq = time.time_ns() // 1000
        # Lo emitido desde la última foto: (id, evento, ¿lo ve quien solo ve lo expuesto?, ¿es
        # personal?). Quien trae un id >= `_floor` lo tiene todo hasta ahí y puede reanudar.
        self._history: deque[tuple[int, dict, bool, bool]] = deque(maxlen=HISTORY_MAX)
        self._floor = self._seq
        # Aparato → el último id antes de cortarle el stream (`close_client`): sus permisos
        # cambiaron, así que al volver recibe una foto entera aunque traiga un id reanudable.
        self._cut_at: dict[str, int] = {}
        self._last_summary: dict | None = None
        # Resincronizaciones seguidas con la copia lista (`resync`): la primera es inmediata;
        # otra antes de RETRY_MAX_S espera el doble que la anterior (RETRY_BASE_S…RETRY_MAX_S).
        self._resync_delay = 0.0
        self._resync_at: float | None = None
        self.status: Status = "disconnected"
        # Called when the copy becomes ready or stops being ready (the agent's `ha` tools are only
        # on offer while it is). Must not raise.
        self.on_ready_change: Callable[[], None] | None = None
        self.ha_version: str | None = None
        self.synced_at: datetime | None = None

    # Lectura

    def summary(self) -> dict:
        c = self._copy
        return {
            "status": self.status,
            "ha_version": self.ha_version,
            "synced_at": self.synced_at.isoformat() if self.synced_at else None,
            "counts": {
                "floors": len(c.floors) if c else 0,
                "areas": len(c.areas) if c else 0,
                "devices": len(c.devices) if c else 0,
                "entities": len(c.entities) if c else 0,
            },
        }

    def snapshot(self, exposed_only: bool = False, personal: bool = False) -> dict | None:
        c = self._copy
        if self.status != "ready" or c is None:
            return None
        snap = {
            "as_of": _now().isoformat(),
            "floors": list(c.floors),
            "areas": list(c.areas),
            "devices": list(c.devices.values()),
            "entities": list(c.entities.values()),
            "labels": list(c.labels),
        }
        return _view(snap, exposed_only, personal)

    def entity(self, entity_id: str) -> dict | None:
        """La entidad pública (`model.build_entity`), solo con la copia lista."""
        c = self._copy
        if self.status != "ready" or c is None:
            return None
        return c.entities.get(entity_id)

    def entities(self) -> list[dict]:
        c = self._copy
        if self.status != "ready" or c is None:
            return []
        return list(c.entities.values())

    async def call_service(self, domain: str, service: str, data: dict, entity_id: str) -> None:
        """Manda una orden a HA y espera su resultado.

        `HaError("unavailable")` sin túnel o sin la copia lista. Lo demás se propaga tal cual:
        `timeout`, `closed` (el túnel se cerró o se abrió otro), `interrupted` (una
        resincronización la cortó) o el `code` de HA.
        """
        client = self._client
        if client is None or self.status != "ready":
            raise HaError("unavailable")
        await client.request(
            {
                "type": "call_service",
                "domain": domain,
                "service": service,
                "service_data": data,
                "target": {"entity_id": entity_id},
            }
        )

    @property
    def last_id(self) -> int:
        """El id del último evento emitido: una foto leída ahora está al día hasta él."""
        return self._seq

    def listen(
        self, exposed_only: bool = False, client_id: str | None = None, personal: bool = False
    ) -> HomeListener:
        listener = HomeListener(self, exposed_only, client_id, personal)
        self._listeners.add(listener)
        return listener

    def replay(self, listener: HomeListener, last_id: int | None) -> list[tuple[int, dict]] | None:
        """Lo que se perdió desde `last_id` (el `Last-Event-ID`), como lo vería ese oyente, o None
        si no se puede reanudar: hubo una foto después, ya no está en el historial, es de otro
        proceso o al aparato se le cortó el stream después (`close_client`). Síncrono: llamado
        justo tras `listen()`, sin await entre medias, no se pierde ni se repite nada."""
        if last_id is None or not self._floor <= last_id <= self._seq:
            return None
        if listener.client_id is not None and last_id <= self._cut_at.get(listener.client_id, -1):
            return None
        return [
            (event_id, event)
            for event_id, event, seen_by_limited, personal in self._history
            if event_id > last_id and _sees(listener, seen_by_limited, personal)
        ]

    def close_client(self, client_id: str) -> None:
        """Corta los `/home/ha/stream` abiertos de ese aparato (retirado, desactivado o con otros
        permisos): al reconectar se le recalcula lo que ve y recibe una foto entera."""
        self._cut_at[client_id] = self._seq
        for listener in [x for x in self._listeners if x.client_id == client_id]:
            listener.cut()

    def cut_listeners(self) -> None:
        """Cuts every `/home/ha/stream` now: the server is stopping (`core/server_exit`)."""
        for listener in list(self._listeners):
            listener.cut()

    def controls_changed(self) -> None:
        """An entity's policy changed: `GET /home/ha/controls` may say something else to anyone."""
        self._emit({"type": "controls"})

    def _forget_history(self) -> None:
        self._history.clear()
        self._floor = self._seq

    # Ciclo de vida del túnel

    def tunnel_opened(self, owner: object, ha_version: str | None, send: Sender) -> None:
        self._stop()
        self._owner = owner
        self.ha_version = ha_version_or_none(ha_version)
        self._client = HaClient(send)
        self._reassembler = Reassembler(settings.HA_WS_MAX_MESSAGE_BYTES)
        self._resync_delay = 0.0
        self._resync_at = None
        gateway_stats.ha_tunnel("opened")
        logger.info("ha: Túnel de Home Assistant abierto (HA %s).", self.ha_version or "?")
        self._start_sync(reset_first=False)

    def tunnel_closed(self, owner: object, reason: str) -> None:
        # Las rutas solo llaman con el puente vigente (`ha_link.current`): pasa a ser el dueño
        # aunque no abriera el túnel (HA rechazó al usuario al primer intento) o aunque el
        # sustituido aún no haya hecho su `bridge_detached`, que ya no tocará nada.
        self._owner = owner
        self._stop()
        self.ha_version = None
        status: Status = "disconnected"
        if reason == "auth_invalid":
            status = "auth_invalid"
        elif reason == "disabled":
            status = "disabled"
        self._set_status(status)

    def bridge_detached(self, owner: object) -> None:
        if owner is not self._owner:
            return
        self._stop()
        self._owner = None
        self.ha_version = None
        self._set_status("disconnected")

    def on_text(self, owner: object, kind: Literal["ha_ws", "ha_ws_part"], data: dict) -> None:
        """Un mensaje del túnel. Frontera: nunca lanza, nunca bloquea."""
        client = self._client
        if owner is not self._owner or client is None:
            gateway_stats.ha_dropped("before_open")
            return
        try:
            payload = self._payload(kind, data)
            if payload is not None and not client.handle(payload):
                gateway_stats.ha_dropped("unknown_id")
        except Exception as e:  # noqa: BLE001 — boundary of the /ws/ha receive loop: nothing from HA closes the bridge; the copy may be inconsistent, so resync
            logger.warning(
                "ha: fallo al procesar un mensaje de HA (%s); se resincroniza.", describe_error(e)
            )
            self.resync()

    def _payload(self, kind: str, data: dict) -> dict | None:
        if kind == "ha_ws_part":
            gateway_stats.ha_part()
            # `data` (str) y `last` (bool) ya los validó `/ws/ha` (`_tunnel`); otro tipo lo atrapa `on_text`.
            try:
                text = self._reassembler.feed_part(data["data"], data["last"])
            except MessageTooLarge:
                self._drop("too_large")
                return None
            if text is None:
                return None
            try:
                message = json.loads(text)
            except ValueError:
                message = None
            if not isinstance(message, dict) or message.get("type") != "ha_ws":
                self._drop("interrupted")
                return None
            payload = message.get("payload")
        else:
            if self._reassembler.pending:
                self._reassembler.discard()
                self._drop("interrupted")
                return None
            payload = data.get("payload")
        if not isinstance(payload, dict):
            gateway_stats.ha_dropped("unknown_id")
            return None
        return payload

    def _drop(self, kind: Literal["too_large", "interrupted"]) -> None:
        logger.debug("ha: mensaje del túnel descartado (%s); se resincroniza", kind)
        gateway_stats.ha_dropped(kind)
        self.resync()

    def resync(self) -> None:
        """Vuelve a sincronizar dentro de la misma apertura del túnel.

        Con una sincronización en marcha, la falla (`interrupted`): su backoff decide cuándo
        reintentar y la copia queda `unavailable`. Con la copia lista, empieza otra; si la
        anterior fue hace menos de RETRY_MAX_S, tras una espera que crece (nunca en bucle).
        """
        client = self._client
        if client is None:
            return
        task = self._sync_task
        if task is not None and not task.done():
            client.fail_pending("interrupted")
            return
        now = asyncio.get_running_loop().time()
        if self._resync_at is not None and now - self._resync_at < RETRY_MAX_S:
            self._resync_delay = min(max(self._resync_delay * 2, RETRY_BASE_S), RETRY_MAX_S)
        else:
            self._resync_delay = 0.0
        self._resync_at = now
        self._start_sync(reset_first=True, wait=self._resync_delay)
        # Una orden en vuelo (`call_service`) no espera a su timeout: la copia ya no es de fiar.
        client.fail_pending("interrupted")

    async def aclose(self) -> None:
        tasks = [
            t
            for t in (self._sync_task, self._refetch_task, self._expose_task, self._snapshot_task)
            if t is not None
        ]
        self._stop()
        self._owner = None
        self.ha_version = None
        self._set_status("disconnected")
        async with Teardown("ha: copia de la casa") as td:
            for task in tasks:
                await td.cancel(task, "sincronización", timeout=2.0)

    # Interno

    def _stop(self) -> None:
        """Olvida la apertura actual: cliente, tareas, copia y trozos."""
        self._gen += 1
        self._cancel_tasks()
        if self._client is not None:
            self._client.close()
            self._client = None
            gateway_stats.ha_tunnel("closed")
            logger.info("ha: Túnel de Home Assistant cerrado.")
        self._reassembler.discard()
        self._copy = None
        self._forget_history()  # lo recordado para reanudar también es de HA: se borra con la copia
        self.synced_at = None

    def _cancel_tasks(self) -> None:
        current = asyncio.current_task()
        for task in (self._sync_task, self._refetch_task, self._expose_task, self._snapshot_task):
            if task is not None and task is not current and not task.done():
                task.cancel()
        self._sync_task = None
        self._refetch_task = None
        self._expose_task = None
        self._snapshot_task = None
        self._buffer = None
        self._states_buffer = None
        self._dirty.clear()

    def _start_sync(self, reset_first: bool, wait: float = 0.0) -> None:
        client = self._client
        assert client is not None
        self._gen += 1
        self._cancel_tasks()
        self._reassembler.discard()
        self._copy = None
        self.synced_at = None
        self._set_status("syncing")
        self._sync_task = self._spawn(self._run(self._gen, client, reset_first, wait), "ha-sync")

    def _spawn(self, coro: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
        task = asyncio.get_running_loop().create_task(coro, name=name)
        task.add_done_callback(_log_task_failure)
        return task

    def _set_status(self, status: Status) -> None:
        was_ready = self.status == "ready"
        self.status = status
        if was_ready != (status == "ready") and (cb := self.on_ready_change) is not None:
            cb()
        summary = self.summary()
        if summary != self._last_summary:
            self._last_summary = summary
            self._emit({"type": "status", **summary})

    @publishes(ACTIONS["ha.home.read"])
    def _emit(self, event: dict, entity: dict | None = None) -> None:
        """`entity`: la entidad de un evento `state`; si es personal, solo llega a la máquina, y si no
        está expuesta a Assist, no llega a quien solo ve las expuestas. Un `snapshot` se recorta."""
        self._seq += 1
        event_id = self._seq
        seen_by_limited = entity is None or entity["exposed"] is True
        personal = entity is not None and model.is_personal(entity)
        if event["type"] == "snapshot":
            self._forget_history()  # quien reconecte con un id anterior recibe esta foto entera
        else:
            self._history.append((event_id, event, seen_by_limited, personal))
            if len(self._history) == HISTORY_MAX:
                self._floor = self._history[0][0] - 1  # lo anterior ya no se puede reenviar
        views: dict[tuple[bool, bool], dict] = {}
        for listener in list(self._listeners):
            key = (listener.exposed_only, listener.personal)
            if event["type"] == "snapshot":
                if key not in views:
                    views[key] = _view(event, *key)
                listener.put(event_id, views[key])
            elif _sees(listener, seen_by_limited, personal):
                listener.put(event_id, event)

    async def _run(self, gen: int, client: HaClient, reset_first: bool, wait: float) -> None:
        delay = RETRY_BASE_S
        if wait > 0:
            logger.debug("ha: resincronización en %.1f s", wait)
            await asyncio.sleep(wait)
            if gen != self._gen:
                return
        if reset_first:
            await client.reset()
        while gen == self._gen:
            try:
                await self._sync_once(gen, client)
                return
            except Exception as e:  # noqa: BLE001 — boundary of the sync task: any HA failure or odd shape is retried with backoff, never reaches the bridge
                if gen != self._gen:
                    return
                gateway_stats.ha_sync("failed")
                code = e.code if isinstance(e, HaError) else describe_error(e)
                logger.warning(
                    "ha: la sincronización de la casa falló (%s); reintento en %.0f s.",
                    code,
                    delay,
                )
                self._buffer = None
                self._copy = None
                self._set_status("unavailable")
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_MAX_S)
            if gen != self._gen:
                return
            await client.reset()

    async def _sync_once(self, gen: int, client: HaClient) -> None:
        started = asyncio.get_running_loop().time()
        self._buffer = []
        self._buffer_cut = None
        self._dirty.clear()
        self._pending.clear()
        for event_type in _EVENTS:
            await client.subscribe(event_type, functools.partial(self._on_event, gen))
        results = {kind: await client.request({"type": cmd}) for kind, cmd in _REGISTRIES.items()}
        states = model.states(await client.request({"type": "get_states"}, on_result=self._cut_buffer))
        seq, exposed = await self._read_exposed(client)
        aliases = await self._read_aliases(client, results["entity"])
        copy = _Copy([], [], {}, {}, set(), [], states, exposed, {}, self._pending)
        for kind, result in results.items():
            copy.set_registry(kind, result)
        copy.set_aliases(aliases)
        if gen != self._gen:
            return
        self._merge_all(copy.states, self._buffer or [])
        self._buffer = None
        copy.rebuild("entity" in self._dirty)
        self._copy = copy
        self._expose_applied = seq
        self.synced_at = _now()
        gateway_stats.ha_sync("ok")
        logger.info(
            "ha: Casa sincronizada: %d plantas, %d áreas, %d dispositivos, %d entidades en %.2f s.",
            len(copy.floors),
            len(copy.areas),
            len(copy.devices),
            len(copy.entities),
            asyncio.get_running_loop().time() - started,
        )
        self._set_status("ready")
        self._emit_snapshot()
        self._expose_task = self._spawn(self._expose_loop(gen, client), "ha-expose")
        if self._dirty:
            self._schedule_refetch(gen, client)

    async def _read_exposed(self, client: HaClient) -> tuple[int, dict[str, bool] | None]:
        """Lee la exposición a Assist: su número de orden y la lista, o None si no se sabe.

        Un fallo de HA (o una forma rara) es None: falla cerrado. `closed`/`interrupted` son
        del gateway (el túnel o la sincronización se cortaron) y se propagan.
        """
        self._expose_seq += 1
        seq = self._expose_seq
        try:
            return seq, model.exposed(await client.request({"type": _EXPOSE}))
        except (HaError, ValueError) as e:
            if isinstance(e, HaError) and e.code in ("closed", "interrupted"):
                raise
            code = e.code if isinstance(e, HaError) else describe_error(e)
            logger.debug("ha: sin exposición a Assist (%s)", code)
            return seq, None

    async def _read_aliases(self, client: HaClient, entity_result: object) -> dict[str, list[str]]:
        """The aliases of the enabled entities, asked in chunks (see `_ENTITY_ENTRIES`).

        Aliases only help to find an entity, so a failure of HA (or an odd shape) is "no aliases".
        `closed`/`interrupted` are the gateway's (the tunnel or the sync was cut) and propagate.
        """
        ids = sorted(model.entity_registry(entity_result)[0])
        out: dict[str, list[str]] = {}
        for start in range(0, len(ids), model.ALIASES_CHUNK):
            chunk = ids[start : start + model.ALIASES_CHUNK]
            msg = {"type": _ENTITY_ENTRIES, "entity_ids": chunk}
            try:
                found = model.entity_aliases(await client.request(msg))
                # Only what was asked: a reply never adds aliases to another entity.
                asked = set(chunk)
                out |= {k: v for k, v in found.items() if k in asked}
            except HaError as e:
                if e.code in ("closed", "interrupted"):
                    raise
                logger.debug("ha: no entity aliases (%s)", e.code)
                return {}
        return out

    def _set_exposed(self, copy: _Copy, seq: int, exposed: dict[str, bool] | None) -> bool:
        """Pone en la copia una lectura de la exposición; False si no cambia nada o es vieja."""
        if seq < self._expose_applied:
            return False
        self._expose_applied = seq
        if exposed == copy.exposed:
            return False
        copy.exposed = exposed
        return True

    async def _expose_loop(self, gen: int, client: HaClient) -> None:
        """Con la copia lista, relee la exposición cada EXPOSE_REFRESH_S (HA no avisa).

        Solo acaba cuando cambia `gen` (cierre, otra apertura, resincronización): mientras la
        copia esté lista, una lectura fallida deja `exposed: null` y se vuelve a intentar.
        """
        while gen == self._gen:
            await asyncio.sleep(EXPOSE_REFRESH_S)
            if gen != self._gen:
                return
            try:
                seq, exposed = await self._read_exposed(client)
            except Exception as e:  # noqa: BLE001 — boundary of the expose task: it must not die while the copy is ready; a read that failed for any reason is an unknown exposure (fail closed)
                # `closed` también sale de un `send` roto sin que nadie haya cortado nada: solo
                # se deja de releer si de verdad cambió la apertura o la sincronización.
                if gen != self._gen or self._copy is None:
                    return
                code = e.code if isinstance(e, HaError) else describe_error(e)
                logger.debug("ha: sin exposición a Assist (%s)", code)
                seq, exposed = self._expose_seq, None
            copy = self._copy
            if gen != self._gen or copy is None:
                return
            try:
                if not self._set_exposed(copy, seq, exposed):
                    continue
                # Una integración que solo deja pasar lo expuesto tampoco dio el registro ni el estado de
                # lo que se acaba de exponer: se vuelven a pedir, con rebote.
                if exposed is not None:  # una lectura fallida no dice qué cambió
                    self._dirty |= {"device", "entity", _STATES}
                    self._schedule_refetch(gen, client)
                before = copy.entities
                copy.rebuild(self._registry_stale())
                if copy.entities != before:
                    self._emit_snapshot()
            except Exception as e:  # noqa: BLE001 — boundary of the expose task: a copy that could not be rebuilt is unknown, so resync (as the refetch task does)
                if gen != self._gen:
                    return
                logger.warning(
                    "ha: no se pudo aplicar la exposición a Assist (%s); se resincroniza.",
                    describe_error(e),
                )
                self.resync()
                return

    @staticmethod
    def _buffered(data: dict) -> dict | None:
        """Un `state_changed` reducido al llegar: nunca se guardan atributos crudos de HA."""
        entity_id = data.get("entity_id")
        if not isinstance(entity_id, str):
            return None
        new, old = data.get("new_state"), data.get("old_state")
        old_updated = old.get("last_updated") if isinstance(old, dict) else None
        return {
            "entity_id": entity_id,
            "new": model.reduce_state(new) if isinstance(new, dict) else None,
            "old_updated": old_updated if isinstance(old_updated, str) else None,
        }

    def _cut_buffer(self) -> None:
        """Llegó la respuesta de `get_states` (`HaClient.request(on_result=…)`)."""
        active = self._buffer if self._buffer is not None else self._states_buffer
        self._buffer_cut = len(active) if active is not None else None

    def _merge_all(self, states: dict[str, dict], entries: list[dict]) -> None:
        cut = len(entries) if self._buffer_cut is None else self._buffer_cut
        for i, entry in enumerate(entries):
            self._merge_buffered(states, entry, after=i >= cut)

    @staticmethod
    def _merge_buffered(states: dict[str, dict], entry: dict, after: bool = False) -> None:
        """`after`: llegó después de la respuesta de `get_states`, así que es posterior a ella (HA manda
        en orden). Si no, se compara con las marcas de tiempo."""
        entity_id = entry["entity_id"]
        fetched = states.get(entity_id)
        reduced = entry["new"]
        if reduced is not None:
            if after or fetched is None or model.is_newer(reduced["last_updated"], fetched["last_updated"]):
                states[entity_id] = reduced
        elif fetched is not None:
            if after or not model.is_newer(fetched["last_updated"], entry["old_updated"]):
                del states[entity_id]

    def _emit_snapshot(self) -> None:
        if (snap := self.snapshot(personal=True)) is not None:
            self._emit({"type": "snapshot", **snap})

    def _on_event(self, gen: int, event: dict) -> None:
        """Handler de las suscripciones; síncrono, dentro de `on_text`."""
        if gen != self._gen:
            return
        event_type = event.get("event_type")
        data = event.get("data")
        if not isinstance(data, dict):
            return
        if event_type == "state_changed":
            if self._buffer is not None:
                if (entry := self._buffered(data)) is not None:
                    self._buffer.append(entry)
            elif self._copy is not None:
                if self._states_buffer is not None and (entry := self._buffered(data)) is not None:
                    self._states_buffer.append(entry)
                self._apply_state(self._copy, data)
        elif isinstance(event_type, str) and (kind := _REGISTRY_EVENTS.get(event_type)):
            self._dirty.add(kind)
            if kind == "entity":
                self._set_pending(data)
            if self._buffer is None and self._copy is not None and self._client is not None:
                self._schedule_refetch(gen, self._client)

    def _set_pending(self, data: dict) -> None:
        # Un `update` que no renombra deja lo mismo detrás del `entity_id` (HA también lo manda cuando
        # un reproductor cambia lo que sabe hacer): esa entidad se sigue usando.
        if data.get("action") == "update" and "old_entity_id" not in data:
            return
        self._registry_seq += 1
        for entity_id in (data.get("entity_id"), data.get("old_entity_id")):
            if isinstance(entity_id, str):
                self._pending[entity_id] = self._registry_seq
                if self._copy is not None:
                    self._copy.entities.pop(entity_id, None)

    def _apply_state(self, copy: _Copy, data: dict) -> None:
        entity_id = data.get("entity_id")
        if not isinstance(entity_id, str):
            return
        new = data.get("new_state")
        if not isinstance(new, dict):
            copy.states.pop(entity_id, None)
            if (gone := copy.entities.pop(entity_id, None)) is not None:
                self._emit({"type": "state", "entity_id": entity_id, "removed": True}, gone)
            return
        copy.states[entity_id] = model.reduce_state(new)
        if (
            entity_id not in copy.entities
            and entity_id not in copy.registry
            and self._registry_stale()
        ):
            # Una entidad nueva sin su entrada del registro, que se está releyendo: aún no se sabe si
            # es personal (`platform`). Sale con la foto de después de la relectura.
            return
        entity = copy.build(entity_id)
        before = copy.entities.get(entity_id)
        if entity is None or before == entity:
            return  # nada cambió de lo que ven los clientes (p. ej. un atributo que no se guarda)
        copy.entities[entity_id] = entity
        if before is None or _beyond_state(before) != _beyond_state(entity):
            # Una entidad que aparece (o vuelve) o cambia de nombre o clase no cabe en un `state`:
            # sin la foto de cada 25 s nadie la arreglaría, así que va una foto (una por ráfaga).
            self._schedule_snapshot()
        self._emit(
            {
                "type": "state",
                "entity_id": entity_id,
                "state": entity["state"],
                "last_changed": entity["last_changed"],
                "attributes": entity["attributes"],
            },
            entity,
        )

    def _schedule_snapshot(self) -> None:
        if self._snapshot_task is None or self._snapshot_task.done():
            self._snapshot_task = self._spawn(self._snapshot_soon(self._gen), "ha-snapshot")

    async def _snapshot_soon(self, gen: int) -> None:
        await asyncio.sleep(REGISTRY_DEBOUNCE_S)
        if gen == self._gen:
            self._emit_snapshot()

    def _entities_or_exposure_changed(
        self, entity_result: object, expose: tuple[int, dict[str, bool] | None] | None
    ) -> bool:
        copy = self._copy
        if copy is None:
            return True
        registry, disabled = model.entity_registry(entity_result)
        if registry.keys() | disabled != copy.registry.keys() | copy.disabled:
            return True
        return expose is not None and expose[1] != copy.exposed

    async def _read_states(self, client: HaClient) -> dict[str, dict]:
        """`get_states` otra vez con la copia lista. Los `state_changed` siguen aplicándose a la copia y
        se guardan también (`_states_buffer`) para ponerlos encima de la respuesta."""
        self._states_buffer, self._buffer_cut = [], None
        return model.states(await client.request({"type": "get_states"}, on_result=self._cut_buffer))

    def _registry_stale(self) -> bool:
        """A registry change is waiting to be re-read, or being re-read."""
        task = self._refetch_task
        return "entity" in self._dirty or (task is not None and not task.done())

    def _schedule_refetch(self, gen: int, client: HaClient) -> None:
        if self._refetch_task is None or self._refetch_task.done():
            self._refetch_task = self._spawn(self._refetch(gen, client), "ha-refetch")

    async def _refetch(self, gen: int, client: HaClient) -> None:
        while self._dirty and gen == self._gen:
            await asyncio.sleep(REGISTRY_DEBOUNCE_S)
            kinds = [kind for kind in _REGISTRIES if kind in self._dirty]
            # La lista de exposición cambió (`_expose_loop`): los estados también.
            states_too = _STATES in self._dirty
            self._dirty.clear()
            asked = self._registry_seq
            logger.debug("ha: se recargan %d registros", len(kinds))
            try:
                results = {
                    kind: await client.request({"type": _REGISTRIES[kind]}) for kind in kinds
                }
                # HA no avisa de un cambio de exposición: se relee con el registro de entidades.
                expose = await self._read_exposed(client) if "entity" in kinds else None
                aliases = (
                    await self._read_aliases(client, results["entity"])
                    if "entity" in kinds
                    else None
                )
                # Lo último, para aplicarlo sin otra espera de por medio. Con el registro de entidades,
                # solo si cambió qué entidades hay o qué está expuesto (lo recién expuesto llega sin
                # estado; lo que se deja de exponer, sin baja).
                if "entity" in kinds and not states_too:
                    states_too = self._entities_or_exposure_changed(results["entity"], expose)
                if states_too and "device" not in results:  # y el aparato de lo recién expuesto
                    results["device"] = await client.request({"type": _REGISTRIES["device"]})
                states = await self._read_states(client) if states_too else None
                copy = self._copy
                if gen != self._gen or copy is None:
                    return
                for kind, result in results.items():
                    copy.set_registry(kind, result)
                if aliases is not None:
                    copy.set_aliases(aliases)
                    for entity_id in [k for k, seq in self._pending.items() if seq <= asked]:
                        del self._pending[entity_id]
                if expose is not None:
                    self._set_exposed(copy, *expose)
                if states is not None:
                    self._merge_all(states, self._states_buffer or [])
                    copy.states = states
            except Exception as e:  # noqa: BLE001 — boundary of the refetch task: a failed reload leaves the copy unknown, so resync
                if gen != self._gen:
                    return
                code = e.code if isinstance(e, HaError) else describe_error(e)
                logger.warning("ha: no se pudo recargar un registro (%s); se resincroniza.", code)
                self.resync()
                return
            finally:
                self._states_buffer = None
            copy.rebuild("entity" in self._dirty)  # dirty again: another round follows
            self._set_status("ready")
            self._emit_snapshot()


def _beyond_state(entity: dict) -> dict:
    """Lo de una entidad que un evento `state` no lleva."""
    return {k: v for k, v in entity.items() if k not in ("state", "last_changed", "attributes")}


def _log_task_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (e := task.exception()) is not None:
        logger.warning("ha: %s terminó con un fallo (%s)", task.get_name(), describe_error(e))
