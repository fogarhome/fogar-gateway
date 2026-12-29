"""La CLI habla con el gateway sin pasar por el proxy del entorno: el proxy no ve el X-Admin-Token.
Proxy falso en el loopback; token falso."""

import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

CLI_TOKEN = "TOKEN-FALSO-CLI-0123456789abcdef"


class _ProxyFalso(BaseHTTPRequestHandler):
    vistos: ClassVar[list[str]] = []

    def do_GET(self):
        _ProxyFalso.vistos.append(self.requestline + "\n" + str(self.headers))
        body = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_cli_debe_hablar_con_el_gateway_local_sin_pasar_por_el_proxy_del_entorno(tmp_path):
    """Atacante: quien opera (o escucha el camino hasta) el proxy HTTP del entorno de fogar-gw.
    Barrera: el X-Admin-Token solo va al gateway local (cli/app.py:_local_url, cli/verify.py usa
    trust_env=False). Daño: el token que lo puede todo llega en claro a otra máquina."""
    _ProxyFalso.vistos = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _ProxyFalso)
    threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
    try:
        # Proceso aparte: el opener se construye al importar el módulo, como en el fogar-gw real.
        codigo = (
            "from fogar_gateway.cli import api\n"
            "try:\n"
            f"    api.Api('http://127.0.0.1:9', {CLI_TOKEN!r}, timeout=5).request('GET', '/home/users')\n"
            "except api.ApiError:\n"
            "    pass\n"
        )
        entorno = {
            "PYTHONPATH": os.environ.get("PYTHONPATH", "/src/src:/src"),
            "HOME": str(tmp_path),
            "FOGAR_GATEWAY_HOME": str(tmp_path / "base"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "http_proxy": f"http://127.0.0.1:{srv.server_address[1]}",
        }
        r = subprocess.run([sys.executable, "-c", codigo], env=entorno, capture_output=True,
                           timeout=60, check=False)
        assert r.returncode == 0, r.stderr.decode(errors="replace")
    finally:
        srv.shutdown()
        srv.server_close()
    con_token = [v for v in _ProxyFalso.vistos if CLI_TOKEN in v]
    assert not con_token, f"la CLI mandó X-Admin-Token al proxy del entorno: {con_token[0]!r}"
