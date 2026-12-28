"""Lo personal de Home Assistant (`model.is_personal`) solo lo ve la máquina. `HomeAssistantHome.entities()`
y `.entity()` devuelven la copia entera, sin ese filtro (`snapshot()` sí lo aplica): cada función que las
lee está en `READERS` con dónde aplica la regla. Una nueva lo rompe hasta que alguien lo decide."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "fogar_gateway"

READERS = {
    "api/ha_control_routes.py::_entity": "lo usa put_policy, que comprueba is_personal para quien no es la máquina",
    "api/ha_control_routes.py::get_controls": "salta is_personal salvo para la máquina",
    "api/ha_control_routes.py::get_policies": "classifiable/unclassified y policies sin lo personal salvo la máquina",
    "services/ha/control.py::visible_entity": "not_found para lo personal salvo la máquina",
    "api/ha_rules_routes.py::_personal": "solo para saber qué reglas no enseñar a quien no es la máquina",
    "api/ha_rules_routes.py::get_reach": "salta is_personal salvo para la máquina, como get_controls",
    "services/ha/agent_tools.py::overview": "lee `_View`, que pasa cada entidad por `_visible` (quita lo personal)",
    "services/ha/agent_tools.py::search": "lee `_View`, que pasa cada entidad por `_visible` (quita lo personal)",
    "services/ha/agent_tools.py::_target": "lee `_View`, que pasa cada entidad por `_visible` (quita lo personal)",
}


def _readers() -> set[str]:
    found: set[str] = set()
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel == "services/ha/home.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in {"entities", "entity"}):
                    found.add(f"{rel}::{fn.name}")
    return found


def test_every_reader_of_the_whole_ha_copy_is_listed():
    found = _readers()
    assert found - READERS.keys() == set(), "lee la copia de HA sin filtro: ¿aplica is_personal?"
    assert READERS.keys() - found == set(), "ya no lee la copia: quítala de la lista"
