"""Catálogo cerrado de acciones de Home Assistant (#464, I3)."""

import pytest

from fogar_gateway.services.ha import actions
from fogar_gateway.services.ha.actions import (
    CATALOG,
    InvalidParams,
    UnsupportedAction,
    available,
    classifiable,
    level_of,
    resolve,
)

# La tabla de la spec («Catálogo de acciones (v1)»), tal cual: dominio → acción → nivel por
# defecto. Ampliar el catálogo obliga a tocar esta tabla a propósito.
SPEC = {
    "light": {"turn_on": "everyday", "turn_off": "everyday", "toggle": "everyday"},
    # Fogar no sabe qué hay detrás: delicadas hasta que alguien las marque «Cotidiana».
    "switch": {"turn_on": "delicate", "turn_off": "delicate", "toggle": "delicate"},
    "input_boolean": {"turn_on": "delicate", "turn_off": "delicate", "toggle": "delicate"},
    "fan": {
        "turn_on": "everyday",
        "turn_off": "everyday",
        "toggle": "everyday",
        "set_percentage": "everyday",
    },
    "cover": {
        "open_cover": "delicate",  # cotidiana solo con una clase inofensiva (`level_of`)
        "close_cover": "everyday",
        "stop_cover": "everyday",
        "set_cover_position": "delicate",
    },
    "climate": {
        "set_temperature": "everyday",
        "set_hvac_mode": "everyday",
        "turn_on": "everyday",
        "turn_off": "everyday",
    },
    "media_player": {
        "media_play": "everyday",
        "media_pause": "everyday",
        "media_stop": "everyday",
        "media_next_track": "everyday",
        "media_previous_track": "everyday",
        "volume_set": "everyday",
        "volume_mute": "everyday",
        "turn_on": "everyday",
        "turn_off": "everyday",
    },
    "scene": {"turn_on": "delicate"},
    "script": {"turn_on": "delicate"},
    "button": {"press": "delicate"},
    "input_button": {"press": "delicate"},
    "lock": {"lock": "everyday", "unlock": "delicate", "open": "delicate"},
    "alarm_control_panel": {
        "alarm_arm_home": "everyday",
        "alarm_arm_away": "everyday",
        "alarm_arm_night": "everyday",
        "alarm_disarm": "delicate",
    },
    "valve": {
        "close_valve": "everyday",
        "open_valve": "delicate",
        "set_valve_position": "delicate",
    },
    "siren": {"turn_off": "everyday", "turn_on": "delicate"},
    "vacuum": {
        "start": "everyday",
        "pause": "everyday",
        "stop": "everyday",
        "return_to_base": "everyday",
    },
}

SPEC_PARAMS = {
    ("light", "turn_on"): ("brightness_pct", "color_temp_kelvin", "rgb_color"),
    ("fan", "set_percentage"): ("percentage",),
    ("cover", "set_cover_position"): ("position",),
    ("climate", "set_temperature"): ("temperature",),
    ("climate", "set_hvac_mode"): ("hvac_mode",),
    ("media_player", "volume_set"): ("volume_level",),
    ("media_player", "volume_mute"): ("is_volume_muted",),
    ("valve", "set_valve_position"): ("position",),
}

SPEC_FEATURES = {
    ("cover", "open_cover"): 1,
    ("cover", "close_cover"): 2,
    ("cover", "set_cover_position"): 4,
    ("cover", "stop_cover"): 8,
    ("climate", "set_temperature"): 1,
    ("climate", "turn_off"): 128,
    ("climate", "turn_on"): 256,
    ("fan", "set_percentage"): 1,
    ("media_player", "media_pause"): 1,
    ("media_player", "volume_set"): 4,
    ("media_player", "volume_mute"): 8,
    ("media_player", "media_previous_track"): 16,
    ("media_player", "media_next_track"): 32,
    ("media_player", "turn_on"): 128,
    ("media_player", "turn_off"): 256,
    ("media_player", "media_stop"): 4096,
    ("media_player", "media_play"): 16384,
    ("lock", "open"): 1,
    ("alarm_control_panel", "alarm_arm_home"): 1,
    ("alarm_control_panel", "alarm_arm_away"): 2,
    ("alarm_control_panel", "alarm_arm_night"): 4,
    ("valve", "open_valve"): 1,
    ("valve", "close_valve"): 2,
    ("valve", "set_valve_position"): 4,
    ("siren", "turn_on"): 1,
    ("siren", "turn_off"): 2,
    # `VacuumEntityFeature` in HA core: PAUSE 4, STOP 8, RETURN_HOME 16, START 8192.
    ("vacuum", "pause"): 4,
    ("vacuum", "stop"): 8,
    ("vacuum", "return_to_base"): 16,
    ("vacuum", "start"): 8192,
}


def entity(entity_id: str, *, device_class: str | None = None, exposed=True, **attributes) -> dict:
    """Una entidad con la forma pública de `model.build_entity` (lo que usa el catálogo)."""
    return {
        "entity_id": entity_id,
        "domain": entity_id.split(".", 1)[0],
        "device_class": device_class,
        "attributes": attributes,
        "exposed": exposed,
    }


def _invalid(ent: dict, action: str, params: object) -> tuple[str, str]:
    with pytest.raises(InvalidParams) as exc:
        resolve(ent, action, params)
    return exc.value.field, exc.value.error


LIGHT = entity(
    "light.salon",
    supported_color_modes=["color_temp", "rgb"],
    min_color_temp_kelvin=2000,
    max_color_temp_kelvin=6500,
)


def test_catalog_matches_spec():
    assert {d: {a: s.level for a, s in acts.items()} for d, acts in CATALOG.items()} == SPEC
    for domain, acts in CATALOG.items():
        for action, spec in acts.items():
            assert (spec.domain, spec.action, spec.service) == (domain, action, action)
            assert spec.params == SPEC_PARAMS.get((domain, action), ())
            assert spec.feature == SPEC_FEATURES.get((domain, action))


def test_vacuum_actions_follow_each_entitys_features():
    # Roborock-like: START | STOP | PAUSE | RETURN_HOME | STATE (+ FAN_SPEED, LOCATE...).
    full = entity("vacuum.conga", supported_features=8192 | 8 | 4 | 16 | 4096 | 32 | 512)
    assert [s.action for s in available(full)] == ["start", "pause", "stop", "return_to_base"]
    spec, data = resolve(full, "return_to_base", None)
    assert (spec.domain, spec.service, data) == ("vacuum", "return_to_base", {})
    # A vacuum that can start and stop but has no dock command and cannot pause.
    basic = entity("vacuum.barato", supported_features=8192 | 8 | 4096)
    assert [s.action for s in available(basic)] == ["start", "stop"]
    for action in ("return_to_base", "pause"):
        with pytest.raises(UnsupportedAction):
            resolve(basic, action, None)
    # No `supported_features` at all: nothing is offered. Brand commands never are.
    assert available(entity("vacuum.sin_datos")) == []
    for action in ("send_command", "clean_spot", "set_fan_speed", "locate"):
        with pytest.raises(UnsupportedAction):
            resolve(full, action, None)
    assert _invalid(full, "start", {"speed": 1}) == ("speed", "unknown")
    assert level_of(spec, full) == "everyday"


def test_catalog_never_takes_a_code():
    for acts in CATALOG.values():
        for spec in acts.values():
            assert "code" not in spec.params
    assert _invalid(entity("lock.puerta"), "unlock", {"code": "1234"}) == ("code", "unknown")


def test_catalog_is_read_only():
    with pytest.raises(TypeError):
        CATALOG["light"]["unlock"] = CATALOG["lock"]["unlock"]  # type: ignore[index]
    with pytest.raises(TypeError):
        CATALOG["sensor"] = {}  # type: ignore[index]


def test_cover_garage_open_is_delicate():
    garage = entity("cover.garaje", device_class="garage", supported_features=15)
    curtain = entity("cover.cortina", device_class="curtain", supported_features=15)
    cover = CATALOG["cover"]
    assert level_of(cover["open_cover"], garage) == "delicate"
    assert level_of(cover["open_cover"], curtain) == "everyday"
    assert level_of(cover["close_cover"], garage) == "everyday"
    assert level_of(cover["stop_cover"], garage) == "everyday"
    assert level_of(cover["set_cover_position"], garage) == "delicate"
    assert level_of(cover["set_cover_position"], curtain) == "everyday"
    for device_class in ("gate", "door"):
        ent = entity("cover.x", device_class=device_class)
        assert level_of(cover["open_cover"], ent) == "delicate"
    # Fuera de cover, el nivel es el del catálogo, diga lo que diga device_class.
    assert level_of(CATALOG["lock"]["unlock"], entity("lock.puerta")) == "delicate"
    assert level_of(CATALOG["light"]["turn_on"], entity("light.x", device_class="garage")) == (
        "everyday"
    )


@pytest.mark.parametrize(
    ("device_class", "level", "can_be_classified"),
    [
        *((c, "everyday", False) for c in ("blind", "curtain", "shade", "awning")),
        *((c, "delicate", False) for c in ("garage", "gate", "door")),
        # `shutter` también puede ser un garaje: abrirla es desconocido, como sin clase.
        *((c, "delicate", True) for c in (None, "shutter", "window", "damper", "una_nueva", ["blind"])),
    ],
)
def test_a_cover_opens_everyday_only_with_a_known_harmless_class(device_class, level, can_be_classified):
    ent = entity("cover.x", device_class=device_class, supported_features=15)
    for action in ("open_cover", "set_cover_position"):
        spec = CATALOG["cover"][action]
        assert (level_of(spec, ent), classifiable(spec, ent)) == (level, can_be_classified)
    for action in ("close_cover", "stop_cover"):
        spec = CATALOG["cover"][action]
        assert (level_of(spec, ent), classifiable(spec, ent)) == ("everyday", False)


@pytest.mark.parametrize(
    ("domain", "features"),
    [("light", 0), ("fan", 1), ("cover", 15), ("lock", 1), ("siren", 3), ("valve", 7)],
)
def test_a_relay_shown_as_another_domain_counts_as_unknown(domain, features):
    """`switch_as_x` («Cambiar tipo de dispositivo» de HA) enseña un interruptor como luz, cerradura,
    persiana...: detrás puede haber un portón, así que todo lo que hace pide permiso como un `switch`."""
    relay = {**entity(f"{domain}.x", supported_features=features), "platform": "switch_as_x"}
    specs = available(relay)
    assert specs
    for spec in specs:
        assert (level_of(spec, relay), classifiable(spec, relay)) == ("delicate", True), spec.action
    # La misma entidad de otra integración sigue con el nivel del catálogo.
    plain = {**relay, "platform": "hue"}
    assert [level_of(s, plain) for s in specs] == [level_of(s, entity(f"{domain}.x")) for s in specs]


def test_what_can_be_marked_everyday_is_a_closed_list():
    """Ni cerraduras, ni alarma, ni válvulas, ni sirena, ni escenas ni scripts. Una acción nueva del
    catálogo tampoco, mientras no se ponga aquí a propósito."""
    can = {
        (domain, action)
        for domain, specs in CATALOG.items()
        for action, spec in specs.items()
        if classifiable(spec, entity(f"{domain}.x"))
    }
    assert can == {
        *((d, a) for d in ("switch", "input_boolean") for a in ("turn_on", "turn_off", "toggle")),
        ("button", "press"), ("input_button", "press"),
        ("cover", "open_cover"), ("cover", "set_cover_position"),
    }


def test_unsupported_by_features():
    with pytest.raises(UnsupportedAction):
        resolve(entity("media_player.tele", supported_features=0), "media_pause", None)
    # Sin el atributo cuenta como 0, y uno que no es un entero también.
    with pytest.raises(UnsupportedAction):
        resolve(entity("media_player.tele"), "media_pause", None)
    with pytest.raises(UnsupportedAction):
        resolve(entity("media_player.tele", supported_features=True), "media_pause", None)
    with pytest.raises(UnsupportedAction):
        resolve(entity("media_player.tele", supported_features="1"), "media_pause", None)
    spec, data = resolve(entity("media_player.tele", supported_features=1), "media_pause", None)
    assert spec is CATALOG["media_player"]["media_pause"] and data == {}


def test_actions_without_feature_bit_need_none():
    for ent in (entity("light.x"), entity("fan.x"), entity("switch.x")):
        for action in ("turn_on", "turn_off", "toggle"):
            assert resolve(ent, action, {})[1] == {}
    assert resolve(entity("lock.puerta"), "unlock", {})[0].level == "delicate"
    with pytest.raises(UnsupportedAction):
        resolve(entity("lock.puerta"), "open", {})
    with pytest.raises(UnsupportedAction):
        resolve(entity("fan.x"), "set_percentage", {"percentage": 50})


def test_unknown_domain_or_action():
    with pytest.raises(UnsupportedAction):
        resolve(entity("sensor.x"), "turn_on", {})
    with pytest.raises(UnsupportedAction):
        resolve(entity("light.x"), "unlock", {})
    for action in (None, 3, ["turn_on"], ""):
        with pytest.raises(UnsupportedAction):
            resolve(entity("light.x"), action, {})  # type: ignore[arg-type]
    with pytest.raises(UnsupportedAction):
        resolve({"entity_id": "light.x"}, "turn_on", {})


def test_params_reject_bool_and_strings_for_numbers():
    for bad in (True, "40", float("nan"), 40.0, None, [40]):
        assert _invalid(LIGHT, "turn_on", {"brightness_pct": bad}) == ("brightness_pct", "type")
    for bad in (101, -1):
        assert _invalid(LIGHT, "turn_on", {"brightness_pct": bad}) == ("brightness_pct", "range")
    assert resolve(LIGHT, "turn_on", {"brightness_pct": 40})[1] == {"brightness_pct": 40}
    assert resolve(LIGHT, "turn_on", {"brightness_pct": 0})[1] == {"brightness_pct": 0}

    tele = entity("media_player.tele", supported_features=4 | 8)
    for bad in (True, "0.5", float("nan"), float("inf"), None):
        assert _invalid(tele, "volume_set", {"volume_level": bad}) == ("volume_level", "type")
    assert _invalid(tele, "volume_set", {"volume_level": 1.01}) == ("volume_level", "range")
    assert resolve(tele, "volume_set", {"volume_level": 0.4})[1] == {"volume_level": 0.4}
    assert resolve(tele, "volume_set", {"volume_level": 1})[1] == {"volume_level": 1}
    for bad in (1, 0, "true", None):
        assert _invalid(tele, "volume_mute", {"is_volume_muted": bad}) == (
            "is_volume_muted",
            "type",
        )
    assert resolve(tele, "volume_mute", {"is_volume_muted": True})[1] == {"is_volume_muted": True}


def test_params_must_be_a_dict():
    assert resolve(LIGHT, "turn_on", None)[1] == {}
    for bad in ([], "x", 3, True, [("brightness_pct", 40)]):
        assert _invalid(LIGHT, "turn_on", bad) == ("params", "type")
    assert _invalid(LIGHT, "turn_on", {3: 40}) == ("params", "type")


def test_unknown_param():
    assert _invalid(LIGHT, "turn_on", {"transition": 2}) == ("transition", "unknown")
    assert _invalid(LIGHT, "turn_off", {"brightness_pct": 40}) == ("brightness_pct", "unknown")
    assert _invalid(entity("switch.x"), "turn_on", {"entity_id": "lock.puerta"}) == (
        "entity_id",
        "unknown",
    )


def test_required_params():
    cases = [
        (entity("fan.x", supported_features=1), "set_percentage", "percentage"),
        (entity("cover.x", supported_features=15), "set_cover_position", "position"),
        (entity("valve.x", supported_features=7), "set_valve_position", "position"),
        (entity("climate.x", supported_features=1), "set_temperature", "temperature"),
        (entity("climate.x", hvac_modes=["off", "heat"]), "set_hvac_mode", "hvac_mode"),
        (entity("media_player.x", supported_features=4), "volume_set", "volume_level"),
        (entity("media_player.x", supported_features=8), "volume_mute", "is_volume_muted"),
    ]
    for ent, action, field in cases:
        assert _invalid(ent, action, {}) == (field, "missing")
        assert _invalid(ent, action, None) == (field, "missing")
    # Los de la luz son opcionales.
    assert resolve(LIGHT, "turn_on", {})[1] == {}


def test_percent_params():
    fan = entity("fan.x", supported_features=1)
    cover = entity("cover.x", supported_features=15)
    valve = entity("valve.x", supported_features=7)
    for ent, action, field in (
        (fan, "set_percentage", "percentage"),
        (cover, "set_cover_position", "position"),
        (valve, "set_valve_position", "position"),
    ):
        assert resolve(ent, action, {field: 100})[1] == {field: 100}
        assert _invalid(ent, action, {field: 101}) == (field, "range")
        assert _invalid(ent, action, {field: True}) == (field, "type")
        assert _invalid(ent, action, {field: "50"}) == (field, "type")


def test_color_params_follow_color_modes():
    warm = entity(
        "light.x",
        supported_color_modes=["color_temp"],
        min_color_temp_kelvin=2000,
        max_color_temp_kelvin=6500,
    )
    assert _invalid(warm, "turn_on", {"rgb_color": [255, 0, 0]}) == ("rgb_color", "unknown")
    assert _invalid(warm, "turn_on", {"color_temp_kelvin": 1000}) == (
        "color_temp_kelvin",
        "range",
    )
    assert _invalid(warm, "turn_on", {"color_temp_kelvin": 6501}) == (
        "color_temp_kelvin",
        "range",
    )
    assert _invalid(warm, "turn_on", {"color_temp_kelvin": "2700"}) == (
        "color_temp_kelvin",
        "type",
    )
    assert _invalid(warm, "turn_on", {"color_temp_kelvin": True}) == ("color_temp_kelvin", "type")
    assert resolve(warm, "turn_on", {"color_temp_kelvin": 2700, "brightness_pct": 10})[1] == {
        "color_temp_kelvin": 2700,
        "brightness_pct": 10,
    }

    onoff = entity("light.x", supported_color_modes=["onoff"])
    assert _invalid(onoff, "turn_on", {"brightness_pct": 40}) == ("brightness_pct", "unknown")
    assert _invalid(onoff, "turn_on", {"color_temp_kelvin": 2700}) == (
        "color_temp_kelvin",
        "unknown",
    )
    # Sin `supported_color_modes` (o con una forma rara) no hay parámetros.
    for bare in (entity("light.x"), entity("light.x", supported_color_modes="rgb")):
        assert _invalid(bare, "turn_on", {"brightness_pct": 40}) == ("brightness_pct", "unknown")
    assert resolve(entity("light.x", supported_color_modes=["brightness"]), "turn_on", {
        "brightness_pct": 40
    })[1] == {"brightness_pct": 40}

    for mode in ("rgb", "rgbw", "rgbww", "hs", "xy"):
        ent = entity("light.x", supported_color_modes=[mode])
        assert resolve(ent, "turn_on", {"rgb_color": [255, 128, 0]})[1] == {
            "rgb_color": [255, 128, 0]
        }
        assert _invalid(ent, "turn_on", {"color_temp_kelvin": 2700}) == (
            "color_temp_kelvin",
            "unknown",
        )
    rgb = entity("light.x", supported_color_modes=["rgb"])
    for bad in ("red", [255, 0], [255, 0, 0, 0], [255, "0", 0], [True, 0, 0], [1.0, 0, 0], None):
        assert _invalid(rgb, "turn_on", {"rgb_color": bad}) == ("rgb_color", "type")
    for bad in ([256, 0, 0], [0, -1, 0]):
        assert _invalid(rgb, "turn_on", {"rgb_color": bad}) == ("rgb_color", "range")


def test_color_temp_without_entity_range_uses_ha_defaults():
    ent = entity("light.x", supported_color_modes=["color_temp"])
    assert resolve(ent, "turn_on", {"color_temp_kelvin": 2700})[1] == {"color_temp_kelvin": 2700}
    assert _invalid(ent, "turn_on", {"color_temp_kelvin": 1999}) == ("color_temp_kelvin", "range")
    assert _invalid(ent, "turn_on", {"color_temp_kelvin": 6536}) == ("color_temp_kelvin", "range")


def test_resolved_data_is_a_copy():
    rgb = [1, 2, 3]
    params = {"rgb_color": rgb}
    data = resolve(entity("light.x", supported_color_modes=["rgb"]), "turn_on", params)[1]
    assert data == params and data is not params and data["rgb_color"] is not rgb


def test_temperature_range():
    clima = entity("climate.salon", supported_features=1, min_temp=16, max_temp=30)
    assert resolve(clima, "set_temperature", {"temperature": 21.5})[1] == {"temperature": 21.5}
    assert resolve(clima, "set_temperature", {"temperature": 16})[1] == {"temperature": 16}
    assert _invalid(clima, "set_temperature", {"temperature": 15.9}) == ("temperature", "range")
    assert _invalid(clima, "set_temperature", {"temperature": 31}) == ("temperature", "range")
    for bad in (True, "21", float("nan"), float("inf"), None):
        assert _invalid(clima, "set_temperature", {"temperature": bad}) == ("temperature", "type")
    # Sin rango (o con uno que no son números), de 5 a 35.
    for bare in (
        entity("climate.x", supported_features=1),
        entity("climate.x", supported_features=1, min_temp="16", max_temp=True),
        entity("climate.x", supported_features=1, min_temp=20),
    ):
        assert resolve(bare, "set_temperature", {"temperature": 5})[1] == {"temperature": 5}
        assert resolve(bare, "set_temperature", {"temperature": 35})[1] == {"temperature": 35}
        assert _invalid(bare, "set_temperature", {"temperature": 4.9}) == ("temperature", "range")
        assert _invalid(bare, "set_temperature", {"temperature": 36}) == ("temperature", "range")


def test_hvac_mode_choice():
    clima = entity("climate.salon", hvac_modes=["off", "heat"])
    assert _invalid(clima, "set_hvac_mode", {"hvac_mode": "dry"}) == ("hvac_mode", "choice")
    assert resolve(clima, "set_hvac_mode", {"hvac_mode": "heat"})[1] == {"hvac_mode": "heat"}
    for bad in (1, True, None, ["heat"]):
        assert _invalid(clima, "set_hvac_mode", {"hvac_mode": bad}) == ("hvac_mode", "type")
    for bare in (entity("climate.x"), entity("climate.x", hvac_modes="heat")):
        assert _invalid(bare, "set_hvac_mode", {"hvac_mode": "heat"}) == ("hvac_mode", "choice")


def test_alarm_code_rules():
    def alarm(**attrs):
        return entity("alarm_control_panel.casa", supported_features=7, **attrs)

    for action in ("alarm_arm_home", "alarm_arm_away", "alarm_arm_night"):
        with pytest.raises(UnsupportedAction):
            resolve(alarm(code_arm_required=True), action, {})
        assert resolve(alarm(code_arm_required=False), action, {})[1] == {}
        assert resolve(alarm(), action, {})[1] == {}
        # Armar no depende de `code_format` si no hace falta código para armar.
        assert resolve(alarm(code_arm_required=False, code_format="number"), action, {})[1] == {}
    with pytest.raises(UnsupportedAction):
        resolve(alarm(code_format="number"), "alarm_disarm", {})
    with pytest.raises(UnsupportedAction):
        resolve(alarm(code_format="text"), "alarm_disarm", {})
    spec, data = resolve(alarm(code_format=None, code_arm_required=True), "alarm_disarm", {})
    assert spec.level == "delicate" and data == {}
    assert resolve(alarm(), "alarm_disarm", {})[1] == {}
    # El bit de armado sigue contando.
    with pytest.raises(UnsupportedAction):
        resolve(
            entity("alarm_control_panel.casa", supported_features=1, code_arm_required=False),
            "alarm_arm_away",
            {},
        )


def test_available_lists_supported_only():
    def names(ent: dict) -> list[str]:
        return [spec.action for spec in available(ent)]

    assert names(entity("cover.persiana", supported_features=3)) == ["open_cover", "close_cover"]
    assert names(entity("cover.persiana")) == []
    assert names(entity("sensor.x")) == []
    assert names({"entity_id": "light.x"}) == []
    assert names(entity("light.x")) == ["turn_on", "turn_off", "toggle"]
    assert names(entity("lock.puerta")) == ["lock", "unlock"]
    assert names(
        entity("alarm_control_panel.casa", supported_features=7, code_format="number")
    ) == ["alarm_arm_home", "alarm_arm_away", "alarm_arm_night"]
    assert names(
        entity("alarm_control_panel.casa", supported_features=7, code_arm_required=True)
    ) == ["alarm_disarm"]
    for ent in (entity("cover.persiana", supported_features=3), entity("light.x")):
        for spec in available(ent):
            assert spec is CATALOG[ent["domain"]][spec.action]


def test_unsupported_wins_over_params():
    # Lo que la entidad no soporta es `unsupported_action`, aunque los parámetros vengan mal.
    with pytest.raises(UnsupportedAction):
        resolve(entity("cover.x", supported_features=3), "set_cover_position", {"position": "x"})
    with pytest.raises(UnsupportedAction):
        resolve(entity("sensor.x"), "turn_on", "no es un dict")


def test_errors_never_carry_the_value():
    with pytest.raises(InvalidParams) as exc:
        resolve(LIGHT, "turn_on", {"brightness_pct": "secreto-40"})
    assert "secreto" not in str(exc.value) and "secreto" not in repr(exc.value)
    assert exc.value.args == ("brightness_pct", "type")


def test_weird_entity_shapes_do_not_raise_other_errors():
    weird = {"entity_id": "light.x", "domain": "light", "attributes": None, "device_class": 3}
    assert resolve(weird, "turn_off", {})[1] == {}
    assert _invalid(weird, "turn_on", {"brightness_pct": 40}) == ("brightness_pct", "unknown")
    assert level_of(CATALOG["cover"]["open_cover"], {"domain": "cover"}) == "delicate"
    assert [s.action for s in available({"domain": ["cover"]})] == []


def test_module_is_pure():
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(actions))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert "fogar_gateway" not in imported
