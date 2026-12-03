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


def test_last_declarer_wins_and_warns():
    t = ToolCatalog()
    a, b = mk("a"), mk("b")
    assert t.put(a, cat(), 0.0) == []
    assert t.put(b, cat(), 1.0) == ["family_taken_over"]
    c, _, up = t.provider_of("tv_power", 1.0)
    assert c.id == "b" and up
    assert t.catalog_of("a") is None or t.provider_of("tv_power", 1.0)[0].id == "b"
    assert t.put(b, cat(), 2.0) == []


def test_grace_window():
    t = ToolCatalog()
    t.put(mk(), cat(), 0.0)
    t.disconnected("c1", 10.0)
    c, spec, up = t.provider_of("tv_netflix", 14.9)
    assert c.id == "c1" and up is False
    assert [s[2] for s in t.snapshot(14.9)] == [False, False]
    assert t.provider_of("tv_netflix", 15.1) is None
    assert t.snapshot(15.1) == []
    t.put(mk(), cat(), 16.0)
    assert t.provider_of("tv_netflix", 16.0)[2] is True


def test_on_change_called():
    t = ToolCatalog()
    n = []
    t.on_change = lambda: n.append(1)
    t.put(mk(), cat(), 0.0)
    t.disconnected("c1", 1.0)
    t.drop("c1")
    assert len(n) == 3
    assert t.catalog_of("c1") is None


def test_on_change_failure_does_not_break():
    t = ToolCatalog()

    def boom():
        raise RuntimeError("x")

    t.on_change = boom
    t.put(mk(), cat(), 0.0)
    assert isinstance(t.catalog_of("c1"), DeviceCatalog)
