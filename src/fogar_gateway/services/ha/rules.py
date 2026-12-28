"""Las reglas de la casa: qué no puede tocar cada persona. Puro y sin nada del gateway salvo el catálogo.

Solo recortan. `allow` es la excepción a una prohibición más amplia; nunca da lo que el rol no permite,
porque aquí solo se contesta «prohibido o no» y lo demás lo decide `authorize` como siempre.

- Si a la persona le encaja alguna regla suya, manda ella; si no, las de su rol.
- Gana la más concreta (`_RANK`); en un empate, prohibido.
- Lo que puede mover otras cosas sin que Fogar sepa cuáles (escenas, scripts, grupos y lo que el catálogo
  llama clasificable) queda prohibido a quien tenga alguna prohibición, salvo permiso para esa entidad.
- Una regla que no se entiende prohíbe todo.

shortcut: un grupo hecho fuera de Home Assistant (Hue) o una entidad que envuelve a otra (`template`,
`switch_as_x`) parecen un aparato normal; harían falta sus miembros, que HA no da en el registro."""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Final

from fogar_gateway.services.ha.actions import ActionSpec, classifiable

# Los campos que lleva cada objetivo, ni uno más; `registry_id` acompaña a `entity_id` si HA lo da.
TARGETS: Final[dict[str, frozenset[str]]] = {
    "entity": frozenset({"entity_id"}),
    "device": frozenset({"device_id"}),
    "area_domain": frozenset({"area_id", "domain"}),
    "area": frozenset({"area_id"}),
    "domain": frozenset({"domain"}),
    "all": frozenset(),
}
_RANK: Final = {"entity": 5, "device": 4, "area_domain": 3, "area": 2, "domain": 2, "all": 1}
_UNREADABLE: Final = 6  # por encima de todo: ningún permiso la salva
_AGGREGATES: Final = frozenset({"scene", "script", "group", "automation"})


@dataclass(frozen=True)
class Rule:
    target: str
    allow: bool = False
    entity_id: str | None = None
    registry_id: str | None = None  # el id interno de HA: no cambia al renombrar la entidad
    device_id: str | None = None
    area_id: str | None = None
    domain: str | None = None


@dataclass(frozen=True)
class HouseRules:
    """Las de quien actúa: las suyas y las de su rol."""

    own: tuple[Rule, ...] = ()
    role: tuple[Rule, ...] = ()
    speaks: bool = True  # puede hablar en una conversación del hogar (`house_rules`)

    @property
    def restricted(self) -> bool:
        """¿Tiene alguna prohibición que le aplique? Con un «permitir todo» suyo, las del rol no cuentan."""
        if any(_denies(r) for r in self.own):
            return True
        return not any(r.target == "all" for r in self.own) and any(_denies(r) for r in self.role)


# Para cuando no se pueden leer: nada.
DENY_ALL: Final = HouseRules(own=(Rule("all"),), speaks=False)


def house_rules(own: Collection[Rule], role: Collection[Rule], member: Collection[Rule]) -> HouseRules | None:
    """Las de una persona, con la marca de si habla por el hogar: allí el agente actúa con las del rol
    Miembro (`member`), así que quien tenga alguna prohibición de más no. En la duda, no habla."""
    if not own and not role:
        return None
    rules = HouseRules(tuple(own), tuple(role))
    denied, allowed = ({r for r in rules.role if _denies(r)}, {r for r in rules.role if not _denies(r)})
    speaks = not rules.restricted or (
        not any(_denies(r) for r in rules.own)
        and denied <= set(member)
        and {r for r in member if not _denies(r)} <= allowed
    )
    return HouseRules(rules.own, rules.role, speaks)


def forbidden(rules: HouseRules | None, spec: ActionSpec, entity: dict) -> bool:
    if rules is None:
        return False
    verdict = _verdict(rules.own, entity)
    if verdict is None:
        verdict = _verdict(rules.role, entity)
    if verdict is False:
        return True
    return rules.restricted and _moves_others(spec, entity) and not any(
        r.target == "entity" and r.allow and _matches(r, entity) for r in (*rules.own, *rules.role)
    )


def _verdict(rules: Collection[Rule], entity: dict) -> bool | None:
    """Lo que dice la más concreta de las que encajan (True, permitido); None si no encaja ninguna."""
    found = [(_RANK[r.target] if _readable(r) else _UNREADABLE, not _denies(r)) for r in rules if _matches(r, entity)]
    top = max((rank for rank, _ in found), default=None)
    return None if top is None else all(allowed for rank, allowed in found if rank == top)


def _readable(rule: Rule) -> bool:
    fields = frozenset(f for f in ("entity_id", "device_id", "area_id", "domain") if getattr(rule, f))
    return fields == TARGETS.get(rule.target) and (rule.registry_id is None or rule.target == "entity")


def _denies(rule: Rule) -> bool:
    return rule.allow is not True or not _readable(rule)


def _matches(rule: Rule, entity: dict) -> bool:
    if not _readable(rule) or rule.target == "all":
        return True
    if rule.target == "entity":
        same_id = rule.registry_id is not None and rule.registry_id == entity.get("registry_id")
        same_name = rule.entity_id == entity["entity_id"]
        if rule.allow:  # solo la entidad a la que se le dio
            return same_id or (same_name and rule.registry_id is None and entity.get("registry_id") is None)
        return same_id or same_name
    return all(getattr(rule, f) == entity.get(f) for f in TARGETS[rule.target])


def _moves_others(spec: ActionSpec, entity: dict) -> bool:
    return (
        entity["domain"] in _AGGREGATES or entity.get("platform") == "group" or classifiable(spec, entity)
    )
