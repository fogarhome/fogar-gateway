"""Global test fixtures shared across unit and integration tests."""

import os
import tempfile

# Antes del primer import de fogar_gateway: Settings lee <base>/config.env al importarse, y la
# suite no debe leer ni crear nada en el ~/.fogar-gateway real (M14c). Los subprocesos lo heredan.
os.environ["FOGAR_GATEWAY_HOME"] = tempfile.mkdtemp(prefix="fogar-gw-tests-")
# Ni la suite ni sus subprocesos anuncian nada en la LAN (#472); test_mdns.py lo prueba con fakes.
os.environ["MDNS_ANNOUNCE"] = "off"

import pytest
from starlette.testclient import TestClient

from fogar_gateway.main import app


@pytest.fixture(autouse=True)
def _disable_single_process_lock(monkeypatch):
    """Los tests crean varias apps en un mismo proceso y flock entra en conflicto con otro
    open() del mismo fichero aunque sea del mismo proceso (M6f, #218). Además evita crear
    data/gateway.lock en el checkout. Los tests del guard lo reactivan explícitamente."""
    from fogar_gateway.core.config import settings

    monkeypatch.setattr(settings, "SINGLE_PROCESS_LOCK", False)
    # Hermético: una clave real en el entorno del desarrollador no debe filtrarse a los tests.
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", None)


@pytest.fixture(autouse=True)
def _no_recovery_window(monkeypatch):
    """La ventana en la que OpenClaw restaura su cola tras reiniciarse: con 0, lo que
    `pendingInputs` no lista al reconectar falla en el acto (RECOVERY_WINDOW_S)."""
    monkeypatch.setattr("fogar_gateway.services.channel.RECOVERY_WINDOW_S", 0.0)


@pytest.fixture(autouse=True)
def _reset_gateway_stats():
    """Los contadores globales (#219) no deben filtrarse entre tests."""
    from fogar_gateway.services.stats import gateway_stats

    gateway_stats.reset()
    yield
    gateway_stats.reset()


@pytest.fixture(autouse=True)
def _reset_vocabulary_learning():
    """Whether the transcriber has the candidates endpoint, and the per-person locks of the
    learning, are per process (G2): they must not leak between tests. (The dictations waiting
    for their message live in `app.state.vocabulary_pairing`: one per app.)"""
    from fogar_gateway.services import transcriber_candidates, vocabulary_learning

    transcriber_candidates.client.reset()
    vocabulary_learning._locks.clear()
    yield
    transcriber_candidates.client.reset()
    vocabulary_learning._locks.clear()


@pytest.fixture(autouse=True)
def _reset_audit_state():
    """El límite de filas de deny por actor y minuto y los contadores de la auditoría son de
    proceso: no deben filtrarse entre tests."""
    from fogar_gateway.services import audit

    audit.counters.clear()
    audit._deny_counts.clear()
    audit._deny_minute = 0
    audit._suppressed = 0
    from fogar_gateway.services.authz import policy_errors

    policy_errors.clear()


@pytest.fixture
def test_client():
    """FastAPI TestClient con lifespan (conecta/cierra db_client)."""
    with TestClient(app) as client:
        yield client


# #425: una vez pytest se quedó parado 32 min a 0 % de CPU. `timeout = 60` (pytest-timeout) ya
# corta cada test, así que fue fuera de uno: al recoger, al cerrar la sesión o al salir el
# intérprete esperando un hilo no daemon. Si tras el fin de la sesión el proceso no acaba en
# EXIT_WATCHDOG_S, se vuelcan las trazas de todos los hilos y sale con error en vez de colgarse
# en silencio.
EXIT_WATCHDOG_S = 120


def pytest_unconfigure(config):
    import faulthandler
    import sys

    faulthandler.dump_traceback_later(EXIT_WATCHDOG_S, exit=True, file=sys.__stderr__)
