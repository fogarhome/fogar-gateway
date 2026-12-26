"""Crea en OpenClaw, ya cerrado, el agente propio de cada persona, comprueba que lo está y vigila que
siga así. También los tres ajustes de todo OpenClaw que separan a los agentes entre sí.

Un agente es `ready` solo comprobado. Nunca adopta uno ajeno ni vuelve a cerrar solo el que alguien
abrió: lo dice (`reason`) y espera a que una persona lo pida (`retry`)."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Final, NamedTuple
from uuid import uuid4

from sqlmodel import Session, col, select, update

from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import PersonalAgentRecord, UserRecord
from fogar_gateway.services.audit import AuditUnavailable, audit, audit_required
from fogar_gateway.services.authz import Actor, Decision
from fogar_gateway.services.openclaw import closed_agents
from fogar_gateway.services.openclaw.client import OrchestratorRequestError, check_session_key
from fogar_gateway.services.openclaw.execution import execution
from fogar_gateway.services.openclaw.failures import ORCHESTRATOR_ERROR
from fogar_gateway.services.personal_agents import NAME_TAKEN, NO_ADMIN, PENDING, READY
from fogar_gateway.services.reconnection import describe_error

logger = logging.getLogger(__name__)

# En la auditoría: nadie lo pide directamente, así que no se registra como acción (`automations.fired`).
WRITTEN_ACTION: Final = "home.agents.write"  # apuntado ANTES de escribir: sin fila no se escribe
CHECKED_ACTION: Final = "home.agents.state"
RETRY_S: Final = 20.0  # con alguno a medias (OpenClaw caído o arrancando)
WRITE_TIMEOUT_S: Final = 30.0  # `config.patch` tarda unos 5 s en aplicarse
_TRIES: Final = 4  # otro cambió la configuración a la vez: se relee y se repite

AGENT_CHANGED: Final = "agent_changed"  # alguien lo abrió en OpenClaw
AGENT_MISSING: Final = "agent_missing"  # alguien lo quitó de OpenClaw
NOT_CLOSED: Final = "not_closed"  # guardado como se pidió, pero OpenClaw le ofrece algo más
CONFIG_REJECTED: Final = "config_rejected"
NO_MODEL: Final = "no_model"
UNSUPPORTED: Final = "unsupported"  # este OpenClaw no tiene agentes con nombre a los que sumar uno


class NameTaken(Exception):
    """OpenClaw ya tiene un agente con ese nombre: Fogar no lo adopta."""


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
    def __init__(self, openclaw: Any, on_change: Callable[[str], Awaitable[None]]) -> None:
        self._openclaw = openclaw
        self._on_change = on_change  # la persona cuyo agente pasó a estar listo o dejó de estarlo
        self._wake = asyncio.Event()
        self._writing = asyncio.Lock()  # una escritura de Fogar en OpenClaw cada vez
        self._close: set[str] = set()  # los que una persona pidió volver a cerrar

    # --- lo que piden las rutas ---

    def poke(self) -> None:
        self._wake.set()

    async def check_free(self, agent_id: str) -> None:
        """`NameTaken` si OpenClaw ya lo tiene. Con OpenClaw caído no se sabe: se mira al crearlo."""
        try:
            roster = await self._roster()
        except (OrchestratorRequestError, _Later):
            return
        if agent_id in roster:
            raise NameTaken

    async def models(self) -> dict[str, Any]:
        config = (await self._read()).config
        return {"default": closed_agents.default_model(config), "models": closed_agents.models(config)}

    def retry(self, agent_id: str, *, close: bool) -> None:
        """La ruta ya quitó `reason`. `close`: además, si lo abrieron, se vuelve a cerrar."""
        if close:
            self._close.add(agent_id)
        self.poke()

    async def isolation(self) -> list[dict[str, Any]]:
        return closed_agents.isolation((await self._read()).config)

    async def isolate(self) -> list[dict[str, Any]]:
        """Pone los tres ajustes. Quien llama ya lo confirmó y lo apuntó. Un error de OpenClaw puede ser
        «guardado, sin aplicar»: manda lo que se relee."""
        async with self._writing:
            for _ in range(_TRIES):
                read = await self._read()
                settings = closed_agents.isolation(read.config)
                if all(s["current"] == s["proposed"] for s in settings):
                    return settings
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
        for row in await asyncio.to_thread(_owned):
            try:
                if row.state == READY:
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
        entry = closed_agents.entries(read.config).get(row.agent_id)
        if entry is None:
            raise _Stop(AGENT_MISSING)
        if not _is_closed(read.config, row.agent_id, entry):
            raise _Stop(AGENT_CHANGED)

    async def _finish(self, row: PersonalAgentRecord) -> None:
        if not self._admin():
            if self._openclaw.gateway_info is None:
                raise _Later("sin conexión")
            raise _Stop(NO_ADMIN)
        async with self._writing:
            await self._write(row)
        await self._verify(row.agent_id)
        self._close.discard(row.agent_id)
        await self._set(row, READY, None)

    async def _write(self, row: PersonalAgentRecord) -> None:
        """Vuelve cuando la entrada guardada es la nuestra y está cerrada."""
        agent_id, started = row.agent_id, row.write_started_at is not None
        for _ in range(_TRIES):
            read = await self._read()
            entries = closed_agents.entries(read.config)
            workspace = closed_agents.workspace_for(read.path, agent_id)
            if not entries or workspace is None:
                raise _Stop(UNSUPPORTED)
            entry = entries.get(agent_id)
            if entry is None:
                if agent_id in await self._roster():
                    raise _Stop(NAME_TAKEN)
                model = row.model or closed_agents.default_model(read.config)
                if model is None:
                    raise _Stop(NO_MODEL)
                name = await asyncio.to_thread(_start_write, row)
                if name is None:
                    raise _Later("ya no es de esa persona")
                started = True
                patch = closed_agents.create_patch(agent_id, name, workspace, model, read.hash)
            elif not started or entry.get("workspace") != workspace:
                raise _Stop(NAME_TAKEN)
            elif closed_agents.is_closed(entry):
                return
            elif agent_id in self._close:
                patch = closed_agents.close_patch(agent_id, entry, read.hash)
            else:
                raise _Stop(AGENT_CHANGED)
            await audit_required(
                _system(), Decision("allow", None, "manage", WRITTEN_ACTION),
                resource_type="agent", resource_id=agent_id,
            )
            try:
                await self._patch(patch)
            except OrchestratorRequestError as e:
                # Puede haberse guardado igual: manda lo que se relee en la vuelta siguiente.
                if e.upstream_code != "INVALID_REQUEST":
                    raise
                if (await self._read()).hash == read.hash:
                    raise _Stop(CONFIG_REJECTED) from None
        raise _Later("la configuración de OpenClaw no deja de cambiar")

    async def _verify(self, agent_id: str) -> None:
        """Lo que OpenClaw le ofrece de verdad, sin gastar un mensaje."""
        read = await self._read()
        if not read.applied:
            raise _Later("guardado, sin aplicar")
        entry = closed_agents.entries(read.config).get(agent_id)
        if entry is None or not _is_closed(read.config, agent_id, entry):
            raise _Stop(NOT_CLOSED)
        key = check_session_key(agent_id)
        await self._openclaw.request("sessions.create", {"agentId": agent_id, "key": key})
        offered = await self._openclaw.request("tools.effective", {"agentId": agent_id, "sessionKey": key})
        if not closed_agents.offers_only_allowed(offered):
            raise _Stop(NOT_CLOSED)
        # Sin esto, pedirlo por su nombre daría «no existe» hasta la próxima conexión.
        if agent_id not in await self._roster():
            raise _Later("aún no está en la lista de agentes")

    async def _set(self, row: PersonalAgentRecord, state: str, reason: str | None) -> None:
        if not await asyncio.to_thread(_save_state, row, state, reason):
            return
        logger.info("agente propio %s: %s%s", row.agent_id, state, f" ({reason})" if reason else "")
        await audit(
            _system(), Decision("allow", None, "manage", CHECKED_ACTION),
            resource_type="agent", resource_id=row.agent_id, outcome=reason or state,
        )
        if row.user_id is not None and READY in (state, row.state):
            await self._on_change(row.user_id)

    # --- OpenClaw ---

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


def _is_closed(config: dict, agent_id: str, entry: dict) -> bool:
    [row] = execution(config, [agent_id])
    return closed_agents.is_closed(entry) and (row["terminal"], row["files"]) == ("none", "none")


def _system() -> Actor:
    return Actor("system", "owner", None, None, None, frozenset(), "http", str(uuid4()))


def _owned() -> list[PersonalAgentRecord]:
    with Session(get_engine()) as session:
        rows = session.exec(
            select(PersonalAgentRecord).where(col(PersonalAgentRecord.user_id).is_not(None))
            .order_by(col(PersonalAgentRecord.created_at))
        ).all()
        session.expunge_all()
        return list(rows)


def _start_write(row: PersonalAgentRecord) -> str | None:
    """Deja dicho que se va a escribir en OpenClaw, antes de hacerlo; el nombre de su persona, o None si
    entre medias dejó de ser suyo."""
    with Session(get_engine()) as session:
        done = session.exec(
            update(PersonalAgentRecord).where(*_same(row)).values(write_started_at=datetime.now(UTC))
        ).rowcount
        user = session.get(UserRecord, row.user_id)
        session.commit()
        return user.display_name if done and user is not None else None


def _save_state(row: PersonalAgentRecord, state: str, reason: str | None) -> bool:
    if (state, reason) == (row.state, row.reason):
        return False
    with Session(get_engine()) as session:
        done = session.exec(
            update(PersonalAgentRecord).where(*_same(row)).values(state=state, reason=reason)
        ).rowcount
        session.commit()
        return bool(done)


def _same(row: PersonalAgentRecord) -> tuple[Any, ...]:
    """Sigue siendo de la misma persona y como se leyó."""
    return (
        col(PersonalAgentRecord.agent_id) == row.agent_id,
        col(PersonalAgentRecord.user_id) == row.user_id,
        col(PersonalAgentRecord.state) == row.state,
    )
