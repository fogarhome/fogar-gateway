import pytest

from fogar_gateway.models.schemas import Client
from fogar_gateway.services.tools.catalog import (
    CatalogInvalid,
    DeviceCatalog,
    ToolCatalog,
    parse_catalog,
    validate_args,
)

KNOWN = {"tv": frozenset({"tv_netflix", "tv_power"})}
OBJ = {"type": "object", "properties": {"q": {"type": "string"}}}


def tool(name="tv_netflix", **kw):
    return {"name": name, "description": "d", "input_schema": OBJ, **kw}


def body(**kw):
    return {"family": "tv", "tools": [tool(), tool("tv_power")], **kw}


def bad(b, field):
    with pytest.raises(CatalogInvalid) as e:
        parse_catalog(b, KNOWN)
    assert e.value.field == field
    return e.value


def mk(cid="c1"):
    return Client(
        id=cid,
        key_hash="x",
        is_active=True,
        home_id="h",
        name="tv",
        scopes=frozenset({"tools:provide"}),
    )


def test_parse_valid_tv_catalog():
    c = parse_catalog(body(profiles=[{"id": "netflix:carmen", "label": "N"}]), KNOWN)
    assert [t.name for t in c.tools] == ["tv_netflix", "tv_power"]
    assert all(t.timeout_s == 20 and t.confirm is False for t in c.tools)
    assert c.profiles[0].id == "netflix:carmen"


def test_rejects_unknown_name():
    bad({"family": "tv", "tools": [tool("tv_x")]}, "tools[0].name")


def test_rejects_unknown_family():
    e = bad({"family": "zz", "tools": []}, "family")
    assert e.error == "unknown_tool"


def test_no_device_can_declare_the_gateway_ui_family():
    # Aunque el plugin la conozca: `ui_show` la atiende el gateway y nadie se la puede quedar.
    with pytest.raises(CatalogInvalid) as e:
        parse_catalog({"family": "ui", "tools": [tool("ui_show")]}, {**KNOWN, "ui": frozenset({"ui_show"})})
    assert (e.value.field, e.value.error) == ("family", "unknown_tool")


def test_limits():
    bad({"family": "tv", "tools": [tool()] * 65}, "tools")
    bad({"family": "tv", "tools": [tool(description="a" * 2049)]}, "tools[0].description")
    big = {"type": "object", "properties": {"p": {"description": "x" * 17000}}}
    bad({"family": "tv", "tools": [tool(input_schema=big)]}, "tools[0].input_schema")
    bad({"family": "tv", "tools": [tool(timeout_s=0)]}, "tools[0].timeout_s")
    bad({"family": "tv", "tools": [tool(timeout_s=61)]}, "tools[0].timeout_s")
    ok = {"id": "a", "label": "l"}
    bad(body(profiles=[ok] * 33), "profiles")
    bad(body(profiles=[{"id": "Ab", "label": "l"}]), "profiles[0].id")
    bad(body(profiles=[{"id": "a", "label": "x" * 65}]), "profiles[0].label")


def test_schema_must_be_object():
    bad({"family": "tv", "tools": [tool(input_schema={"type": "array"})]}, "tools[0].input_schema")
    ext = {"type": "object", "properties": {"a": {"$ref": "http://evil/x.json"}}}
    bad({"family": "tv", "tools": [tool(input_schema=ext)]}, "tools[0].input_schema")


def test_validate_args_never_raises():
    rec = {"$ref": "#/$defs/a", "$defs": {"a": {"$ref": "#/$defs/a"}}, "type": "object"}
    assert validate_args(rec, {}) in (True, False)
    assert validate_args(OBJ, {"q": "x" * 70000}) is False
    assert validate_args(OBJ, "nope") is False
    assert validate_args(OBJ, {"q": 1}) is False
    assert validate_args(OBJ, {"q": "ok"}) is True
    assert validate_args(
        {"type": "object", "properties": {"a": {"$ref": "http://x/y"}}}, {"a": 1}
    ) in (True, False)


def cat():
    return parse_catalog(body(), KNOWN)


def owned(cid: str) -> ToolCatalog:
    """Un catálogo donde `tv` ya es de `cid` (lo que deja la ruta tras `claim_family`)."""
    t = ToolCatalog()
    t.note_owner("tv", cid)
    return t


def test_put_never_takes_a_household_family_by_itself():
    # El «primero que la declara» lo guarda la ruta (`claim_family` → `note_owner`); `put` solo
    # registra al dueño que ya consta, nunca se la queda por llegar.
    t = ToolCatalog()
    assert t.put(mk("tele"), cat(), 0.0) == ["family_in_use"]
    assert t.owner_of("tv") is None and t.owners() == {} and t.catalog_of("tele") is None
    t.note_owner("tv", "tele")
    assert t.put(mk("tele"), cat(), 1.0) == []


def test_note_owner_reflects_what_the_db_has():
    t = ToolCatalog()
    t.note_owner("tv", None)  # la BD dice vacante (p. ej. se retiró la dueña entre medias)
    assert t.put(mk("tele"), cat(), 0.0) == ["family_in_use"] and t.owners() == {"tv": None}


def test_nobody_takes_a_live_family_from_its_owner():
    t = owned("a")
    a, b = mk("a"), mk("b")
    assert t.put(a, cat(), 0.0) == []
    assert t.put(b, cat(), 1.0) == ["family_in_use"]  # antes la desplazaba
    c, _, up = t.provider_of("tv_power", 1.0)
    assert c.id == "a" and up
    assert t.catalog_of("b") is None
    assert t.put(a, cat(), 2.0) == []  # el dueño se redeclara sin aviso
    t.drop("a")  # desactivada o con otra clave: sigue siendo la dueña de `tv`
    assert t.put(b, cat(), 3.0) == ["family_in_use"]
    t.release("a")  # el admin la retira: vacante, tampoco
    assert t.put(b, cat(), 3.0) == ["family_in_use"]
    t.assign("tv", "b")  # hasta que un admin se la da
    assert t.put(b, cat(), 3.0) == []
    assert t.provider_of("tv_power", 3.0)[0].id == "b"


def test_a_personal_device_never_owns_a_household_family():
    t = ToolCatalog()
    phone = Client(id="p", key_hash="x", is_active=True, home_id="h", user_id="u1")
    assert t.refusal(phone, "tv", 0.0) == "family_not_allowed"
    assert t.put(phone, cat(), 0.0) == ["family_not_allowed"]
    assert t.provider_of("tv_power", 0.0) is None and t.device_count(0.0) == 0
    t.note_owner("tv", "tele")
    assert t.put(mk("tele"), cat(), 1.0) == []  # y no estorba al del hogar


def test_refusal_logs_family_and_client_id_only(caplog):
    t = owned("dev-a")
    t.put(mk("dev-a"), cat(), 0.0)
    with caplog.at_level("WARNING", logger="fogar_gateway.services.tools.catalog"):
        t.put(mk("dev-b"), cat(), 1.0)
    [rec] = [r for r in caplog.records if r.levelname == "WARNING"]
    msg = rec.getMessage()
    assert "family=tv" in msg and "dev-b" in msg and "family_in_use" in msg
    assert "tv_power" not in msg  # nunca herramientas ni args
    caplog.clear()
    with caplog.at_level("WARNING", logger="fogar_gateway.services.tools.catalog"):
        t.put(mk("dev-a"), cat(), 2.0)  # el mismo aparato se redeclara: nada que avisar
    assert not caplog.records


def test_grace_window():
    t = owned("c1")
    t.put(mk(), cat(), 0.0)
    t.disconnected("c1", 10.0)
    c, spec, up = t.provider_of("tv_netflix", 14.9)
    assert c.id == "c1" and up is False
    assert [s[2] for s in t.snapshot(14.9)] == [False, False]
    assert t.provider_of("tv_netflix", 15.1) is None
    assert t.snapshot(15.1) == []
    t.put(mk(), cat(), 16.0)
    assert t.provider_of("tv_netflix", 16.0)[2] is True


def test_device_count_ignores_expired_entries():
    t = owned("a")
    assert t.device_count(0.0) == 0
    t.put(mk("a"), cat(), 0.0)
    t.put(mk("b"), DeviceCatalog("other", (), ()), 0.0)  # sin herramientas: sigue siendo un aparato
    assert t.device_count(0.0) == 2
    t.disconnected("a", 10.0)
    assert t.device_count(14.9) == 2  # en la gracia
    assert t.device_count(15.1) == 1


def test_on_change_called():
    t = owned("c1")
    n = []
    t.on_change = lambda: n.append(1)
    t.put(mk(), cat(), 0.0)
    t.disconnected("c1", 1.0)
    t.drop("c1")
    assert len(n) == 3
    assert t.catalog_of("c1") is None


def test_on_change_failure_does_not_break():
    t = owned("c1")

    def boom():
        raise RuntimeError("x")

    t.on_change = boom
    t.put(mk(), cat(), 0.0)
    assert isinstance(t.catalog_of("c1"), DeviceCatalog)


def test_validate_args_recursion_error_is_false():
    deep: object = {}
    cur = deep
    for _ in range(10000):
        nxt: dict = {}
        cur["a"] = nxt  # type: ignore[index]
        cur = nxt
    schema = {
        "$ref": "#/$defs/n",
        "$defs": {"n": {"type": "object", "properties": {"a": {"$ref": "#/$defs/n"}}}},
    }
    assert validate_args(schema, deep) is False


def test_snapshot_mixes_live_grace_expired():
    t = owned("live")
    tv = parse_catalog({"family": "tv", "tools": [tool("tv_power")]}, KNOWN)
    k = {"tv": frozenset({"tv_power"}), "tx": frozenset({"tx_a"}), "ty": frozenset({"ty_a"})}
    tx = parse_catalog({"family": "tx", "tools": [tool("tx_a")]}, k)
    ty = parse_catalog({"family": "ty", "tools": [tool("ty_a")]}, k)
    t.put(mk("live"), tv, 0.0)
    t.put(mk("grace"), tx, 0.0)
    t.put(mk("old"), ty, 0.0)
    t.disconnected("grace", 8.0)
    t.disconnected("old", 1.0)
    got = {(c.id, s.name, up) for c, s, up in t.snapshot(10.0)}
    assert got == {("live", "tv_power", True), ("grace", "tx_a", False)}
    assert t.catalog_of("grace", 10.0) is not None
    assert t.catalog_of("old", 10.0) is None


def test_ref_named_property_allowed_and_dynamic_ref_refused():
    ok = {"type": "object", "properties": {"$ref": {"type": "string"}}}
    assert parse_catalog({"family": "tv", "tools": [tool(input_schema=ok)]}, KNOWN)
    dyn = {"type": "object", "properties": {"a": {"$dynamicRef": "http://evil/x"}}}
    bad({"family": "tv", "tools": [tool(input_schema=dyn)]}, "tools[0].input_schema")
    nested = {"type": "object", "properties": {"$ref": {"$ref": "http://evil/x"}}}
    bad({"family": "tv", "tools": [tool(input_schema=nested)]}, "tools[0].input_schema")


def test_rejects_duplicates():
    e = bad({"family": "tv", "tools": [tool(), tool()]}, "tools[1].name")
    assert e.error == "duplicate"
    p = {"id": "a", "label": "l"}
    e = bad(body(profiles=[p, p]), "profiles[1].id")
    assert e.error == "duplicate"


def test_expired_device_does_not_block_a_personal_family():
    t = ToolCatalog()
    phone = lambda cid: Client(id=cid, key_hash="x", is_active=True, home_id="h", user_id="u1")  # noqa: E731
    notes = parse_catalog({"family": "notes", "tools": []}, {"notes": frozenset()})
    t.put(phone("a"), notes, 0.0)
    t.disconnected("a", 1.0)
    assert t.put(phone("b"), notes, 3.0) == ["family_in_use"]  # en la gracia sigue siendo suya
    assert t.put(phone("b"), notes, 10.0) == []  # pasada la gracia, libre
    assert t.catalog_of("a") is None


def test_a_household_family_stays_reserved_for_its_last_owner_after_the_grace():
    t = owned("tele")
    t.put(mk("tele"), cat(), 0.0)
    t.disconnected("tele", 1.0)
    # pasada la gracia (y mucho después: una noche) otra pantalla del hogar no se la queda
    for now in (10.0, 3600.0, 86_400.0):
        assert t.refusal(mk("sala"), "tv", now) == "family_in_use"
        assert t.put(mk("sala"), cat(), now) == ["family_in_use"]
    assert t.provider_of("tv_power", 86_400.0) is None  # pero la tele caído no sirve nada
    assert t.device_count(86_400.0) == 0 and t.snapshot(86_400.0) == []
    assert t.catalog_of("tele", 86_400.0) is None
    # vuelve la misma tele: recupera la familia sin aviso
    assert t.put(mk("tele"), cat(), 90_000.0) == []
    assert t.provider_of("tv_power", 90_000.0)[0].id == "tele"


def test_a_retired_owner_leaves_the_household_family_vacant():
    t = owned("tele")
    t.put(mk("tele"), cat(), 0.0)
    t.disconnected("tele", 1.0)
    assert t.put(mk("sala"), cat(), 100.0) == ["family_in_use"]
    t.release("tele")  # retirada (`device_retired`)
    assert t.owner_of("tv") is None and t.owners() == {"tv": None}
    assert t.refusal(mk("sala"), "tv", 101.0) == "family_in_use"  # nadie la toma sola
    assert t.put(mk("sala"), cat(), 101.0) == ["family_in_use"]
    assert t.provider_of("tv_power", 101.0) is None
    t.load({"tv": None}, {})  # tras reiniciar, sigue vacante
    assert t.put(mk("sala"), cat(), 102.0) == ["family_in_use"]
    t.assign("tv", "sala")
    assert t.put(mk("sala"), cat(), 103.0) == []
    assert t.provider_of("tv_power", 103.0)[0].id == "sala"


def test_the_owner_of_a_household_family_survives_a_restart():
    # Tras reiniciar el gateway, lo guardado (`load`) manda: otra pantalla que llegue antes que la
    # tele no se la queda.
    t = ToolCatalog()
    t.load({"tv": "tele"}, {})
    assert t.put(mk("sala"), cat(), 0.0) == ["family_in_use"]
    assert t.put(mk("tele"), cat(), 1.0) == []
    assert t.provider_of("tv_power", 1.0)[0].id == "tele"


def test_an_admin_reassigns_a_household_family():
    t = owned("tele")
    n = []
    t.on_change = lambda: n.append(1)
    t.put(mk("tele"), cat(), 0.0)
    assert t.put(mk("sala"), cat(), 1.0) == ["family_in_use"]
    t.assign("tv", "sala")
    assert t.provider_of("tv_power", 1.0) is None  # la anterior deja de servirla al momento
    assert t.put(mk("tele"), cat(), 2.0) == ["family_in_use"]  # y no la recupera sola
    assert t.put(mk("sala"), cat(), 2.0) == []
    assert t.provider_of("tv_power", 2.0)[0].id == "sala"
    t.assign("tv", None)  # libre = vacante: nadie la toma hasta que un admin la asigne
    assert t.owner_of("tv") is None
    assert t.provider_of("tv_power", 2.0) is None
    assert t.put(mk("tele"), cat(), 3.0) == ["family_in_use"] and t.owner_of("tv") is None
    assert len(n) >= 4  # cada cambio reenvía el catálogo


def test_note_owner_never_overrides_an_admin_choice():
    t = ToolCatalog()
    t.assign("tv", "sala")
    t.note_owner("tv", "tele")  # un «primero que llega» que se guardó antes que la asignación
    assert t.owner_of("tv") == "sala"


def test_a_disabled_tool_is_marked_but_still_listed():
    t = owned("tele")
    n = []
    t.put(mk("tele"), cat(), 0.0)
    t.on_change = lambda: n.append(1)
    t.set_enabled("tele", "tv_power", False)
    assert n == [1]  # se reenvía al plugin
    _, spec, _ = t.provider_of("tv_power", 0.0)
    assert spec.enabled is False
    assert {s.name: s.enabled for _, s, _ in t.snapshot(0.0)} == {"tv_netflix": True, "tv_power": False}
    assert {s.name: s.enabled for s in t.catalog_of("tele").tools} == {"tv_netflix": True, "tv_power": False}
    t.put(mk("tele"), cat(), 1.0)  # redeclarar no la reactiva
    assert t.provider_of("tv_power", 1.0)[1].enabled is False
    t.set_enabled("tele", "tv_power", True)
    assert t.provider_of("tv_power", 1.0)[1].enabled is True


def test_disabled_tools_are_loaded_and_released():
    t = ToolCatalog()
    t.load({"tv": "tele"}, {"tele": {"tv_power"}})
    t.put(mk("tele"), cat(), 0.0)
    assert t.provider_of("tv_power", 0.0)[1].enabled is False
    t.release("tele")
    t.assign("tv", "tele")  # retirarla la deja vacante; aquí solo importan las desactivadas
    t.put(mk("tele"), cat(), 1.0)
    assert t.provider_of("tv_power", 1.0)[1].enabled is True


# --- level: el suelo del gateway ---


def _level(name, **kw):
    k = {"family": "tv", "tools": [tool(name, **kw)]}
    return parse_catalog(k, {"tv": frozenset({name})}).tools[0].level


def test_a_5_3_catalog_without_level_keeps_working():
    # Una tele 5.3 no manda `level`: sus herramientas conocidas valen su suelo (`operate`).
    assert [t.level for t in cat().tools] == ["operate", "operate"]  # tv_netflix, tv_power
    assert _level("tv_volume") == "operate"
    assert _level("tv_volume", level=None) == "operate"
    assert _level("tv_screenshot") == "sensitive"  # y las que tienen suelo más alto, el suyo


def test_a_new_tool_without_floor_or_level_is_sensitive():
    # ADR §2.6: lo que el gateway no conoce no se abre al agente por omisión.
    assert _level("tv_x") == "sensitive"
    assert _level("tv_x", level=None) == "sensitive"
    assert _level("tv_x", level="operate") == "operate"  # si lo declara, vale lo declarado


def test_every_tool_of_the_tv_plugin_has_a_floor():
    # Los 27 nombres de `fogar-openclaw` 0.1.0 (`src/families.ts`): una sin suelo quedaría
    # `sensitive` y la tele dejaría de funcionar para el agente.
    from fogar_gateway.services.tools.catalog import TOOL_FLOORS

    plugin_tv = [
        "tv_state", "tv_open", "tv_open_app", "tv_netflix", "tv_youtube", "tv_nav", "tv_media",
        "tv_volume", "tv_power", "tv_source", "tv_channel", "tv_spotify", "tv_key", "tv_type",
        "tv_links", "tv_click_text", "tv_click_at", "tv_screenshot", "tv_present", "tv_show_html",
        "tv_update", "tv_close", "tv_toast", "tv_activity", "tv_idle", "tv_admin_link", "tv_events",
    ]
    assert len(plugin_tv) == 27
    assert [n for n in plugin_tv if n not in TOOL_FLOORS] == []
    assert set(TOOL_FLOORS) == set(plugin_tv)


@pytest.mark.parametrize("declared", ["read", "operate", None, "nonsense", 3, ["manage"], True])
def test_the_device_never_lowers_the_floor(declared):
    kw = {} if declared is None else {"level": declared}
    assert _level("tv_screenshot", **kw) == "sensitive"
    assert _level("tv_admin_link", **kw) == "manage"


def test_effective_level_is_the_max_of_declared_and_floor():
    assert _level("tv_state", level="manage") == "manage"  # puede subir
    assert _level("tv_volume", level="read") == "operate"  # el suelo de la tele manda
    assert _level("tv_x", level="read") == "read"
    assert _level("tv_x", level="sensitive") == "sensitive"


@pytest.mark.parametrize("declared", ["", "admin", "OPERATE", 1, 0, False, {}, [], ["read"]])
def test_an_unknown_level_is_sensitive(declared):
    assert _level("tv_x", level=declared) == "sensitive"
    assert _level("tv_volume", level=declared) == "sensitive"


def test_tv_floors_table():
    from fogar_gateway.services.tools.catalog import TOOL_FLOORS

    for name in ("tv_state", "tv_events", "tv_activity", "tv_links"):
        assert TOOL_FLOORS[name] == "read"
    for name in ("tv_screenshot", "tv_show_html", "tv_click_at", "tv_click_text"):
        assert TOOL_FLOORS[name] == "sensitive"
    assert TOOL_FLOORS["tv_admin_link"] == "manage"
    for name in ("tv_volume", "tv_type", "tv_open"):
        assert TOOL_FLOORS[name] == "operate"


def test_confirm_does_not_change_the_level():
    # `confirm` la deja desactivada (policy), no sube ni baja el nivel
    assert _level("tv_volume", confirm=True) == "operate"
    assert _level("tv_x", confirm=True, level="read") == "read"
