"""Lo que dice dónde está una persona (la distancia a casa, la habitación por Bluetooth, el trayecto
desde su posición) cuenta como personal, igual que su rastreador: ni el panel ni el agente lo ven."""

import pytest

from fogar_gateway.services.ha.model import is_personal


@pytest.mark.parametrize("platform", [
    "proximity", "bermuda", "private_ble_device", "ibeacon", "mqtt_room",
    "waze_travel_time", "google_travel_time", "here_travel_time",
])
def test_location_integrations_are_personal(platform):
    assert is_personal({"domain": "sensor", "platform": platform})


def test_a_plain_sensor_is_not():
    assert not is_personal({"domain": "sensor", "platform": "hue"})
