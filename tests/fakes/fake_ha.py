"""Home Assistant falso al otro lado del túnel `ha_ws` (#462, I2).

Se conecta como `send` de `HomeAssistantHome.tunnel_opened` y contesta cada orden con
`home.on_text(owner, "ha_ws", {...})` en la siguiente vuelta del bucle, como haría el
túnel. Los datos son fijos y se pueden cambiar en `fake.data` antes de cada orden.
Una orden sin datos (`call_service`, I3) se contesta con éxito y `result: null`.
"""

import asyncio
import copy
from collections import Counter
from typing import Any

T0 = "2026-11-30T10:00:00+00:00"


def default_data() -> dict[str, Any]:
    return {
        "config/floor_registry/list": [
            {"floor_id": "baja", "name": "Planta baja", "level": 0, "icon": None, "aliases": []},
        ],
        "config/area_registry/list": [
            {
                "area_id": "salon", "name": "Salón", "floor_id": "baja", "icon": "mdi:sofa",
                "aliases": ["Sala"],
            },
            {"area_id": "cocina", "name": "Cocina", "floor_id": "baja", "icon": None},
        ],
        "config/device_registry/list": [
            {
                "id": "dev1",
                "name": "Bombilla",
                "name_by_user": "Lámpara del salón",
                "area_id": "salon",
                "manufacturer": "Signify",
                "model": "LCA001",
            },
        ],
        "config/entity_registry/list": [
            {
                "entity_id": "light.lampara",
                "platform": "hue",
                "name": None,
                "original_name": "Bombilla original",
                "device_id": "dev1",
                "area_id": None,
                "labels": ["luces"],
                "hidden_by": None,
                "disabled_by": None,
                "entity_category": None,
            },
            {
                "entity_id": "sensor.temperatura",
                "name": "Temperatura cocina",
                "original_name": None,
                "device_id": None,
                "area_id": "cocina",
                "labels": [],
                "hidden_by": "user",
                "disabled_by": None,
                "entity_category": "diagnostic",
            },
            {
                "entity_id": "switch.apagado",
                "name": "Enchufe deshabilitado",
                "device_id": None,
                "area_id": None,
                "labels": [],
                "hidden_by": None,
                "disabled_by": "user",
                "entity_category": None,
            },
            {
                "entity_id": "sensor.solo_registro",
                "name": None,
                "original_name": "Solo registro",
                "device_id": None,
                "area_id": None,
                "labels": [],
                "hidden_by": None,
                "disabled_by": None,
                "entity_category": None,
            },
        ],
        # Aliases are not in `list`: HA only gives them in the extended entries.
        "config/entity_registry/get_entries": {
            "light.lampara": {"entity_id": "light.lampara", "aliases": ["Luz del salón", None, " "]},
            "sensor.temperatura": {"entity_id": "sensor.temperatura", "aliases": []},
        },
        "config/label_registry/list": [
            {"label_id": "luces", "name": "Luces", "color": "amber", "icon": None},
        ],
        "get_states": [
            {
                "entity_id": "light.lampara",
                "state": "on",
                "attributes": {
                    "friendly_name": "Lámpara amigable",
                    "brightness": 200,
                    "color_mode": "brightness",
                    "entity_picture": "/api/camera_proxy/x?token=secreto",
                    "access_token": "secreto",
                },
                "last_changed": T0,
                "last_updated": T0,
            },
            {
                "entity_id": "sensor.temperatura",
                "state": "21.5",
                "attributes": {
                    "friendly_name": "Temp",
                    "unit_of_measurement": "°C",
                    "device_class": "temperature",
                    "state_class": "measurement",
                },
                "last_changed": T0,
                "last_updated": T0,
            },
            {
                "entity_id": "switch.apagado",
                "state": "off",
                "attributes": {},
                "last_changed": T0,
                "last_updated": T0,
            },
            {
                "entity_id": "sun.huerfano",
                "state": "above_horizon",
                "attributes": {"friendly_name": "Sol huérfano"},
                "last_changed": T0,
                "last_updated": T0,
            },
        ],
        "homeassistant/expose_entity/list": {
            "exposed_entities": {
                "light.lampara": {"conversation": True},
                "sensor.temperatura": {"conversation": False},
            }
        },
    }


class FakeHa:
    def __init__(self, home: Any, owner: object | None = None) -> None:
        self.home = home
        self.owner = owner if owner is not None else object()
        self.data = default_data()
        self.received: list[dict] = []
        self.requests: Counter[str] = Counter()
        self.subs: dict[str, int] = {}
        self._held: set[str] = set()
        self._held_replies: dict[str, list[dict]] = {}
        self._fail: dict[str, tuple[str, int]] = {}

    # Lado del gateway

    async def send(self, msg: dict) -> None:
        assert msg.get("type") == "ha_ws", msg
        payload = msg["payload"]
        self.received.append(payload)
        command = payload["type"]
        self.requests[command] += 1
        if command == "subscribe_events":
            self.subs[payload["event_type"]] = payload["id"]
        reply: dict
        failing = self._fail.get(command)
        if failing is not None:
            code, times = failing
            if times <= 1:
                del self._fail[command]
            else:
                self._fail[command] = (code, times - 1)
            reply = {
                "id": payload["id"],
                "type": "result",
                "success": False,
                "error": {"code": code, "message": "texto de HA que nunca sale"},
            }
        else:
            reply = {
                "id": payload["id"],
                "type": "result",
                "success": True,
                "result": copy.deepcopy(self.data.get(command)),
            }
        if command in self._held:
            self._held_replies.setdefault(command, []).append(reply)
            return
        asyncio.get_running_loop().call_soon(self.deliver, reply)

    # Lado de HA

    def open(self, ha_version: str | None = "2026.11.2") -> None:
        self.home.tunnel_opened(self.owner, ha_version, self.send)

    def deliver(self, payload: dict) -> None:
        self.home.on_text(self.owner, "ha_ws", {"type": "ha_ws", "payload": payload})

    def hold(self, command: str) -> None:
        self._held.add(command)

    def release(self, command: str) -> None:
        self._held.discard(command)
        for reply in self._held_replies.pop(command, []):
            self.deliver(reply)

    def fail(self, command: str, code: str, times: int = 1) -> None:
        self._fail[command] = (code, times)

    def emit(self, event_type: str, data: dict) -> None:
        self.deliver(
            {
                "id": self.subs[event_type],
                "type": "event",
                "event": {"event_type": event_type, "data": data, "origin": "LOCAL"},
            }
        )

    def emit_state(
        self, entity_id: str, new_state: dict | None, old_state: dict | None = None
    ) -> None:
        if new_state is not None:
            new_state = {"entity_id": entity_id, **new_state}
        self.emit(
            "state_changed",
            {"entity_id": entity_id, "old_state": old_state, "new_state": new_state},
        )

    def emit_registry_updated(self, kind: str) -> None:
        self.emit(f"{kind}_registry_updated", {"action": "update"})
