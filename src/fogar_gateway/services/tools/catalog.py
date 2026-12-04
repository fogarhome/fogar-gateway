"""El catálogo de herramientas que declaran los aparatos (#480): puro, en memoria.

Sin red ni base de datos. `now` es siempre `time.monotonic()`, lo pasa quien llama.
Nada de descripciones ni argumentos a los logs: solo ids y tipos.
"""

import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator

from fogar_gateway.models.schemas import Client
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


_REF_KEYS = ("$ref", "$dynamicRef")
_NAME_MAPS = ("properties", "patternProperties", "$defs", "definitions")


def _has_remote_ref(node: object) -> bool:
    """True si algún `$ref`/`$dynamicRef` (palabra clave, no nombre de propiedad) no es local."""
    if isinstance(node, dict):
        for key in _REF_KEYS:
            ref = node.get(key)
            if ref is not None and not (isinstance(ref, str) and ref.startswith("#")):
                return True
        for k, v in node.items():
            if k in _NAME_MAPS and isinstance(v, dict):
                # las claves de estos mapas son nombres; sus valores sí son esquemas
                if any(_has_remote_ref(sub) for sub in v.values()):
                    return True
            elif _has_remote_ref(v):
                return True
        return False
    if isinstance(node, list):
        return any(_has_remote_ref(v) for v in node)
    return False


def _check_schema(schema: object, field: str) -> dict[str, Any]:
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise CatalogInvalid(field, "not_object")
    try:
        size = _compact_len(schema)
    except (TypeError, ValueError, RecursionError):
        raise CatalogInvalid(field, "invalid_schema") from None
    if size > MAX_SCHEMA_BYTES:
        raise CatalogInvalid(field, "too_large")
    if _has_remote_ref(schema):
        raise CatalogInvalid(field, "remote_ref")
    try:
        Draft202012Validator.check_schema(schema)
    except Exception:  # noqa: BLE001 — frontera: el esquema viene del aparato; cualquier fallo es «inválido»
        raise CatalogInvalid(field, "invalid_schema") from None
    return schema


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
    return ToolSpec(name, desc, schema, confirm, timeout)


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


def parse_catalog(body: dict[str, Any], known: Mapping[str, frozenset[str]]) -> DeviceCatalog:
    family = body.get("family")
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
        self.on_change: Callable[[], None] | None = None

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

    def put(self, client: Client, catalog: DeviceCatalog, now: float) -> list[str]:
        for cid in [c for c, e in self._entries.items() if self._live(e, now) is None]:
            del self._entries[cid]
        warnings: list[str] = []
        displaced = [
            c
            for c, e in self._entries.items()
            if c != client.id and e.catalog.family == catalog.family
        ]
        if displaced:
            warnings.append("family_taken_over")
            # Solo familia e ids de aparato: nunca herramientas, argumentos ni datos.
            logger.warning(
                "tool catalog: family=%s taken over by client_id=%s from client_id=%s",
                catalog.family, client.id, ",".join(displaced),
            )
        for cid in displaced:
            del self._entries[cid]
        self._entries[client.id] = _Entry(client, catalog)
        self._changed()
        return warnings

    def disconnected(self, client_id: str, now: float) -> None:
        e = self._entries.get(client_id)
        if e is not None:
            e.gone_at = now
            self._changed()

    def drop(self, client_id: str) -> None:
        if self._entries.pop(client_id, None) is not None:
            self._changed()

    def provider_of(self, tool: str, now: float) -> tuple[Client, ToolSpec, bool] | None:
        for e in self._entries.values():
            live = self._live(e, now)
            if live is None:
                continue
            for spec in e.catalog.tools:
                if spec.name == tool:
                    return e.client, spec, live
        return None

    def catalog_of(self, client_id: str, now: float | None = None) -> DeviceCatalog | None:
        """Su catálogo; con `now`, un aparato pasada la gracia ya no cuenta."""
        e = self._entries.get(client_id)
        if e is None or (now is not None and self._live(e, now) is None):
            return None
        return e.catalog

    def device_count(self, now: float) -> int:
        """Aparatos con catálogo (conectados o en la gracia)."""
        return sum(1 for e in self._entries.values() if self._live(e, now) is not None)

    def snapshot(self, now: float) -> list[tuple[Client, ToolSpec, bool]]:
        out: list[tuple[Client, ToolSpec, bool]] = []
        for e in self._entries.values():
            live = self._live(e, now)
            if live is None:
                continue
            out.extend((e.client, spec, live) for spec in e.catalog.tools)
        return out
