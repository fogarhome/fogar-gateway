"""Catálogo cerrado de acciones sobre Home Assistant (#464, I3): funciones puras.

Lo que no está en `CATALOG` no existe para Fogar: ni otro servicio, ni otro parámetro, ni
un `code` de alarma o cerradura. Cada acción es un servicio de HA con el mismo nombre, los
parámetros que admite y su nivel (`everyday` o `delicate`); `resolve` comprueba además lo
que la entidad soporta (`supported_features`, modos de color, rangos) para que nunca lo
decida HA. Ampliar el catálogo es un cambio deliberado, con su test (como
`model.ALLOWED_ATTRIBUTES`, de donde salen los atributos que aquí se leen).

Las entidades llegan con la forma pública de `model.build_entity`. Sin E/S y sin imports
del gateway: lo reutilizarán la API, el plugin de OpenClaw y Jev. Los errores llevan solo
el campo y el tipo de fallo, nunca el valor.
"""

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal, TypeGuard

Level = Literal["everyday", "delicate"]


@dataclass(frozen=True)
class ActionSpec:
    domain: str
    action: str
    service: str
    params: tuple[str, ...]  # nombres de parámetro admitidos
    level: Level
    feature: int | None = None  # bit de supported_features que hace falta, si alguno


class UnsupportedAction(Exception):
    """La acción no está en el catálogo para ese dominio, o la entidad no la soporta."""


class InvalidParams(Exception):
    """Un parámetro no vale. `error`: `missing`, `unknown`, `type`, `range` o `choice`."""

    def __init__(self, field: str, error: str) -> None:
        super().__init__(field, error)
        self.field = field
        self.error = error


def _domain(
    domain: str, *rows: tuple[str, Level, int | None, tuple[str, ...]]
) -> Mapping[str, ActionSpec]:
    return MappingProxyType(
        {
            action: ActionSpec(domain, action, action, params, level, feature)
            for action, level, feature, params in rows
        }
    )


def _on_off_toggle(domain: str) -> Mapping[str, ActionSpec]:
    return _domain(
        domain,
        ("turn_on", "delicate", None, ()),
        ("turn_off", "delicate", None, ()),
        ("toggle", "delicate", None, ()),
    )


# dominio → acción → spec. Es la tabla de la spec de la I3; los bits son los de
# `supported_features` de cada dominio en HA.
CATALOG: Mapping[str, Mapping[str, ActionSpec]] = MappingProxyType(
    {
        "light": _domain(
            "light",
            ("turn_on", "everyday", None, ("brightness_pct", "color_temp_kelvin", "rgb_color")),
            ("turn_off", "everyday", None, ()),
            ("toggle", "everyday", None, ()),
        ),
        "switch": _on_off_toggle("switch"),
        "input_boolean": _on_off_toggle("input_boolean"),
        "fan": _domain(
            "fan",
            ("turn_on", "everyday", None, ()),
            ("turn_off", "everyday", None, ()),
            ("toggle", "everyday", None, ()),
            ("set_percentage", "everyday", 1, ("percentage",)),
        ),
        "cover": _domain(
            "cover",
            ("open_cover", "delicate", 1, ()),
            ("close_cover", "everyday", 2, ()),
            ("stop_cover", "everyday", 8, ()),
            ("set_cover_position", "delicate", 4, ("position",)),
        ),
        "climate": _domain(
            "climate",
            ("set_temperature", "everyday", 1, ("temperature",)),
            ("set_hvac_mode", "everyday", None, ("hvac_mode",)),
            ("turn_on", "everyday", 256, ()),
            ("turn_off", "everyday", 128, ()),
        ),
        "media_player": _domain(
            "media_player",
            ("media_play", "everyday", 16384, ()),
            ("media_pause", "everyday", 1, ()),
            ("media_stop", "everyday", 4096, ()),
            ("media_next_track", "everyday", 32, ()),
            ("media_previous_track", "everyday", 16, ()),
            ("volume_set", "everyday", 4, ("volume_level",)),
            ("volume_mute", "everyday", 8, ("is_volume_muted",)),
            ("turn_on", "everyday", 128, ()),
            ("turn_off", "everyday", 256, ()),
        ),
        "scene": _domain("scene", ("turn_on", "delicate", None, ())),
        "script": _domain("script", ("turn_on", "delicate", None, ())),
        "button": _domain("button", ("press", "delicate", None, ())),
        "input_button": _domain("input_button", ("press", "delicate", None, ())),
        "lock": _domain(
            "lock",
            ("lock", "everyday", None, ()),
            ("unlock", "delicate", None, ()),
            ("open", "delicate", 1, ()),
        ),
        "alarm_control_panel": _domain(
            "alarm_control_panel",
            ("alarm_arm_home", "everyday", 1, ()),
            ("alarm_arm_away", "everyday", 2, ()),
            ("alarm_arm_night", "everyday", 4, ()),
            ("alarm_disarm", "delicate", None, ()),
        ),
        "valve": _domain(
            "valve",
            ("close_valve", "everyday", 2, ()),
            ("open_valve", "delicate", 1, ()),
            ("set_valve_position", "delicate", 4, ("position",)),
        ),
        "siren": _domain(
            "siren",
            ("turn_off", "everyday", 2, ()),
            ("turn_on", "delicate", 1, ()),
        ),
        # `VacuumEntityFeature`: PAUSE 4, STOP 8, RETURN_HOME 16, START 8192 (the TURN_ON/TURN_OFF
        # bits are deprecated and not supported by `StateVacuumEntity`). Brand commands
        # (`send_command`, `clean_spot`, `set_fan_speed`...) are not in the catalog.
        "vacuum": _domain(
            "vacuum",
            ("start", "everyday", 8192, ()),
            ("pause", "everyday", 4, ()),
            ("stop", "everyday", 8, ()),
            ("return_to_base", "everyday", 16, ()),
        ),
    }
)

# Abrir una persiana o un toldo es cotidiano; un garaje, una cancela o una puerta, delicado y no se
# puede rebajar. Cualquier otra clase (o ninguna) no dice qué se abre: delicado hasta que alguien
# la marque «Cotidiana». `shutter` tampoco lo dice (hay garajes de persiana enrollable). Cerrar y
# parar son siempre cotidianos.
_HARMLESS_COVER_CLASSES = frozenset({"blind", "curtain", "shade", "awning"})
_DANGEROUS_COVER_CLASSES = frozenset({"garage", "gate", "door"})
_COVER_OPENS = frozenset({"open_cover", "set_cover_position"})
# Un enchufe, un botón: Fogar no sabe qué hay detrás (una lámpara o la caldera). Una escena y un
# script tampoco lo dicen, pero su contenido cambia después: no están aquí, así que no se rebajan.
_UNKNOWN_DOMAINS = frozenset({"switch", "input_boolean", "button", "input_button"})
# La integración de HA que enseña un interruptor como luz, ventilador, persiana, cerradura...: lo que
# hay detrás sigue sin saberse (un relé de portón), así que todo lo que hace es desconocido.
_RELAY_PLATFORMS = frozenset({"switch_as_x"})

_RGB_MODES = frozenset({"rgb", "rgbw", "rgbww", "hs", "xy"})
# Rango de `climate.set_temperature` cuando la entidad no publica `min_temp`/`max_temp`.
_DEFAULT_TEMP = (5.0, 35.0)
# Los de HA para una luz que no publica su rango de temperatura de color.
_DEFAULT_KELVIN = (2000, 6535)
# Los parámetros de estas acciones son opcionales; los de las demás, obligatorios.
_OPTIONAL_PARAMS = frozenset({("light", "turn_on")})


def _attrs(entity: dict) -> dict:
    attrs = entity.get("attributes")
    return attrs if isinstance(attrs, dict) else {}


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> TypeGuard[int | float]:
    """`int` o `float` finito; nunca `bool` (que en Python es un `int`)."""
    return _is_int(value) or (isinstance(value, float) and math.isfinite(value))


def _features(entity: dict) -> int:
    value = _attrs(entity).get("supported_features")
    return value if _is_int(value) else 0


def _color_modes(attrs: dict) -> frozenset[str]:
    modes = attrs.get("supported_color_modes")
    if not isinstance(modes, list):
        return frozenset()
    return frozenset(m for m in modes if isinstance(m, str))


def _supports(spec: ActionSpec, entity: dict) -> bool:
    if spec.feature is not None and not _features(entity) & spec.feature:
        return False
    if spec.domain == "alarm_control_panel":
        # v1 nunca manda un `code`: lo que lo pediría no se puede hacer desde Fogar.
        attrs = _attrs(entity)
        if spec.action == "alarm_disarm":
            return attrs.get("code_format") is None
        return attrs.get("code_arm_required") is not True
    return True


def _specs(entity: dict) -> Mapping[str, ActionSpec]:
    domain = entity.get("domain")
    return CATALOG.get(domain, {}) if isinstance(domain, str) else {}


def available(entity: dict) -> list[ActionSpec]:
    """Las acciones del catálogo que esta entidad soporta, en el orden del catálogo."""
    return [spec for spec in _specs(entity).values() if _supports(spec, entity)]


def _cover_class(entity: dict) -> str | None:
    value = entity.get("device_class")
    return value if isinstance(value, str) else None


def _is_relay(entity: dict) -> bool:
    return entity.get("platform") in _RELAY_PLATFORMS


def level_of(spec: ActionSpec, entity: dict) -> Level:
    """El nivel de la acción sobre esta entidad (el del catálogo, su excepción de `cover` y el relé
    disfrazado de otro dominio, que es desconocido)."""
    if _is_relay(entity):
        return "delicate"
    if (
        spec.domain == "cover"
        and spec.action in _COVER_OPENS
        and _cover_class(entity) in _HARMLESS_COVER_CLASSES
    ):
        return "everyday"
    return spec.level


def classifiable(spec: ActionSpec, entity: dict) -> bool:
    """Si el ajuste «Cotidiana» puede rebajar esta acción: solo lo que es delicado por no saberse
    qué hace. Lo que no esté en estas listas (y una acción nueva del catálogo) no se rebaja nunca.
    En un relé disfrazado, todo (el suelo de seguridad de `policy` sigue por encima)."""
    if _is_relay(entity):
        return True
    if spec.domain == "cover":
        return spec.action in _COVER_OPENS and _cover_class(entity) not in (
            _HARMLESS_COVER_CLASSES | _DANGEROUS_COVER_CLASSES
        )
    return spec.domain in _UNKNOWN_DOMAINS


def _int_in(field: str, value: object, low: int, high: int) -> int:
    if not _is_int(value):
        raise InvalidParams(field, "type")
    if not low <= value <= high:
        raise InvalidParams(field, "range")
    return value


def _number_in(field: str, value: object, low: float, high: float) -> int | float:
    if not _is_number(value):
        raise InvalidParams(field, "type")
    if not low <= value <= high:
        raise InvalidParams(field, "range")
    return value


def _percent(field: str) -> Callable[[dict, object], object]:
    return lambda _attrs, value: _int_in(field, value, 0, 100)


def _brightness_pct(attrs: dict, value: object) -> object:
    if not _color_modes(attrs) - {"onoff"}:
        raise InvalidParams("brightness_pct", "unknown")
    return _int_in("brightness_pct", value, 0, 100)


def _color_temp_kelvin(attrs: dict, value: object) -> object:
    if "color_temp" not in _color_modes(attrs):
        raise InvalidParams("color_temp_kelvin", "unknown")
    low, high = attrs.get("min_color_temp_kelvin"), attrs.get("max_color_temp_kelvin")
    if _is_int(low) and _is_int(high):
        return _int_in("color_temp_kelvin", value, low, high)
    return _int_in("color_temp_kelvin", value, *_DEFAULT_KELVIN)


def _rgb_color(attrs: dict, value: object) -> object:
    if not _color_modes(attrs) & _RGB_MODES:
        raise InvalidParams("rgb_color", "unknown")
    if not isinstance(value, list) or len(value) != 3:
        raise InvalidParams("rgb_color", "type")
    return [_int_in("rgb_color", channel, 0, 255) for channel in value]


def _temperature(attrs: dict, value: object) -> object:
    low, high = attrs.get("min_temp"), attrs.get("max_temp")
    if _is_number(low) and _is_number(high):
        return _number_in("temperature", value, low, high)
    return _number_in("temperature", value, *_DEFAULT_TEMP)


def _hvac_mode(attrs: dict, value: object) -> object:
    if not isinstance(value, str):
        raise InvalidParams("hvac_mode", "type")
    modes = attrs.get("hvac_modes")
    if not isinstance(modes, list) or value not in modes:
        raise InvalidParams("hvac_mode", "choice")
    return value


def _is_volume_muted(_attrs: dict, value: object) -> object:
    if not isinstance(value, bool):
        raise InvalidParams("is_volume_muted", "type")
    return value


# Un validador por nombre de parámetro (`position` vale igual en `cover` y en `valve`):
# recibe los atributos de la entidad y el valor, y devuelve lo que se manda a HA.
_VALIDATORS: Mapping[str, Callable[[dict, object], object]] = MappingProxyType(
    {
        "brightness_pct": _brightness_pct,
        "color_temp_kelvin": _color_temp_kelvin,
        "rgb_color": _rgb_color,
        "percentage": _percent("percentage"),
        "position": _percent("position"),
        "temperature": _temperature,
        "hvac_mode": _hvac_mode,
        "volume_level": lambda _attrs, value: _number_in("volume_level", value, 0, 1),
        "is_volume_muted": _is_volume_muted,
    }
)


def resolve(entity: dict, action: str, params: object) -> tuple[ActionSpec, dict]:
    """La spec de `action` para esta entidad y el `service_data` validado (una copia).

    Lanza `UnsupportedAction` (fuera del catálogo, o la entidad no la soporta) o
    `InvalidParams`; lo primero gana a lo segundo.
    """
    spec = _specs(entity).get(action) if isinstance(action, str) else None
    if spec is None or not _supports(spec, entity):
        raise UnsupportedAction
    if params is None:
        params = {}
    if not isinstance(params, dict) or not all(isinstance(key, str) for key in params):
        raise InvalidParams("params", "type")
    for key in params:
        if key not in spec.params:
            raise InvalidParams(key, "unknown")
    attrs = _attrs(entity)
    data = {}
    for name in spec.params:
        if name in params:
            data[name] = _VALIDATORS[name](attrs, params[name])
        elif (spec.domain, spec.action) not in _OPTIONAL_PARAMS:
            raise InvalidParams(name, "missing")
    return spec, data
