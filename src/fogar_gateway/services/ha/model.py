"""Formas de la copia de la casa (#462, I2): funciones puras sobre las listas de HA.

Reducen lo que manda HA a lo que el gateway guarda: nunca un atributo fuera de
`ALLOWED_ATTRIBUTES` (tokens de cámaras, `entity_picture`…) ni una entidad deshabilitada.
Una forma rara de HA lanza `ValueError` (la sincronización la trata como un fallo).
"""

import re
from datetime import datetime
from typing import Any

# Aliases are free text the user typed in HA: bounded so a huge registry entry cannot bloat the
# copy, its snapshot or what reaches a model.
MAX_ALIASES = 10
MAX_ALIAS_CHARS = 64
# `config/entity_registry/get_entries` is asked in chunks, so no reply grows with the house.
ALIASES_CHUNK = 200
# Where people are, never shown to anyone but the machine (the panel copy) and never to the agent:
# people, trackers and zones, and the phone/watch app and the location integrations (iCloud,
# Life360, OwnTracks, GPSLogger, Traccar), whatever domain their entities have.
PERSONAL_DOMAINS = frozenset({"person", "device_tracker", "zone"})
PERSONAL_PLATFORMS = frozenset({
    "mobile_app", "icloud", "life360", "owntracks", "gpslogger", "traccar",
    # Distancia o habitación de una persona, y el trayecto desde su posición.
    "proximity", "bermuda", "private_ble_device", "ibeacon", "mqtt_room",
    "waze_travel_time", "google_travel_time", "here_travel_time",
})


def is_personal(entity: dict) -> bool:
    """A public entity (`build_entity`) that says where a person is or comes from their phone."""
    return entity.get("domain") in PERSONAL_DOMAINS or entity.get("platform") in PERSONAL_PLATFORMS


# An integration domain (`mobile_app`, `hue`...): anything else is "unknown".
_PLATFORM = re.compile(r"[a-z0-9_]{1,64}")

ALLOWED_ATTRIBUTES = frozenset(
    {
        "unit_of_measurement",
        "device_class",
        "state_class",
        "icon",
        "brightness",
        "color_mode",
        "current_temperature",
        "temperature",
        "hvac_action",
        "current_position",
        "percentage",
        # I3 (#464): lo que hace falta para validar una acción y pintar su control
        # (`actions.py`). Ampliación deliberada; nada de `media_*` de contenido.
        "supported_features",
        "supported_color_modes",
        "min_color_temp_kelvin",
        "max_color_temp_kelvin",
        "color_temp_kelvin",
        "rgb_color",
        "hvac_modes",
        "min_temp",
        "max_temp",
        "target_temp_step",
        "volume_level",
        "is_volume_muted",
        "code_format",
        "code_arm_required",
    }
)


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _platform(value: object) -> str | None:
    return value if isinstance(value, str) and _PLATFORM.fullmatch(value) else None


def _aliases(value: object) -> list[str]:
    """HA's alias list, trimmed and capped; what is not a list of strings is empty. A `null`
    entry (HA's "the computed full name") has no text here and is skipped."""
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for alias in value:
        if isinstance(alias, str) and (alias := alias.strip()):
            out.append(alias[:MAX_ALIAS_CHARS])
            if len(out) == MAX_ALIASES:
                break
    return out


def items(result: object) -> list[dict]:
    """Los objetos de una lista de HA; lo que no es un objeto se salta."""
    if not isinstance(result, list):
        raise ValueError("HA result is not a list")
    return [item for item in result if isinstance(item, dict)]


def floors(result: object) -> list[dict]:
    out = []
    for f in items(result):
        if (floor_id := _str(f.get("floor_id"))) is None:
            continue
        level = f.get("level")
        out.append(
            {
                "floor_id": floor_id,
                "name": _str(f.get("name")) or floor_id,
                "level": level if isinstance(level, int) and not isinstance(level, bool) else None,
                "icon": _str(f.get("icon")),
            }
        )
    return out


def areas(result: object) -> list[dict]:
    out = []
    for a in items(result):
        if (area_id := _str(a.get("area_id"))) is None:
            continue
        out.append(
            {
                "area_id": area_id,
                "name": _str(a.get("name")) or area_id,
                "floor_id": _str(a.get("floor_id")),
                "icon": _str(a.get("icon")),
                "aliases": _aliases(a.get("aliases")),
            }
        )
    return out


def devices(result: object) -> dict[str, dict]:
    out = {}
    for d in items(result):
        if (device_id := _str(d.get("id"))) is None:
            continue
        out[device_id] = {
            "id": device_id,
            "name": _str(d.get("name_by_user")) or _str(d.get("name")),
            "area_id": _str(d.get("area_id")),
            "manufacturer": _str(d.get("manufacturer")),
            "model": _str(d.get("model")),
        }
    return out


def labels(result: object) -> list[dict]:
    out = []
    for la in items(result):
        if (label_id := _str(la.get("label_id"))) is None:
            continue
        out.append(
            {
                "label_id": label_id,
                "name": _str(la.get("name")) or label_id,
                "color": _str(la.get("color")),
            }
        )
    return out


def entity_aliases(result: object) -> dict[str, list[str]]:
    """`config/entity_registry/get_entries` → entity_id → aliases (only the entities that have any).

    `config/entity_registry/list` does not carry aliases (HA only puts them in the extended entry),
    so they are asked apart. A shape that is not the expected one is "no aliases", never an error:
    aliases only help to find an entity."""
    if not isinstance(result, dict):
        return {}
    out = {}
    for entity_id, entry in result.items():
        if isinstance(entity_id, str) and isinstance(entry, dict):
            if aliases := _aliases(entry.get("aliases")):
                out[entity_id] = aliases
    return out


def entity_registry(result: object) -> tuple[dict[str, dict], set[str]]:
    """The enabled registry entries (reduced) and the ids of the disabled ones."""
    enabled: dict[str, dict] = {}
    disabled: set[str] = set()
    for e in items(result):
        if (entity_id := _str(e.get("entity_id"))) is None:
            continue
        if e.get("disabled_by") is not None:
            disabled.add(entity_id)
            continue
        raw_labels = e.get("labels")
        enabled[entity_id] = {
            "registry_id": _str(e.get("id")),  # el interno de HA: no cambia al renombrarla
            "name": _str(e.get("name")),
            "original_name": _str(e.get("original_name")),
            "device_id": _str(e.get("device_id")),
            "area_id": _str(e.get("area_id")),
            "labels": [x for x in raw_labels if isinstance(x, str)]
            if isinstance(raw_labels, list)
            else [],
            "hidden": e.get("hidden_by") is not None,
            "entity_category": _str(e.get("entity_category")),
            "platform": _platform(e.get("platform")),
            "aliases": [],  # filled in apart (`entity_aliases`)
        }
    return enabled, disabled


def reduce_state(state: dict) -> dict:
    """Un estado de HA con solo lo que se guarda; los atributos, por la lista permitida."""
    raw = state.get("attributes")
    attrs = raw if isinstance(raw, dict) else {}
    value = state.get("state")
    return {
        "state": value if isinstance(value, str) else None,
        "last_changed": _str(state.get("last_changed")),
        "last_updated": _str(state.get("last_updated")),
        "friendly_name": _str(attrs.get("friendly_name")),
        "attributes": {k: v for k, v in attrs.items() if k in ALLOWED_ATTRIBUTES},
    }


def states(result: object) -> dict[str, dict]:
    out = {}
    for s in items(result):
        if (entity_id := _str(s.get("entity_id"))) is not None:
            out[entity_id] = reduce_state(s)
    return out


def exposed(result: object) -> dict[str, bool]:
    """`homeassistant/expose_entity/list` → entity_id → expuesta a Assist."""
    if not isinstance(result, dict) or not isinstance(result.get("exposed_entities"), dict):
        raise ValueError("HA expose list has an unexpected shape")
    return {
        entity_id: isinstance(opts, dict) and opts.get("conversation") is True
        for entity_id, opts in result["exposed_entities"].items()
        if isinstance(entity_id, str)
    }


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def is_newer(candidate: str | None, reference: str | None) -> bool:
    """True si `candidate` es posterior a `reference`; ante la duda (falta, no se lee o no se
    puede comparar, como una marca sin zona frente a una con zona), True."""
    if candidate is None or reference is None:
        return True
    try:
        return _parse(candidate) > _parse(reference)
    except (ValueError, TypeError):
        return True


def build_entity(
    entity_id: str,
    reg: dict | None,
    state: dict | None,
    devices_by_id: dict[str, dict],
    exposed_map: dict[str, bool] | None,
) -> dict[str, Any]:
    """La forma pública de una entidad (la entrada del registro ya viene habilitada)."""
    device_id = reg["device_id"] if reg else None
    device = devices_by_id.get(device_id) if device_id else None
    attrs = state["attributes"] if state else {}
    device_class = attrs.get("device_class")
    return {
        "entity_id": entity_id,
        "name": (reg["name"] if reg else None)
        or (state["friendly_name"] if state else None)
        or (reg["original_name"] if reg else None)
        or entity_id,
        "domain": entity_id.split(".", 1)[0],
        "device_class": device_class if isinstance(device_class, str) else None,
        "area_id": (reg["area_id"] if reg else None) or (device["area_id"] if device else None),
        "device_id": device_id,
        "labels": list(reg["labels"]) if reg else [],
        "state": state["state"] if state else None,
        "last_changed": state["last_changed"] if state else None,
        "attributes": dict(attrs),
        "exposed": None if exposed_map is None else exposed_map.get(entity_id, False),
        "hidden": reg["hidden"] if reg else False,
        "entity_category": reg["entity_category"] if reg else None,
        "platform": reg["platform"] if reg else None,
        "aliases": list(reg["aliases"]) if reg else [],
        "registry_id": reg["registry_id"] if reg else None,
    }
