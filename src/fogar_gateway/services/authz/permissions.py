"""Los permisos de un rol: los interruptores que se enseñan, cada uno con las acciones que da.

Un rol guarda ids de permiso, nunca de acción: una acción nueva entra en su permiso y le llega a los
roles que lo tengan. Toda acción del registro está en un permiso, en `BASE` (lo de cualquiera) o en
`registry.NEVER` (lo que ningún rol da): `tests/unit/test_permissions.py` lo exige.

Los roles de serie sin ajustar no pasan por aquí: `authorize` los decide por nivel."""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Final

from fogar_gateway.services.authz.engine import safe_authorize
from fogar_gateway.services.authz.model import Actor
from fogar_gateway.services.authz.registry import ACTIONS
from fogar_gateway.services.scopes import (
    ADMIN_ROLES,
    CONVERSATIONS_READ,
    CONVERSATIONS_WRITE,
    HOME_ADMIN,
    HOME_ANNOUNCE,
    HOME_CONTROL,
    HOME_READ,
    TOOLS_PROVIDE,
)


@dataclass(frozen=True)
class Permission:
    id: str
    group: str
    label: str
    hint: str
    actions: frozenset[str]
    requires: str | None = None  # sin ese otro, no sirve


def _p(id: str, group: str, label: str, hint: str, actions: str, requires: str | None = None) -> Permission:
    return Permission(id, group, label, hint, frozenset(actions.split()), requires)


_HOUSE, _CHAT, _PEOPLE, _FOGAR = "Casa", "Conversaciones", "Personas y aparatos", "Fogar"

PERMISSIONS: Final = (
    _p("house.view", _HOUSE, "Ver la casa", "Luces, sensores y aparatos", "ha.home.read"),
    _p("house.control", _HOUSE, "Controlar la casa", "Luces, persianas, tele, clima",
       "ha.entity.act", "house.view"),
    _p("house.open", _HOUSE, "Abrir puertas y desarmar la alarma",
       "También cerraduras y garaje, escenas y los aparatos sin clasificar. Ve además lo que no está compartido con los asistentes",
       "ha.entity.act.delicate", "house.control"),
    _p("house.announce", _HOUSE, "Hablar por los altavoces",
       "Lo que escriba suena en el aparato de la casa que elija",
       "announce.say home.devices.read", "house.view"),
    _p("chat", _CHAT, "Hablar con Fogar", "Con los agentes que tenga cada persona",
       "conversations.read conversations.write conversations.stream conversations.groups.read "
       "conversations.groups.create conversations.group.set conversations.delete events.read speech.dictation "
       "openai.models.read openai.chat.write links.preview approvals.read approvals.resolve "
       "self.vocabulary.read self.vocabulary.write tools.call.read tools.call.operate "
       "automations.read automations.write notices.read notices.write"),
    _p("chat.approve", _CHAT, "Aprobar acciones delicadas de un agente",
       "Las de la casa piden además poder abrir puertas",
       "approvals.resolve.sensitive tools.call.sensitive", "chat"),
    _p("chat.groups", _CHAT, "Renombrar y borrar grupos", "Afecta a las conversaciones de todos",
       "conversations.groups.rename conversations.groups.delete", "chat"),
    _p("chat.delete", _CHAT, "Eliminar conversaciones de la casa", "Para todos y sin vuelta atrás",
       "conversations.home.delete", "chat"),
    _p("people", _PEOPLE, "Añadir y cambiar personas", "Nunca a quien pueda más que quien lo hace",
       "home.users.list home.users.create home.users.update home.users.password.set "
       "home.users.agent.models home.users.agent.retry "
       "home.users.delete home.users.recover home.roles.read home.devices.read home.devices.personal.read"),
    _p("roles", _PEOPLE, "Crear y asignar roles", "Solo con permisos que ya tenga",
       "home.roles.read home.roles.write home.roles.assign", "people"),
    _p("agents", _PEOPLE, "Crear, cambiar y eliminar agentes",
       "Siempre sin terminal ni archivos del servidor. Eliminar uno se lleva los chats de todos con él",
       "home.agents.list home.agents.create home.agents.update home.agents.retry home.agents.delete "
       "home.agents.recover home.users.agent.create",
       "people"),
    _p("devices", _PEOPLE, "Emparejar y quitar aparatos", "",
       "home.users.list home.devices.read home.devices.personal.read home.devices.create "
       "home.devices.update home.devices.delete home.devices.rotate_key home.devices.profiles.read "
       "home.devices.profiles.link home.devices.profiles.delete home.devices.tools.set "
       "tools.families.read tools.families.assign pairing.open pairing.list pairing.read pairing.cancel"),
    _p("status", _FOGAR, "Ver el estado y las sesiones", "",
       "system.state.read system.services.read system.sessions.read system.access.read"),
    _p("audit", _FOGAR, "Ver el registro de cambios", "",
       "audit.read tools.calls.read ha.actions.read"),
    _p("settings", _FOGAR, "Cambiar ajustes y reiniciar", "",
       "system.state.read system.services.read system.config.read system.config.write system.restart "
       "system.orchestrator.reconnect system.orchestrator.plugin.read system.orchestrator.plugin.install "
       "system.orchestrator.isolation.read system.orchestrator.isolation.set "
       "home.update home.vocabulary.read home.vocabulary.write ha.policies.read ha.policies.set "
       "ha.policies.delete"),
)
BY_ID: Final = {p.id: p for p in PERMISSIONS}
ALL: Final = frozenset(BY_ID)
MEMBER_DEFAULT: Final = frozenset({"house.view", "house.control", "chat"})

# Lo de cualquiera que entra: su cuenta, el nombre del hogar y ofrecer las herramientas de su aparato.
BASE: Final = frozenset(
    ["self.me.read", "self.devices.list", "self.me.update", "self.password.set", "self.devices.retire", "self.logout", "home.read", "tools.catalog.put", "tools.result.post"]
)


def valid(permissions: Collection[str]) -> bool:
    """¿Existen todos y viene con cada uno el que necesita?"""
    return all(p in BY_ID and BY_ID[p].requires in (None, *permissions) for p in permissions)


def actions_of(permissions: Collection[str]) -> frozenset[str]:
    return BASE.union(*(BY_ID[p].actions for p in permissions if p in BY_ID))


def scopes_of(permissions: Collection[str]) -> frozenset[str]:
    """El tope de scopes de quien tiene estos permisos: abre el canal; la acción decide después."""
    out = {TOOLS_PROVIDE}
    if "chat" in permissions:
        out |= {CONVERSATIONS_READ, CONVERSATIONS_WRITE}
    if "house.view" in permissions:
        out.add(HOME_READ)
    if "house.control" in permissions:
        out.add(HOME_CONTROL)
    if "house.announce" in permissions:
        out |= {HOME_READ, HOME_ANNOUNCE}  # y la lista de aparatos donde suena
    if any(ACTIONS[a].level in ("sensitive", "manage") for a in actions_of(permissions)):
        out |= {HOME_READ, HOME_ADMIN}
    return frozenset(out)


def held(actor: Actor) -> frozenset[str]:
    """Los permisos de su rol, sin mirar los scopes de su aparato: lo que puede dar o tocar. Quien tiene
    alguna prohibición en la casa no da nada sobre ella: se la quitaría por medio de otro."""
    mine = of_role(actor)
    if actor.kind != "system" and actor.rules is not None and actor.rules.restricted:
        return mine - {"house.control", "house.open"}
    return mine


def of_role(actor: Actor) -> frozenset[str]:
    """Los de su rol, con o sin prohibiciones en la casa: lo que puede usar."""
    if actor.kind == "system":
        return ALL
    if actor.actions is None:
        return ALL if actor.kind == "person" and actor.role in ADMIN_ROLES else MEMBER_DEFAULT
    return frozenset(p.id for p in PERMISSIONS if p.actions <= actor.actions)


def usable(actor: Actor) -> list[str]:
    """Los que puede usar desde este aparato (`/auth/me`): los de su rol que sus scopes no cierran."""
    mine = of_role(actor)
    return [
        p.id for p in PERMISSIONS
        if p.id in mine
        and (scopes_of({p.id}) - {TOOLS_PROVIDE} <= actor.scopes or (
            # Un miembro ve la casa con `home:control`, sin `home:read`.
            p.id == "house.view" and HOME_CONTROL in actor.scopes))
        and all(safe_authorize(actor, ACTIONS[a]).effect != "deny" for a in p.actions)
    ]
