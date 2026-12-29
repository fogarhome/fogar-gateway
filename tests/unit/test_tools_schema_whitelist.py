"""El esquema que declara un aparato (PUT /tools/catalog) solo usa palabras clave de coste lineal y
pequeño: sin `$ref`, expresiones regulares, combinadores anidados ni `uniqueItems`, con topes de
propiedades, valores y profundidad. Validar los argumentos (hasta 64 KiB) nunca para el bucle de
eventos. `tv_tools_catalog.json` es el catálogo real de fogar-tv 1.2.0 (`buildCatalog()`)."""

import json
import time
from pathlib import Path

import pytest

from fogar_gateway.services.tools.catalog import (
    MAX_ARGS_BYTES,
    CatalogInvalid,
    _compact_len,
    parse_catalog,
    validate_args,
)

TV = json.loads((Path(__file__).parent.parent / "fixtures" / "tv_tools_catalog.json").read_text())
KNOWN = {"tv": frozenset(t["name"] for t in TV["tools"])}


def _body(schema: dict) -> dict:
    return {"family": "tv", "tools": [{"name": "tv_volume", "description": "volumen",
                                       "input_schema": schema}]}


def _refused(schema: dict) -> str:
    with pytest.raises(CatalogInvalid) as e:
        parse_catalog(_body(schema), KNOWN)
    assert e.value.field == "tools[0].input_schema"
    return e.value.error


def _obj(**props) -> dict:
    return {"type": "object", "properties": props}


def _bomb(k: int) -> dict:
    defs: dict = {"d0": {}}
    for i in range(1, k + 1):
        defs[f"d{i}"] = {"allOf": [{"$ref": f"#/$defs/d{i - 1}"}, {"$ref": f"#/$defs/d{i - 1}"}]}
    return {"type": "object", "$defs": defs, "allOf": [{"$ref": f"#/$defs/d{k}"}]}


def test_the_real_tv_catalog_is_accepted_unchanged():
    catalog = parse_catalog(TV, KNOWN)
    assert [t.input_schema for t in catalog.tools] == [t["input_schema"] for t in TV["tools"]]


@pytest.mark.parametrize("schema", [
    _obj(q={"type": "string", "pattern": "^(x+)+$"}),
    {"type": "object", "patternProperties": {"^(x+)+$": {}}},
    _bomb(3),
    {"type": "object", "$ref": "#"},
    {"type": "object", "$dynamicRef": "#x"},
    _obj(xs={"type": "array", "uniqueItems": True}),
    _obj(xs={"type": "array", "contains": {"type": "string"}}),
    {"type": "object", "allOf": [{}]},
    {"type": "object", "oneOf": [{}]},
    {"type": "object", "not": {}},
    {"type": "object", "if": {}, "then": {}},
    {"type": "object", "dependentSchemas": {"a": {}}},
    {"type": "object", "unevaluatedProperties": False},
    _obj(n={"type": "number", "multipleOf": 1e-300}),
    # anyOf: solo ramas sencillas, pocas y nunca dentro de algo que se repite
    _obj(a={"anyOf": [{"anyOf": [{}, {}]}, {}]}),
    _obj(a={"anyOf": [{"type": "object", "properties": {"b": {}}}, {}]}),
    _obj(a={"anyOf": [{"enum": [i]} for i in range(5)]}),
    {"type": "object", "properties": {"a": {}}, "anyOf": [{"required": ["a"]}]},
    _obj(a={"type": "object", "properties": {"b": {}}, "anyOf": [{"type": "object"}]}),
    _obj(xs={"type": "array", "items": {"anyOf": [{"type": "string"}, {"type": "null"}]}}),
    {"type": "object", "additionalProperties": {"anyOf": [{"type": "string"}, {}]}},
    # propertyNames: solo lo de una cadena, sin patrón
    _obj(d={"type": "object", "propertyNames": {"pattern": "^(x+)+$"}}),
    # topes
    _obj(a={"enum": list(range(33))}),
    _obj(a={"enum": [{"x": 1}]}),
    _obj(a={"const": [1, 2]}),
    {"type": "object", "properties": {f"p{i}": {} for i in range(33)}},
    {"type": "object", "required": [f"p{i}" for i in range(33)]},
    _obj(a=_obj(b=_obj(c=_obj(d=_obj(e=_obj(f={})))))),
])
def test_costly_keywords_are_refused(schema):
    assert _refused(schema) == "unsupported_keyword"


def test_keyword_names_as_property_names_are_fine():
    schema = _obj(pattern={"type": "string"}, **{"$ref": {"type": "string"}},
                  uniqueItems={"type": "boolean"}, allOf={"type": "number"})
    assert parse_catalog(_body(schema), KNOWN).tools[0].input_schema == schema


def test_six_levels_fit():
    schema = _obj(a=_obj(b=_obj(c=_obj(d=_obj(e={})))))
    assert parse_catalog(_body(schema), KNOWN).tools[0].input_schema == schema


def test_annotations_are_not_walked_as_schemas():
    schema = _obj(a={"type": "string", "default": {"pattern": "x"}, "examples": [{"$ref": "#"}],
                     "description": "pattern", "format": "uri", "$comment": "x",
                     "deprecated": False, "readOnly": True})
    assert parse_catalog(_body(schema), KNOWN).tools[0].input_schema == schema


def _fill(make) -> dict:
    lo, hi = 1, 200_000
    while lo < hi:
        mid = (lo + hi + 1) // 2
        lo, hi = (mid, hi) if _compact_len(make(mid)) <= MAX_ARGS_BYTES else (lo, mid - 1)
    return make(lo)


def _slowest(schema: dict, args: dict) -> float:
    schema = parse_catalog(_body(schema), KNOWN).tools[0].input_schema
    best = float("inf")
    for _ in range(3):  # la mejor de tres: en CI, otra cosa en la misma máquina no cuenta
        t0 = time.perf_counter()
        validate_args(schema, args)
        best = min(best, time.perf_counter() - t0)
    return best


WIDE = {f"p{i}": {"enum": [f"v{j}" for j in range(32)]} for i in range(32)}


@pytest.mark.parametrize(("schema", "make"), [
    # lo más caro que se admite, con los 64 KiB de argumentos que se admiten
    (_obj(xs={"type": "array", "items": {"type": "object", "properties": WIDE,
                                          "required": list(WIDE)}}),
     lambda n: {"xs": [{p: "v31" for p in WIDE}] * n}),
    (_obj(xs={"type": "array", "items": {"type": "object", "properties": WIDE}}),
     lambda n: {"xs": [{}] * n}),
    (_obj(xs={"type": "array", "items": {"enum": [f"v{j}" for j in range(32)]}}),
     lambda n: {"xs": ["v31"] * n}),
    (_obj(xs={"type": "array", "items": {"type": "array", "items": {"type": "array"}}}),
     lambda n: {"xs": [[[]]] * n}),
    (_obj(d={"type": "object", "propertyNames": {"type": "string", "maxLength": 64},
             "additionalProperties": {"type": "integer"}}),
     lambda n: {"d": {f"k{i}": i for i in range(n)}}),
])
def test_the_costliest_accepted_schema_validates_fast(schema, make):
    # Dos validaciones por llamada; el bucle no debe quedarse sin atender más de unas décimas.
    assert _slowest(schema, _fill(make)) < 0.5
