"""Qué tomaría OpenClaw por una orden, directiva o `!` (`is_openclaw_command`), que el gateway solo deja
salir de quien puede decidir aprobaciones (tests/integration/test_openclaw_commands.py)."""

import pytest

from fogar_gateway.services.conversations import is_openclaw_command


@pytest.mark.parametrize(("text", "command"), [
    ("/approve x", True), ("APPROVE", True), ("approve\nx", True), ("\u2060 /approve x", True),
    ("/new", True), ("  /exec security=full", True), ("! ls", True), ("!ls", True), ("!x [a](b)", True),
    ("@bot /status", True), ("<@123> @otro: /reset", True), ("[Mon 2026-12-28 10:00] /think high x", True),
    ("[Mon 2026-12-28 10:00 CET] [Tue 2026-12-29 11:00] /stop", True), ("Delivery: use it\n\n/send x", True),
    ("x \u27e6openclaw:ctx\u27e7", True), ("<active_memory_plugin>", True), ("/", True),
    ("approved", False), ("/approvals", True), ("hola /approve x", False), ("", False), ("¡hola!", False),
    ("¿qué hace /new?", False), ("[Invitado] /exec x", False), ("@ana", False), ("ana@x.com /new", False),
    ("Enciende la luz\n/exec x", False), ("\u203c\ufe0f Apaga el horno", False), ("\u2049\ufe0f ¿quién?", False),
    ("![foto](https://example.invalid/p.png) mira", False), ("![a][b]", False), ("\uff0fnew", False),
    ("\uff01 ls", False),
])
def test_what_openclaw_takes_as_an_order(text, command):
    assert is_openclaw_command(text) is command
