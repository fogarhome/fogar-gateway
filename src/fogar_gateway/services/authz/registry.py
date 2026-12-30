"""El registro de acciones: id estable y nivel (ADR §2.5). Una acción nueva se registra aquí;
las que ya existen no cambian de id. `authorize` recibe la `Action` ya resuelta, así que
`system` + `manage` no depende de este registro."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from fogar_gateway.services.authz.model import LEVELS, Action

_ALL: Final = (
    # Home Assistant: `delicate` del catálogo (`services/ha/actions.py`) es `sensitive`.
    Action("ha.entity.act", "operate"),
    Action("ha.entity.act.delicate", "sensitive"),
    # Lecturas sensibles (§2.4): admin/owner las ven sin confirmar y queda su rastro.
    Action("home.users.list", "sensitive", read_only=True),
    Action("home.devices.personal.read", "sensitive", read_only=True),
    Action("system.sessions.read", "sensitive", read_only=True),
    Action("system.access.read", "sensitive", read_only=True),
    # Todo uso de la `X-Admin-Token` (§2.7). Es `manage` (retención de 180 días en la auditoría)
    # aunque sea una lectura: la puerta de recuperación es lo que más importa poder reconstruir.
    Action("system.admin_token.use", "manage"),
    # Herramientas de los aparatos (§2.6): una acción por nivel; el nivel efectivo de la
    # herramienta (`services/tools/catalog.py`) elige cuál. Son actos, no lecturas.
    Action("tools.call.read", "read"),
    Action("tools.call.operate", "operate"),
    Action("tools.call.sensitive", "sensitive"),
    Action("tools.call.manage", "manage"),
    # Rutas y canales. `read`/`operate`: el scope del canal ya abrió la puerta y nadie queda
    # fuera por rol; la acción declara el punto de entrada y lo deja en el inventario.
    Action("system.state.read", "read"),
    Action("system.services.read", "read"),
    Action("home.read", "read"),
    Action("home.devices.read", "read"),
    Action("conversations.read", "read"),
    Action("conversations.groups.read", "read"),  # el catálogo de grupos de OpenClaw
    Action("events.read", "read"),
    Action("ha.home.read", "read"),
    Action("openai.models.read", "read"),
    Action("links.preview", "read"),  # la tarjeta de un enlace del chat (`/links/preview`)
    # Approvals in the chat (piece 2): view and answer them. Answering belongs to the person in
    # the conversation (`operate`); a high-risk one needs admin or owner (`sensitive`: the
    # "Approve" click is their confirmation). The route records each answer with its outcome.
    Action("approvals.read", "read"),
    Action("approvals.resolve", "operate"),
    Action("approvals.resolve.sensitive", "sensitive"),
    # Temporizadores, recordatorios y sus avisos: cada uno, los del hogar y los suyos.
    Action("automations.read", "read"),
    Action("notices.read", "read"),
    Action("automations.write", "operate"),
    Action("notices.write", "operate"),
    Action("conversations.write", "operate"),
    Action("conversations.stream", "operate"),
    # Grupos (`category` de OpenClaw): crear un nombre y mover una conversación que se ve.
    Action("conversations.groups.create", "operate"),
    Action("conversations.group.set", "operate"),
    # Eliminar una suya; la de la casa es `conversations.home.delete`.
    Action("conversations.delete", "operate"),
    Action("speech.dictation", "operate"),
    Action("ha.bridge.connect", "operate"),
    Action("announce.say", "operate"),  # la ruta apunta su fila, con el resultado
    Action("tools.catalog.put", "operate"),
    Action("tools.result.post", "operate"),
    Action("openai.chat.write", "operate"),
    # Emitir una credencial: `/pair` y el inicio de sesión son públicos (sin `require`), pero cada
    # uno apunta su fila con esta acción (el fallo, sin lo que se teclee).
    Action("pairing.redeem", "manage"),
    # One deny row per open code that failed attempts at `/pair` burned (#340): the admin did not cancel it.
    Action("pairing.burn", "manage"),
    Action("auth.login", "manage"),
    # Acciones propias (`/auth`, ADR §2.8): las que cambian algo apuntan su fila al ejecutarse.
    # Una lectura (`read`) no deja fila.
    Action("self.me.read", "read"),
    Action("self.devices.list", "read"),
    Action("self.me.update", "operate"),
    Action("self.password.set", "operate"),
    Action("self.devices.retire", "operate"),
    Action("self.logout", "operate"),
    # The person's own speech vocabulary (`/me/vocabulary`): a write leaves a row (ids only).
    Action("self.vocabulary.read", "read"),
    Action("self.vocabulary.write", "operate"),
    # Administración: `manage` (home:admin en el aparato y rol admin/owner, o la máquina).
    Action("audit.read", "manage", read_only=True),
    Action("system.orchestrator.reconnect", "manage"),
    # The gateway's own config.env (voice settings from the dashboard) and a restart asked of its
    # supervisor. `home:admin` on the device + admin/owner role, or the machine. Reading the config
    # is `manage` too: it shows the shape of the setup (addresses, which secrets are set).
    Action("system.config.read", "manage", read_only=True),
    Action("system.config.write", "manage"),
    Action("system.restart", "manage"),
    # El plugin Fogar de OpenClaw: ver sus versiones (y «comprobar ahora») e instalar una oficial.
    Action("system.orchestrator.plugin.read", "manage", read_only=True),
    Action("system.orchestrator.plugin.install", "manage"),
    # Los tres ajustes de todo OpenClaw que separan a los agentes entre sí.
    Action("system.orchestrator.isolation.read", "manage", read_only=True),
    Action("system.orchestrator.isolation.set", "manage"),
    Action("home.update", "manage"),
    # Renombrar o borrar un grupo reescribe todas sus sesiones en OpenClaw, también las
    # privadas de otros y las que no son de Fogar: solo admin/owner con `home:admin`.
    Action("conversations.groups.rename", "manage"),
    Action("conversations.groups.delete", "manage"),
    Action("conversations.home.delete", "manage"),
    Action("home.users.create", "manage"),
    Action("home.users.update", "manage"),
    Action("home.users.password.set", "manage"),
    # El agente propio de una persona: con qué modelos puede ir y volver a intentarlo (o a cerrarlo).
    Action("home.users.agent.models", "manage", read_only=True),
    Action("home.users.agent.retry", "manage"),
    Action("home.users.agent.create", "manage"),  # a quien ya existe
    # Los agentes de OpenClaw: verlos todos; crear uno común y cambiar los que creó Fogar.
    Action("home.agents.list", "manage", read_only=True),
    Action("home.agents.create", "manage"),
    Action("home.agents.update", "manage"),
    Action("home.agents.retry", "manage"),
    Action("home.agents.delete", "manage"),
    Action("home.agents.recover", "manage"),
    Action("home.users.delete", "manage"),
    Action("home.users.recover", "manage"),
    # Roles propios y ajustes de los de serie; asignar uno es `home.roles.assign`.
    Action("home.roles.read", "manage", read_only=True),
    Action("home.roles.write", "manage"),
    Action("home.roles.assign", "manage"),
    Action("home.devices.create", "manage"),
    Action("home.devices.update", "manage"),
    Action("home.devices.delete", "manage"),
    Action("home.devices.rotate_key", "manage"),
    Action("home.devices.profiles.read", "manage", read_only=True),
    Action("home.devices.profiles.link", "manage"),
    Action("home.devices.profiles.delete", "manage"),
    Action("home.devices.tools.set", "manage"),
    Action("tools.families.read", "manage", read_only=True),
    Action("tools.families.assign", "manage"),
    Action("pairing.open", "manage"),
    Action("pairing.list", "manage", read_only=True),
    Action("pairing.read", "manage", read_only=True),
    Action("pairing.cancel", "manage"),
    Action("ha.policies.read", "manage", read_only=True),
    Action("ha.policies.set", "manage"),
    Action("ha.policies.delete", "manage"),
    Action("ha.actions.read", "manage", read_only=True),
    Action("tools.calls.read", "manage", read_only=True),
    # The household's speech vocabulary (`/homes/{id}/vocabulary`): the row of a write goes in its
    # transaction (ids only, never a text).
    Action("home.vocabulary.read", "manage", read_only=True),
    Action("home.vocabulary.write", "manage"),
)
ACTIONS: Final[Mapping[str, Action]] = MappingProxyType({a.id: a for a in _ALL})

# Ningún rol propio las da: solo se apuntan en la auditoría, las cierra un scope que una persona no
# tiene o nadie las usa. Tampoco cuentan para los niveles de `/auth/me`.
NEVER: Final = frozenset(
    ["system.admin_token.use", "auth.login", "pairing.redeem", "pairing.burn", "ha.bridge.connect", "tools.call.manage"]
)

# Fijan o devuelven una credencial (una contraseña, la llave de un aparato): sobre la de otra persona,
# solo la máquina (`authorize`, deny `others_credential`); una contraseña, ni la propia (se cambia con
# la actual, `self.password.set`). `tests/unit/test_credential_actions.py`
# vigila que no aparezca otra sin estar aquí.
CREDENTIAL: Final = frozenset(["home.users.password.set", "home.devices.rotate_key"])

HA_HOME_READ: Final = ACTIONS["ha.home.read"]
HA_ENTITY_ACT: Final = ACTIONS["ha.entity.act"]
HA_ENTITY_ACT_DELICATE: Final = ACTIONS["ha.entity.act.delicate"]
HOME_USERS_LIST: Final = ACTIONS["home.users.list"]
HOME_DEVICES_PERSONAL_READ: Final = ACTIONS["home.devices.personal.read"]
SYSTEM_SESSIONS_READ: Final = ACTIONS["system.sessions.read"]
SYSTEM_ACCESS_READ: Final = ACTIONS["system.access.read"]
ADMIN_TOKEN_USE: Final = ACTIONS["system.admin_token.use"]
TOOLS_CALL: Final[Mapping[str, Action]] = MappingProxyType(
    {level: ACTIONS[f"tools.call.{level}"] for level in LEVELS}
)
