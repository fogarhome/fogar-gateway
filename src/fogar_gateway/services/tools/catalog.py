"""The catalog of tools (#480): the ones paired devices declare and the ones the gateway serves
itself. Pure, in memory.

No network and no database. `now` is always `time.monotonic()`, passed by the caller.
Never descriptions or arguments in logs: only ids and types.

A gateway tool (`GatewayTool`) is registered by the code that owns it (for `ha`, the Home Assistant
service) and runs in this process, never on a device. Its provider is a `GatewayProvider`, never a
`Client`, so no code path can mistake it for a device.
"""

import json
import logging
import re
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, ClassVar, Final, Literal

from jsonschema import Draft202012Validator

from fogar_gateway.models.schemas import Client
from fogar_gateway.services.authz import LEVELS, Actor, Level
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.reconnection import describe_error

logger = logging.getLogger(__name__)

MAX_TOOLS = 64
MAX_DESCRIPTION_BYTES = 2048
MAX_SCHEMA_BYTES = 16 * 1024
MAX_PROFILES = 32
MAX_ARGS_BYTES = 64 * 1024
DEFAULT_TIMEOUT_S = 20
MIN_TIMEOUT_S, MAX_TIMEOUT_S = 1, 60
GRACE_S = 5.0
_PROFILE_ID = re.compile(r"[a-z0-9:_-]{1,64}")
# Un nombre de herramienta que vale para logs y auditoría (lo que no encaja se apunta como `?`).
TOOL_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")

# Familias del hogar: solo un aparato del hogar las ofrece (un aparato personal que las declara no
# registra nada). Qué aparato del hogar la tiene lo elige un admin o, si nunca tuvo dueño, el primero
# que la declara; queda guardado (`tool_families`) y sobrevive a reinicios. La que pierde su dueño
# (retirado, o un admin la deja libre) queda vacante: nadie la toma hasta que un admin la asigne.
HOUSEHOLD_FAMILIES: Final = frozenset({"tv"})

# Families the gateway serves itself: a device never declares them, so it can never serve (or
# shadow) a gateway tool. `ha` is static so it holds even before or without registration; every
# family of `register_gateway_tool` is added to it (`ToolCatalog.reserved_families`).
RESERVED_FAMILIES: Final = frozenset({"ha", "reminders"})

# El suelo de nivel de cada herramienta conocida (ADR 2026-12-04 §2.6): el aparato no decide su
# propio nivel, el efectivo es `max(declarado, suelo)`. Una herramienta nueva de la tele se añade
# aquí con su nivel; sin entrada ni `level` queda en `sensitive` (ADR §2.6).
# Los suelos son una constante del código: un admin no los edita, solo activa o desactiva herramientas.
TOOL_FLOORS: Final[Mapping[str, Level]] = MappingProxyType({
    # Solo leen el estado de la tele.
    "tv_state": "read", "tv_events": "read", "tv_activity": "read", "tv_links": "read",
    # Ven o actúan sobre lo que haya en pantalla, también en sesiones de cuentas ya abiertas
    # (capturas, pulsar, pintar HTML propio).
    "tv_screenshot": "sensitive", "tv_show_html": "sensitive",
    "tv_click_at": "sensitive", "tv_click_text": "sensitive",
    # Teclear y abrir una URL: `operate` para que el agente pueda buscar y abrir páginas
    # (decisión de Sito, 2026-12-05). Riesgo aceptado: una inyección de prompt puede escribir en
    # una cuenta con la sesión abierta en la tele; capturas y clics siguen fuera del agente.
    "tv_type": "operate", "tv_open": "operate",
    # Da acceso de administración a la tele.
    "tv_admin_link": "manage",
    # El resto del mando (volumen, reproducir, apps, canales, avisos…): cotidiano y reversible.
    **dict.fromkeys((
        "tv_channel", "tv_close", "tv_idle", "tv_key", "tv_media", "tv_nav", "tv_netflix",
        "tv_open_app", "tv_power", "tv_present", "tv_source", "tv_spotify", "tv_toast",
        "tv_update", "tv_volume", "tv_youtube",
    ), "operate"),
})


class CatalogInvalid(Exception):
    def __init__(self, field: str, error: str) -> None:
        super().__init__(f"{field}: {error}")
        self.field = field
        self.error = error


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    confirm: bool
    timeout_s: int
    level: Level = "operate"  # the effective one (`effective_level`), never just what the device says
    enabled: bool = True  # False = an admin disabled it (set by `ToolCatalog`, not by the device)
    # True = the plugin asks the gateway before each call (`ToolCalls.check`) whether it needs an
    # approval. Only gateway tools can have it: a device never declares it (`_parse_tool`).
    check: bool = False


# --- tools the gateway serves itself --------------------------------------------------------

CheckDecision = Literal["allow", "approval", "deny"]
_CHECK_DECISIONS: Final = ("allow", "approval", "deny")
MAX_CHECK_TITLE = 80  # what the plugin shows; the plugin caps the same
MAX_CHECK_DESCRIPTION = 512
MAX_CHECK_REASON = 200


@dataclass(frozen=True)
class GatewayProvider:
    """The provider of a gateway tool: the gateway itself, for one tool family. Not a `Client`."""

    family: str
    id: ClassVar[str] = "gateway"  # what the call log and the audit trail record as the provider


Provider = Client | GatewayProvider


@dataclass(frozen=True)
class GatewayCall:
    """What a gateway tool handler receives (never the plugin's raw message)."""

    tool: str
    args: dict[str, Any]  # already validated against the tool's `input_schema`
    conversation: Conversation
    actor: Actor  # who speaks in the turn
    # Who approved this very call (a one-use grant, `Approvals.take_grant`); only tools with `check`
    # look for one. A handler that needed an approval and finds None must refuse (`not_approved`).
    approver: Actor | None
    tool_call_id: str | None
    checked: str | None = None  # the `CheckResult.subject` of this very call's check


@dataclass(frozen=True)
class CheckResult:
    """A check handler's answer: run it (`allow`), ask a person first (`approval`, with the text
    the approval shows) or refuse (`deny`, with a short reason)."""

    decision: CheckDecision
    title: str | None = None
    description: str | None = None
    reason: str | None = None
    # What the arguments pointed at when checked, for the handler to compare (`GatewayCall.checked`).
    # Never on the wire.
    subject: str | None = None

    def to_plugin(self) -> dict[str, str]:
        """The wire form, bounded: anything odd is a `deny` (fail closed)."""
        if self.decision not in _CHECK_DECISIONS:
            return {"decision": "deny", "reason": "invalid_check"}
        out: dict[str, str] = {"decision": self.decision}
        for key, value, cap in (
            ("title", self.title, MAX_CHECK_TITLE),
            ("description", self.description, MAX_CHECK_DESCRIPTION),
            ("reason", self.reason, MAX_CHECK_REASON),
        ):
            if isinstance(value, str) and value:
                out[key] = value[:cap]
        return out


GatewayHandler = Callable[[GatewayCall], Awaitable[object]]
GatewayCheck = Callable[[GatewayCall], Awaitable[CheckResult]]


@dataclass(frozen=True)
class GatewayTool:
    family: str
    spec: ToolSpec
    handler: GatewayHandler
    check: GatewayCheck | None
    available: Callable[[], bool]


@dataclass(frozen=True)
class DeviceProfile:
    id: str
    label: str


@dataclass(frozen=True)
class DeviceCatalog:
    family: str
    tools: tuple[ToolSpec, ...]
    profiles: tuple[DeviceProfile, ...]


def _compact_len(value: object) -> int:
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


# A device's schema is validated on the event loop for every call, with up to `MAX_ARGS_BYTES` of
# arguments: only keywords whose cost is linear and small are allowed (no `$ref`, no regex, no
# pairwise `uniqueItems`, no nested combinators), with caps on what each node checks. Anything else
# is `unsupported_keyword`. Gateway-made schemas (the `ha` family, reminders) are not checked here.
_ANNOTATIONS = frozenset({
    "description", "title", "default", "examples", "$schema", "$comment", "format", "deprecated",
    "readOnly", "writeOnly",
})
_SCALAR = frozenset({
    "type", "enum", "const", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties",
}) | _ANNOTATIONS
_KEYWORDS = _SCALAR | {
    "properties", "required", "additionalProperties", "items", "prefixItems", "anyOf",
    "propertyNames",
}
_CHILD = ("items", "additionalProperties")  # each matches any number of argument values
MAX_SCHEMA_DEPTH = 6
MAX_NODE_ITEMS = 32  # properties, required, enum and prefixItems of one node
MAX_ANY_OF = 4


def _scalar(value: object) -> bool:
    return value is None or isinstance(value, str | int | float | bool)


def _schema_ok(node: object, depth: int = 0, repeated: bool = False, leaf: bool = False) -> bool:
    """`repeated`: under `items`/`additionalProperties`, where a node checks many values; `leaf`:
    inside `anyOf` or `propertyNames`, where only `_SCALAR` keywords are allowed."""
    if isinstance(node, bool):
        return True
    if not isinstance(node, dict) or depth >= MAX_SCHEMA_DEPTH:
        return False
    if not node.keys() <= (_SCALAR if leaf else _KEYWORDS):
        return False
    lists = [node.get(k, []) for k in ("properties", "required", "enum", "prefixItems")]
    if any(not isinstance(v, dict | list) or len(v) > MAX_NODE_ITEMS for v in lists):
        return False
    if not all(_scalar(v) for v in node.get("enum", [])) or not _scalar(node.get("const")):
        return False
    subs = list(node["properties"].values()) if isinstance(node.get("properties"), dict) else []
    subs += node.get("prefixItems", [])
    if not all(_schema_ok(v, depth + 1, repeated) for v in subs):
        return False
    if not all(_schema_ok(node[k], depth + 1, True) for k in _CHILD if k in node):
        return False
    if "propertyNames" in node and not _schema_ok(node["propertyNames"], depth + 1, True, True):
        return False
    if "anyOf" in node:
        branches = node["anyOf"]
        if (
            repeated
            or not node.keys() <= _SCALAR | {"anyOf"}  # only beside a value's keywords (`nullable`)
            or not isinstance(branches, list)
            or not 1 <= len(branches) <= MAX_ANY_OF
        ):
            return False
        return all(_schema_ok(b, depth + 1, repeated, True) for b in branches)
    return True


def _check_schema(schema: object, field: str) -> dict[str, Any]:
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise CatalogInvalid(field, "not_object")
    try:
        size = _compact_len(schema)
    except (TypeError, ValueError, RecursionError):
        raise CatalogInvalid(field, "invalid_schema") from None
    if size > MAX_SCHEMA_BYTES:
        raise CatalogInvalid(field, "too_large")
    try:
        Draft202012Validator.check_schema(schema)
    except Exception:  # noqa: BLE001 — frontera: el esquema viene del aparato; cualquier fallo es «inválido»
        raise CatalogInvalid(field, "invalid_schema") from None
    if not _schema_ok(schema):
        raise CatalogInvalid(field, "unsupported_keyword")
    return schema


def effective_level(name: str, declared: object = None) -> Level:
    """`max(declarado, suelo del gateway)`. Sin `level` (o `null`: una tele 5.3) vale el suelo y,
    sin suelo (herramienta nueva), `sensitive`; un `level` que no es uno de los cuatro, `sensitive`.
    Nunca baja del suelo."""
    floor = TOOL_FLOORS.get(name)
    if declared is None:
        return floor or "sensitive"
    level: Level = declared if isinstance(declared, str) and declared in LEVELS else "sensitive"  # type: ignore[assignment]
    return level if floor is None else max(level, floor, key=LEVELS.index)


def _parse_tool(raw: object, i: int, names: frozenset[str]) -> ToolSpec:
    p = f"tools[{i}]"
    if not isinstance(raw, dict):
        raise CatalogInvalid(p, "invalid")
    name = raw.get("name")
    if not isinstance(name, str) or name not in names:
        raise CatalogInvalid(f"{p}.name", "unknown_tool")
    desc = raw.get("description")
    if not isinstance(desc, str):
        raise CatalogInvalid(f"{p}.description", "invalid")
    if len(desc.encode("utf-8")) > MAX_DESCRIPTION_BYTES:
        raise CatalogInvalid(f"{p}.description", "too_large")
    schema = _check_schema(raw.get("input_schema"), f"{p}.input_schema")
    confirm = raw.get("confirm", False)
    if not isinstance(confirm, bool):
        raise CatalogInvalid(f"{p}.confirm", "invalid")
    timeout = raw.get("timeout_s", DEFAULT_TIMEOUT_S)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, int)
        or not MIN_TIMEOUT_S <= timeout <= MAX_TIMEOUT_S
    ):
        raise CatalogInvalid(f"{p}.timeout_s", "out_of_range")
    return ToolSpec(name, desc, schema, confirm, timeout, effective_level(name, raw.get("level")))


def _parse_profile(raw: object, i: int) -> DeviceProfile:
    p = f"profiles[{i}]"
    if not isinstance(raw, dict):
        raise CatalogInvalid(p, "invalid")
    pid, label = raw.get("id"), raw.get("label")
    if not isinstance(pid, str) or not _PROFILE_ID.fullmatch(pid):
        raise CatalogInvalid(f"{p}.id", "invalid")
    if not isinstance(label, str) or not 1 <= len(label) <= 64:
        raise CatalogInvalid(f"{p}.label", "invalid")
    return DeviceProfile(pid, label)


def parse_catalog(
    body: dict[str, Any],
    known: Mapping[str, frozenset[str]],
    reserved: Collection[str] = RESERVED_FAMILIES,
) -> DeviceCatalog:
    family = body.get("family")
    if isinstance(family, str) and family in reserved:
        raise CatalogInvalid("family", "reserved")
    if not isinstance(family, str) or family not in known:
        raise CatalogInvalid("family", "unknown_tool")
    raw_tools = body.get("tools")
    if not isinstance(raw_tools, list):
        raise CatalogInvalid("tools", "invalid")
    if len(raw_tools) > MAX_TOOLS:
        raise CatalogInvalid("tools", "too_many")
    raw_profiles = body.get("profiles", [])
    if not isinstance(raw_profiles, list):
        raise CatalogInvalid("profiles", "invalid")
    if len(raw_profiles) > MAX_PROFILES:
        raise CatalogInvalid("profiles", "too_many")
    tools = tuple(_parse_tool(t, i, known[family]) for i, t in enumerate(raw_tools))
    seen_tools: set[str] = set()
    for i, t in enumerate(tools):
        if t.name in seen_tools:
            raise CatalogInvalid(f"tools[{i}].name", "duplicate")
        seen_tools.add(t.name)
    profiles = tuple(_parse_profile(p, i) for i, p in enumerate(raw_profiles))
    seen_profiles: set[str] = set()
    for i, pr in enumerate(profiles):
        if pr.id in seen_profiles:
            raise CatalogInvalid(f"profiles[{i}].id", "duplicate")
        seen_profiles.add(pr.id)
    return DeviceCatalog(family, tools, profiles)


def validate_args(schema: dict[str, Any], args: object) -> bool:
    """True si `args` cumple `schema`. Nunca lanza: lo dudoso es False."""
    if not isinstance(args, dict):
        return False
    try:
        if _compact_len(args) > MAX_ARGS_BYTES:
            return False
        return Draft202012Validator(schema).is_valid(args)
    except Exception:  # noqa: BLE001 — frontera: args y esquema vienen de fuera; recursión o lo que sea = no válido
        return False


@dataclass
class _Entry:
    client: Client
    catalog: DeviceCatalog
    gone_at: float | None = None  # None = conectado


class ToolCatalog:
    def __init__(self) -> None:
        self._entries: dict[str, _Entry] = {}
        # Espejo en memoria de lo que guarda la BD (`services/tools/store.py`), cargado al arrancar
        # (`load`) y al día en el event loop: quién tiene cada familia del hogar y qué herramientas
        # desactivó un admin en cada aparato. Quien cambia la BD llama al método que le toca.
        # `_owners`: familia → aparato; None = vacante; sin clave = nunca tuvo dueño.
        # shortcut: la clave es solo `family` porque hoy hay un hogar (`DEFAULT_HOME_ID`) y la BD
        # ya la guarda por (`home_id`, `family`); con multihogar, la clave pasa a ser (hogar,
        # familia) aquí, en `load_settings`, `refusal`/`put` (el hogar del `client`) y `assign`.
        self._owners: dict[str, str | None] = {}
        self._disabled: dict[str, frozenset[str]] = {}
        self._gateway: dict[str, GatewayTool] = {}
        self.on_change: Callable[[], None] | None = None

    def register_gateway_tool(
        self,
        family: str,
        spec: ToolSpec,
        handler: GatewayHandler,
        *,
        check: GatewayCheck | None = None,
        available: Callable[[], bool] = lambda: True,
    ) -> None:
        """The gateway serves `spec` itself, in `family`: `handler` runs in this process, never on a
        device. `check` makes it a tool the plugin asks about before each call. `available` says
        whether it is on offer right now (for `ha`: the Home Assistant copy is ready); when it
        changes, the owner calls `notify_changed()` so the plugin hears. The tool's `level` is the
        owner's to set (the agent ceiling still applies to it). The name must be new and also
        shadows a device tool of the same name for good, available or not. A tool with `check`
        is `read` or `operate` only: its approval is the handler's business, and a `sensitive` or
        `manage` act must go through the grant flow instead. `family` becomes reserved: no device
        can declare it."""
        if not TOOL_NAME.fullmatch(spec.name) or spec.name in self._gateway:
            raise ValueError("invalid or duplicate gateway tool name")
        if check is not None and spec.level not in ("read", "operate"):
            raise ValueError("a gateway tool with check must be read or operate")
        self._gateway[spec.name] = GatewayTool(
            family, replace(spec, check=check is not None), handler, check, available
        )
        self._changed()

    def reserved_families(self) -> frozenset[str]:
        """The families only the gateway serves: the static ones plus every registered tool's."""
        return RESERVED_FAMILIES | {t.family for t in self._gateway.values()}

    def notify_changed(self) -> None:
        """The owner of a gateway tool says its availability changed: the plugin gets a new catalog."""
        self._changed()

    def gateway_tool(self, name: str) -> GatewayTool | None:
        """The gateway tool `name` if it is on offer right now; None if unknown or unavailable."""
        tool = self._gateway.get(name)
        return tool if tool is not None and self._available(tool) else None

    @staticmethod
    def _available(tool: GatewayTool) -> bool:
        try:
            return bool(tool.available())
        except Exception as e:  # noqa: BLE001 — boundary: someone else's callback; unsure = not on offer
            logger.warning("gateway tool availability failed (%s)", type(e).__name__)
            return False

    def load(self, owners: Mapping[str, str | None], disabled: Mapping[str, Iterable[str]]) -> None:
        self._owners = dict(owners)
        self._disabled = {cid: frozenset(tools) for cid, tools in disabled.items() if tools}
        self._changed()

    def owner_of(self, family: str) -> str | None:
        return self._owners.get(family)

    def owners(self) -> dict[str, str | None]:
        return dict(self._owners)

    def note_owner(self, family: str, client_id: str | None) -> None:
        """La única vía del «primero que la declara»: `client_id` es lo que la BD tiene tras
        `claim_family` (re-leído, no supuesto). Si entre medias un admin la asignó o la dejó
        vacante (`assign`, `release`) en memoria, eso es más nuevo y se queda."""
        self._owners.setdefault(family, client_id)

    def assign(self, family: str, client_id: str | None) -> None:
        """Un admin da la familia a `client_id` (None = vacante: nadie la toma hasta que un admin la
        asigne). El catálogo de otro aparato con esa familia deja de servir al momento."""
        self._owners[family] = client_id
        for cid in [
            c for c, e in self._entries.items() if e.catalog.family == family and c != client_id
        ]:
            del self._entries[cid]
        self._changed()

    def release(self, client_id: str) -> None:
        """Retirado: fuera su catálogo y sus herramientas desactivadas; sus familias del hogar
        quedan vacantes."""
        self._owners = {f: None if c == client_id else c for f, c in self._owners.items()}
        self._disabled.pop(client_id, None)
        self.drop(client_id)

    def set_enabled(self, client_id: str, tool: str, enabled: bool) -> None:
        off = self._disabled.get(client_id, frozenset())
        off = off - {tool} if enabled else off | {tool}
        if off:
            self._disabled[client_id] = off
        else:
            self._disabled.pop(client_id, None)
        if client_id in self._entries:
            self._changed()

    def _view(self, client_id: str, spec: ToolSpec) -> ToolSpec:
        """La herramienta como la ve el resto: con `enabled=False` si un admin la desactivó."""
        return replace(spec, enabled=False) if spec.name in self._disabled.get(client_id, ()) else spec

    def _changed(self) -> None:
        cb = self.on_change
        if cb is None:
            return
        try:
            cb()
        except Exception as e:  # noqa: BLE001 — frontera: un callback ajeno no rompe el catálogo
            logger.warning("tool catalog on_change failed: %s", describe_error(e))

    def _live(self, e: _Entry, now: float) -> bool | None:
        """True conectado, False en la gracia, None caducado."""
        if e.gone_at is None:
            return True
        return False if now - e.gone_at <= GRACE_S else None

    def refusal(self, client: Client, family: str, now: float) -> str | None:
        """Por qué `client` no puede ofrecer `family` (el aviso del 200), o None. Una familia del
        hogar no la ofrece un aparato personal, y solo la ofrece su dueño (el que asignó un admin o
        el primero que la declaró), esté conectado o no: la tele apagada una noche no la pierde.
        Vacante, no la ofrece nadie. Otra familia no se la lleva nadie a quien la tiene viva
        (conectado o en la gracia)."""
        if family in self.reserved_families():
            return "family_not_allowed"  # defence in depth: `parse_catalog` already refuses it
        if family in HOUSEHOLD_FAMILIES:
            if client.user_id is not None:
                return "family_not_allowed"
            owned = family in self._owners and self._owners[family] != client.id
            return "family_in_use" if owned else None
        for cid, e in self._entries.items():
            if cid != client.id and e.catalog.family == family and self._live(e, now) is not None:
                return "family_in_use"
        return None

    def put(self, client: Client, catalog: DeviceCatalog, now: float) -> list[str]:
        for cid in [c for c, e in self._entries.items() if self._live(e, now) is None]:
            del self._entries[cid]
        warning = self.refusal(client, catalog.family, now)
        if catalog.family in HOUSEHOLD_FAMILIES and self._owners.get(catalog.family) != client.id:
            # Solo la registra su dueño guardado (`note_owner`/`assign`/`load`), nunca por llegar.
            warning = warning or "family_in_use"
        if warning is not None:
            # Solo familia e id de aparato: nunca herramientas, argumentos ni datos.
            logger.warning(
                "tool catalog: family=%s refused (%s) to client_id=%s",
                catalog.family, warning, client.id,
            )
            return [warning]
        self._entries[client.id] = _Entry(client, catalog)
        self._changed()
        return []

    def disconnected(self, client_id: str, now: float) -> None:
        e = self._entries.get(client_id)
        if e is not None:
            e.gone_at = now
            self._changed()

    def drop(self, client_id: str) -> None:
        if self._entries.pop(client_id, None) is not None:
            self._changed()

    def provider_of(self, tool: str, now: float) -> tuple[Provider, ToolSpec, bool] | None:
        """Who serves `tool` right now: (provider, spec, connected). A gateway tool comes first and
        is always connected; a device's is `connected=False` while it is in its reconnection grace."""
        gw = self.gateway_tool(tool)
        if gw is not None:
            return GatewayProvider(gw.family), gw.spec, True
        if tool in self._gateway:
            return None  # registered but unavailable: never falls through to a device
        for e in self._entries.values():
            live = self._live(e, now)
            if live is None:
                continue
            for spec in e.catalog.tools:
                if spec.name == tool:
                    return e.client, self._view(e.client.id, spec), live
        return None

    def catalog_of(self, client_id: str, now: float | None = None) -> DeviceCatalog | None:
        """Su catálogo (con lo que desactivó un admin); con `now`, pasada la gracia ya no cuenta."""
        e = self._entries.get(client_id)
        if e is None or (now is not None and self._live(e, now) is None):
            return None
        return replace(e.catalog, tools=tuple(self._view(client_id, s) for s in e.catalog.tools))

    def device_count(self, now: float) -> int:
        """Aparatos con catálogo (conectados o en la gracia)."""
        return sum(1 for e in self._entries.values() if self._live(e, now) is not None)

    def snapshot(self, now: float) -> list[tuple[Provider, ToolSpec, bool]]:
        out: list[tuple[Provider, ToolSpec, bool]] = [
            (GatewayProvider(t.family), t.spec, True)
            for t in self._gateway.values() if self._available(t)
        ]
        for e in self._entries.values():
            live = self._live(e, now)
            if live is None:
                continue
            out.extend(
                (e.client, self._view(e.client.id, spec), live)
                for spec in e.catalog.tools if spec.name not in self._gateway
            )
        return out
