"""La configuración de un OpenClaw, en memoria: lo que `services/agent_setup.py` lee y escribe, con las
reglas vistas en el de verdad (2026.12.18): `config.patch` mezcla, rechaza un `baseHash` viejo y quitar
elementos de una lista sin `replacePaths`."""

import copy
import json

from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from fogar_gateway.services.openclaw.closed_agents import valid_patch
from fogar_gateway.services.openclaw.models import GatewayInfo


def rejected() -> OrchestratorRequestError:
    return OrchestratorRequestError("orchestrator_error", upstream_code="INVALID_REQUEST")


def down() -> OrchestratorRequestError:
    return OrchestratorRequestError("orchestrator_unavailable")


class FakeConfigOpenClaw:
    def __init__(self, entries: dict | None = None) -> None:
        self.config = {
            "agents": {
                "defaults": {"model": {"primary": "claude/uno"}},
                "entries": {"main": {"model": "claude/dos"}} if entries is None else entries,
            },
            "tools": {"sessions": {"visibility": "agent"}, "elevated": {"enabled": True}},
        }
        self.version = 1
        self.up = True
        self.applied = True
        self.offered = ["web_search", "tv_play"]
        self.patches: list[dict] = []
        self.before_patch = None  # alguien cambia algo justo antes de escribir
        self.erased: list[str | None] = []  # la carpeta que se llevó cada `agents.delete`
        self.burned: set[str] = set()  # borrados del todo: OpenClaw no los deja crear otra vez
        self.unfinished: dict[str, str | None] = {}
        self.stuck = False
        self.after_erase: Exception | None = None  # borrado, pero la respuesta no llega
        self.after_patch: Exception | None = None  # guardado, pero la respuesta es un error
        self.gateway_info = GatewayInfo("main", 0, 0, ["main"], ["operator.admin"])

    @property
    def entries(self) -> dict:
        return self.config["agents"]["entries"]

    def touch(self, **entries) -> None:
        self.entries.update(entries)
        self.version += 1

    async def request(self, method: str, params: dict, timeout: float = 10.0) -> dict:
        if not self.up:
            raise down()
        return copy.deepcopy(getattr(self, "_" + method.replace(".", "_"))(params))

    def _config_get(self, _: dict) -> dict:
        v = f"h{self.version}"
        return {"config": self.config, "hash": v, "path": "/srv/oc/openclaw.json",
                "configRevisionHash": v, "appliedConfigHash": v if self.applied else "h0"}

    def _agents_list(self, _: dict) -> dict:
        return {"defaultId": self.gateway_info.default_agent_id, "agents": [{"id": a} for a in self.entries]}

    def _agents_delete(self, params: dict) -> dict:
        assert params["deleteFiles"] is True
        agent = params["agentId"]
        if agent in self.entries:  # lo primero, su entrada; el id queda quemado
            self.version += 1
            self.burned.add(agent)
            self.unfinished[agent] = self.entries.pop(agent).get("workspace")
        if agent not in self.unfinished:
            raise rejected()
        if self.stuck:  # algo no se deja borrar: repetir la orden lo retoma
            raise down()
        self.erased.append(self.unfinished.pop(agent))
        if self.after_erase is not None:
            error, self.after_erase = self.after_erase, None
            raise error
        return {"ok": True, "agentId": params["agentId"], "removed": [], "failed": []}

    def _sessions_create(self, _: dict) -> dict:
        return {"ok": True}

    def _tools_effective(self, _: dict) -> dict:
        return {"groups": [{"tools": [{"id": t} for t in self.offered]}]}

    def _config_patch(self, params: dict) -> dict:
        assert valid_patch(params)
        if self.before_patch is not None:
            change, self.before_patch = self.before_patch, None
            change()
        if params["baseHash"] != f"h{self.version}":
            raise rejected()
        change = json.loads(params["raw"])
        if self.burned & set((change.get("agents") or {}).get("entries") or {}):
            raise rejected()
        self.config = _merge(self.config, change, "", params.get("replacePaths", []))
        self.version += 1
        self.patches.append(change)
        if self.after_patch is not None:
            error, self.after_patch = self.after_patch, None
            raise error
        return {}


def _lists(value, path: str) -> list[str]:
    if isinstance(value, list):
        return [path]
    return [p for k, v in value.items() for p in _lists(v, f"{path}.{k}")] if isinstance(value, dict) else []


def _merge(old, new, path: str, replace: list[str]):
    if isinstance(new, dict):
        base = dict(old) if isinstance(old, dict) else {}
        for key, value in new.items():
            here = f"{path}.{key}".lstrip(".")
            if value is None:
                if set(_lists(base.pop(key, None), here)) - set(replace):
                    raise rejected()  # visto en 2026.12.22: también las listas de lo que se quita entero
            else:
                base[key] = _merge(base.get(key), value, here, replace)
        return base
    if isinstance(new, list) and isinstance(old, list) and set(old) - set(new) and path not in replace:
        raise rejected()
    return new
