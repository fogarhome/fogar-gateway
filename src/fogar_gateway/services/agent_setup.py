"""Crea en OpenClaw, ya cerrados, los agentes de Fogar (el propio de cada persona y los comunes),
comprueba que lo están y vigila que sigan así; quita el que se elimina y, pasado su plazo, lo borra. También los tres ajustes de todo OpenClaw que separan a los agentes entre sí.

Un agente es `ready` solo comprobado. Nunca adopta uno ajeno ni vuelve a cerrar solo el que alguien
abrió: lo dice (`reason`) y espera a que una persona lo pida (`retry`)."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Final, NamedTuple
from uuid import uuid4

from sqlmodel import Session, col, or_, select, update

from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import PersonalAgentRecord, UserRecord
from fogar_gateway.services.audit import AuditUnavailable, audit, audit_required
from fogar_gateway.services.authz import Actor, Decision
from fogar_gateway.services.openclaw import closed_agents
from fogar_gateway.services.openclaw.client import (
    ORCHESTRATOR_UNAVAILABLE_ERROR,
    OrchestratorRequestError,
    check_session_key,
)
from fogar_gateway.services.openclaw.execution import execution
from fogar_gateway.services.openclaw.failures import ORCHESTRATOR_ERROR
from fogar_gateway.services.personal_agents import (
    ERASING,
    NAME_TAKEN,
    NO_ADMIN,
    PENDING,
    READY,
    REMOVED,
    REMOVING,
    groups_of,
    only_a_name,
)
from fogar_gateway.services.reconnection import describe_error

logger = logging.getLogger(__name__)

# En la auditoría: nadie lo pide directamente, así que no se registra como acción (`automations.fired`).
WRITTEN_ACTION: Final = "home.agents.write"  # apuntado ANTES de escribir: sin fila no se escribe
CHECKED_ACTION: Final = "home.agents.state"
ERASED_ACTION: Final = "home.agents.erase"  # el borrado del todo, pasado su plazo
RETRY_S: Final = 20.0  # con alguno a medias (OpenClaw caído o arrancando)
WRITE_TIMEOUT_S: Final = 30.0  # `config.patch` tarda unos 5 s en aplicarse
ERASE_TIMEOUT_S: Final = 120.0  # `agents.delete` espera hasta 15 s a lo que esté en marcha y mueve sus archivos
APPLY_TRIES: Final = 30  # segundos, como mucho, hasta que OpenClaw aplica lo guardado
_TRIES: Final = 4  # otro cambió la configuración a la vez: se relee y se repite

AGENT_CHANGED: Final = "agent_changed"  # alguien lo abrió en OpenClaw
WORKSPACE_CHANGED: Final = "workspace_changed"  # tiene otra carpeta: ya no se sabe si es el mismo
AGENT_MISSING: Final = "agent_missing"  # alguien lo quitó de OpenClaw
NOT_CLOSED: Final = "not_closed"  # guardado como se pidió, pero OpenClaw le ofrece algo más
CONFIG_REJECTED: Final = "config_rejected"
NO_MODEL: Final = "no_model"
UNSUPPORTED: Final = "unsupported"  # este OpenClaw no tiene agentes con nombre a los que sumar uno


class NameTaken(Exception):
    """OpenClaw ya tiene un agente con ese nombre: Fogar no lo adopta."""


class UnknownModel(Exception):
    """OpenClaw no usa ese modelo."""


class NoAdmin(Exception):
    """OpenClaw no deja a Fogar cambiar su configuración."""


class NotReady(Exception):
    """El agente no está ahora mismo como Fogar lo dejó: no se le cambia nada."""


class _Stop(Exception):
    """No se puede seguir sin una persona. `reason`: el código que verá."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Later(Exception):
    """Aún no: se reintenta solo."""


class _Config(NamedTuple):
    config: dict
    hash: str
    path: Any
    applied: bool


class AgentSetup:
    def __init__(self, openclaw: Any, on_change: Callable[[str | None], Awaitable[None]]) -> None:
        self._openclaw = openclaw
        # La persona cuyo agente pasó a estar listo o dejó de estarlo; None = uno común, a todos.
        self._on_change = on_change
        self._wake = asyncio.Event()
        self._writing = asyncio.Lock()  # una escritura de Fogar en OpenClaw cada vez
        self._close: set[str] = set()  # los que una persona pidió volver a cerrar

    # --- lo que piden las rutas ---

    def poke(self) -> None:
        self._wake.set()

    async def check_new(self, agent_id: str, model: str | None) -> bool:
        """`NameTaken` si OpenClaw ya lo tiene, `UnknownModel` si no usa ese modelo. False con OpenClaw
        caído: no se sabe y se mira al crearlo."""
        try:
            roster = await self._roster()
            models = closed_agents.models((await self._read()).config) if model is not None else []
        except (OrchestratorRequestError, _Later):
            return False
        if agent_id in roster:
            raise NameTaken
        if model is not None and model not in models:
            raise UnknownModel
        return True

    async def models(self) -> dict[str, Any]:
        config = (await self._read()).config
        return {"default": closed_agents.default_model(config), "models": closed_agents.models(config)}

    async def agents(self) -> tuple[dict, str | None, list[str]]:
        """La configuración de OpenClaw, su agente por defecto y todos los que tiene."""
        config = (await self._read()).config
        roster = await self._roster()
        return config, self._openclaw.gateway_info.default_agent_id, roster

    async def edit(self, row: PersonalAgentRecord, change: dict[str, str]) -> None:
        """Pone su nombre o su modelo en OpenClaw, sin parar a nadie. Vacío: solo mira que se le puede
        cambiar algo. `NotReady` si no es el nuestro o no está cerrado; `UnknownModel`."""
        if not self._admin():
            if self._openclaw.gateway_info is None:
                raise OrchestratorRequestError(ORCHESTRATOR_UNAVAILABLE_ERROR)
            raise NoAdmin
        async with self._writing:
            for _ in range(_TRIES):
                read = await self._read()
                entry = closed_agents.entries(read.config).get(row.agent_id)
                if entry is None or entry.get("workspace") != row.workspace or not _is_closed(read.config, row, entry):
                    raise NotReady
                now = {"name": entry.get("name"), "model": closed_agents.model_id(entry.get("model"))}
                if all(now[k] == v for k, v in change.items()):
                    return
                if "model" in change and change["model"] not in closed_agents.models(read.config):
                    raise UnknownModel
                try:
                    await self._patch(closed_agents.edit_patch(row.agent_id, change, read.hash))
                except OrchestratorRequestError as e:
                    if (await self._read()).hash == read.hash:
                        raise e
        raise OrchestratorRequestError(ORCHESTRATOR_ERROR)

    def close(self, agent_id: str) -> None:
        """Una persona pide volver a intentarlo: si está abierto, se cierra. Antes de quitar `reason`, o una
        pasada entre medias lo daría otra vez por abierto."""
        self._close.add(agent_id)

    async def erase(self, row: PersonalAgentRecord) -> bool:
        """Borra del todo uno eliminado, con su carpeta. True solo si OpenClaw confirma que no queda nada, o si
        en su sitio hay otro agente, que no se toca.
        Sin su entrada, `agents.delete` no sabría cuál es su carpeta y la dejaría: antes se vuelve a poner.
        `ERASING` se guarda antes de pedirlo: OpenClaw quita la entrada lo primero y no deja ponerla otra vez,
        pero repetirle la orden termina lo que falte, hasta que dice que no lo conoce."""
        if only_a_name(row):
            return True
        try:
            self._need_admin()
            async with self._writing:
                if row.reason != ERASING or not await self._is_gone(row):
                    await self._write(row)
                    for _ in range(APPLY_TRIES):  # si no, el siguiente intento es dentro de una hora
                        if (await self._read()).applied:
                            break
                        await asyncio.sleep(1)
                    else:
                        raise _Later("guardado, sin aplicar")
                    if row.reason != ERASING and not await asyncio.to_thread(_save_state, row, PENDING, ERASING):
                        raise _Later("ha cambiado")
                await audit_required(
                    system_actor(), Decision("allow", None, "manage", ERASED_ACTION),
                    resource_type="agent", resource_id=row.agent_id,
                )
                try:
                    gone = await self._openclaw.request(
                        "agents.delete", {"agentId": row.agent_id, "deleteFiles": True}, timeout=ERASE_TIMEOUT_S
                    )
                except OrchestratorRequestError as e:
                    if e.upstream_code == "INVALID_REQUEST" and await self._is_gone(row):
                        return True  # ya no lo conoce: se terminó en un intento anterior
                    raise
            if gone.get("ok") is not True or gone.get("failed") != []:
                raise _Later("OpenClaw no confirma que no quede nada")
        except _Stop as e:
            if e.reason == WORKSPACE_CHANGED:  # mirado ahora mismo: de OpenClaw no se toca nada
                logger.warning("agente %s: hay otro en su sitio; su carpeta se queda en el servidor", row.agent_id)
                return True
            if row.reason != ERASING:  # si no, se olvidaría que ya empezó
                await self._set(row, PENDING, e.reason)
            return False
        except (OrchestratorRequestError, AuditUnavailable, _Later) as e:
            logger.warning("agente eliminado %s: aún sin borrar (%s)", row.agent_id, describe_error(e))
            return False
        return True

    async def _is_gone(self, row: PersonalAgentRecord) -> bool:
        entries = closed_agents.entries((await self._read()).config)
        if not entries:
            raise _Later("configuración ilegible")
        return row.agent_id not in entries

    async def isolation(self) -> dict[str, Any]:
        """`applied`: OpenClaw ya usa lo que tiene guardado. `home`: si lo guardado aísla las conversaciones
        (`closed_agents.home_isolation`); lo que vale para el hogar lo decide `HomeIsolationGuard.set`."""
        read = await self._read()
        return {"settings": closed_agents.isolation(read.config), "applied": read.applied, "home": self._home(read)}

    async def isolate(self) -> dict[str, Any]:
        """Pone los tres ajustes. Quien llama ya lo confirmó y lo apuntó. Un error de OpenClaw puede ser
        «guardado, sin aplicar»: manda lo que se relee."""
        async with self._writing:
            for _ in range(_TRIES):
                read = await self._read()
                settings = closed_agents.isolation(read.config)
                if all(s["current"] == s["proposed"] for s in settings):
                    return {"settings": settings, "applied": read.applied, "home": self._home(read)}
                try:
                    await self._patch(closed_agents.isolation_patch(read.hash))
                except OrchestratorRequestError as e:
                    if (await self._read()).hash == read.hash:
                        raise e
        raise OrchestratorRequestError(ORCHESTRATOR_ERROR)

    # --- el trabajo de fondo ---

    async def run(self) -> None:
        while True:
            self._wake.clear()
            try:
                unfinished = await self.step()
            except Exception as e:  # noqa: BLE001 — frontera: un fallo no deja a nadie sin su agente para siempre
                logger.error("agentes propios: el repaso falló (%s)", describe_error(e))
                unfinished = True
            try:
                await asyncio.wait_for(self._wake.wait(), RETRY_S if unfinished else None)
            except TimeoutError:
                pass  # toca reintentar

    async def step(self) -> bool:
        """Una pasada por todos. True si alguno sigue a medias y hay que volver a probar."""
        unfinished = False
        for row in await asyncio.to_thread(_managed):
            try:
                if row.purge_at is not None:
                    if row.reason in (None, NO_ADMIN, REMOVING):
                        await self._remove(row)
                elif row.state == READY:
                    await self._watch(row)
                elif row.reason in (None, NO_ADMIN):
                    await self._finish(row)
            except _Stop as e:
                self._close.discard(row.agent_id)
                await self._set(row, PENDING, e.reason)
                unfinished |= e.reason == NO_ADMIN
            except (OrchestratorRequestError, AuditUnavailable, _Later) as e:
                # A `ready` one that cannot be read stays ready: not knowing is not a change.
                logger.info("agente propio %s: se reintenta (%s)", row.agent_id, describe_error(e))
                unfinished = True
        return unfinished

    async def _watch(self, row: PersonalAgentRecord) -> None:
        if not self._admin():
            return  # sin ese permiso OpenClaw puede recortar lo que enseña
        read = await self._read()
        entries = closed_agents.entries(read.config)
        if not entries:
            raise _Later("configuración ilegible")  # nunca es «lo han quitado»: OpenClaw siempre tiene alguno
        entry = entries.get(row.agent_id)
        if entry is None:
            raise _Stop(AGENT_MISSING)
        if entry.get("workspace") != row.workspace:
            raise _Stop(WORKSPACE_CHANGED)
        if not _is_closed(read.config, row, entry):
            raise _Stop(AGENT_CHANGED)

    def _need_admin(self) -> None:
        if not self._admin():
            if self._openclaw.gateway_info is None:
                raise _Later("sin conexión")
            raise _Stop(NO_ADMIN)

    async def _remove(self, row: PersonalAgentRecord) -> None:
        """Quita solo su entrada: deja de existir para OpenClaw, y al volver a ponerla con su carpeta
        recupera su memoria y sus conversaciones. `agents.delete` las vaciaría aunque guarde los archivos."""
        if only_a_name(row):  # nunca se creó
            await self._set(row, PENDING, REMOVED)
            return
        self._need_admin()
        async with self._writing:
            for _ in range(_TRIES):
                read = await self._read()
                entries = closed_agents.entries(read.config)
                if not entries:
                    raise _Later("configuración ilegible")
                entry = entries.get(row.agent_id)
                if entry is None:
                    break
                if entry.get("workspace") != row.workspace:
                    raise _Stop(WORKSPACE_CHANGED)
                # El modelo que tiene de verdad: al recuperarlo, el mismo.
                if not await asyncio.to_thread(_save_model, row, closed_agents.model_id(entry.get("model"))):
                    raise _Later("lo han recuperado")
                await self._change(row, closed_agents.remove_patch(row.agent_id, entry, read.hash), read)
            else:
                raise _Later("la configuración de OpenClaw no deja de cambiar")
        if not read.applied:
            raise _Later("guardado, sin aplicar")
        await self._roster()
        await self._set(row, PENDING, REMOVED)

    async def _finish(self, row: PersonalAgentRecord) -> None:
        self._need_admin()
        async with self._writing:
            await self._write(row)
        await self._verify(row)
        self._close.discard(row.agent_id)
        await self._set(row, READY, None)

    async def _write(self, row: PersonalAgentRecord) -> None:
        """Vuelve cuando la entrada guardada es la nuestra y está cerrada."""
        agent_id, groups = row.agent_id, groups_of(row)
        for _ in range(_TRIES):
            read = await self._read()
            entries = closed_agents.entries(read.config)
            workspace = row.workspace or closed_agents.workspace_for(read.path, agent_id)
            if not entries or workspace is None:
                raise _Stop(UNSUPPORTED)
            entry = entries.get(agent_id)
            if entry is None:
                if agent_id in await self._roster():
                    raise _Stop(WORKSPACE_CHANGED if row.ready_at else NAME_TAKEN)
                model = row.model or closed_agents.default_model(read.config)
                if model is None:
                    raise _Stop(NO_MODEL)
                name = await asyncio.to_thread(_start_write, row, workspace)
                if name is None:
                    raise _Later("ya no es de esa persona")
                row.workspace = workspace
                patch = closed_agents.create_patch(agent_id, name, workspace, model, groups, read.hash)
            elif row.workspace is None or entry.get("workspace") != row.workspace:
                # Una vez listo, lo de dentro es de su persona: nunca se da por ajeno.
                raise _Stop(WORKSPACE_CHANGED if row.ready_at else NAME_TAKEN)
            elif closed_agents.is_closed(entry, groups):
                return
            # Uno que ya estuvo listo solo vuelve aquí porque alguien lo pidió: cerrarlo otra vez, o
            # cambiar lo que puede usar. Vale también tras un reinicio, que olvida `_close`.
            elif row.ready_at or row.purge_at or agent_id in self._close:
                patch = closed_agents.close_patch(agent_id, entry, groups, read.hash)
            else:
                raise _Stop(AGENT_CHANGED)
            await self._change(row, patch, read)
        raise _Later("la configuración de OpenClaw no deja de cambiar")

    async def _change(self, row: PersonalAgentRecord, patch: dict[str, Any], read: _Config) -> None:
        """Apuntado antes de escribir. Puede haberse guardado aunque falle: manda lo que se relee en la
        vuelta siguiente."""
        await audit_required(
            system_actor(), Decision("allow", None, "manage", WRITTEN_ACTION),
            resource_type="agent", resource_id=row.agent_id,
        )
        try:
            await self._patch(patch)
        except OrchestratorRequestError as e:
            if e.upstream_code != "INVALID_REQUEST":
                raise
            if (await self._read()).hash == read.hash:
                raise _Stop(CONFIG_REJECTED) from None

    async def _verify(self, row: PersonalAgentRecord) -> None:
        """Lo que OpenClaw le ofrece de verdad, sin gastar un mensaje."""
        agent_id = row.agent_id
        read = await self._read()
        if not read.applied:
            raise _Later("guardado, sin aplicar")
        entry = closed_agents.entries(read.config).get(agent_id)
        if entry is None or not _is_closed(read.config, row, entry):
            raise _Stop(NOT_CLOSED)
        key = check_session_key(agent_id)
        await self._openclaw.request("sessions.create", {"agentId": agent_id, "key": key})
        offered = await self._openclaw.request("tools.effective", {"agentId": agent_id, "sessionKey": key})
        if not closed_agents.offers_only_allowed(offered, groups_of(row)):
            raise _Stop(NOT_CLOSED)
        # Sin esto, pedirlo por su nombre daría «no existe» hasta la próxima conexión.
        if agent_id not in await self._roster():
            raise _Later("aún no está en la lista de agentes")

    async def _set(self, row: PersonalAgentRecord, state: str, reason: str | None) -> None:
        if not await asyncio.to_thread(_save_state, row, state, reason):
            return
        logger.info("agente propio %s: %s%s", row.agent_id, state, f" ({reason})" if reason else "")
        await audit(
            system_actor(), Decision("allow", None, "manage", CHECKED_ACTION),
            resource_type="agent", resource_id=row.agent_id, outcome=reason or state,
        )
        if READY in (state, row.state):
            await self._on_change(row.user_id)

    # --- OpenClaw ---

    def _home(self, read: _Config) -> str:
        info = self._openclaw.gateway_info
        return closed_agents.home_isolation(read.config, info.scopes if info is not None else None)

    def _admin(self) -> bool:
        info = self._openclaw.gateway_info
        return info is not None and info.admin

    async def _read(self) -> _Config:
        payload = await self._openclaw.request("config.get", {})
        config, base = payload.get("config"), payload.get("hash")
        if not isinstance(config, dict) or not isinstance(base, str):
            raise OrchestratorRequestError(ORCHESTRATOR_ERROR)
        applied = payload.get("configRevisionHash") == payload.get("appliedConfigHash")
        return _Config(config, base, payload.get("path"), applied)

    async def _roster(self) -> list[str]:
        """La lista de ahora, que pasa a ser la de la conexión."""
        payload = await self._openclaw.request("agents.list", {})
        info = self._openclaw.gateway_info
        if info is None or not info.update_agents_from_list(payload):
            raise _Later("lista de agentes ilegible")
        return info.agents

    async def _patch(self, params: dict[str, Any]) -> None:
        await self._openclaw.request("config.patch", params, timeout=WRITE_TIMEOUT_S)


def _is_closed(config: dict, row: PersonalAgentRecord, entry: dict) -> bool:
    [place] = execution(config, [row.agent_id])
    return closed_agents.is_closed(entry, groups_of(row)) and (place["terminal"], place["files"]) == ("none", "none")


def system_actor() -> Actor:
    return Actor("system", "owner", None, None, None, frozenset(), "http", str(uuid4()))


def _managed() -> list[PersonalAgentRecord]:
    with Session(get_engine()) as session:
        rows = session.exec(
            select(PersonalAgentRecord)
            .where(or_(
                col(PersonalAgentRecord.user_id).is_not(None), col(PersonalAgentRecord.shared).is_(True),
                col(PersonalAgentRecord.purge_at).is_not(None),
            ))
            .order_by(col(PersonalAgentRecord.created_at))
        ).all()
        session.expunge_all()
        return list(rows)


def _start_write(row: PersonalAgentRecord, workspace: str) -> str | None:
    """Deja dicho que se va a escribir en OpenClaw, antes de hacerlo; el suyo (o el de su persona), o None
    si entre medias dejó de ser de quien era."""
    with Session(get_engine()) as session:
        done = session.exec(
            update(PersonalAgentRecord).where(*same(row)).values(workspace=workspace)
        ).rowcount
        user = session.get(UserRecord, row.user_id) if row.user_id is not None else None
        name = row.name or (user.display_name if user is not None else row.agent_id)
        session.commit()
        return name if done else None


def _save_model(row: PersonalAgentRecord, model: str | None) -> bool:
    with Session(get_engine()) as session:
        done = session.exec(
            update(PersonalAgentRecord).where(*same(row)).values(model=model or row.model)
        ).rowcount
        session.commit()
        return bool(done)


def _save_state(row: PersonalAgentRecord, state: str, reason: str | None) -> bool:
    if (state, reason) == (row.state, row.reason):
        return False
    values: dict[str, Any] = {"state": state, "reason": reason}
    if state == READY:
        values["ready_at"] = datetime.now(UTC)
    with Session(get_engine()) as session:
        done = session.exec(
            update(PersonalAgentRecord).where(*same(row)).values(**values)
        ).rowcount
        session.commit()
        return bool(done)


def same(row: PersonalAgentRecord) -> tuple[Any, ...]:
    """Sigue siendo de la misma persona y como se leyó: con otros grupos, lo comprobado ya no vale."""
    return (
        col(PersonalAgentRecord.agent_id) == row.agent_id,
        col(PersonalAgentRecord.user_id) == row.user_id,
        col(PersonalAgentRecord.state) == row.state,
        col(PersonalAgentRecord.tools) == row.tools,
        col(PersonalAgentRecord.purge_at) == row.purge_at,
    )
