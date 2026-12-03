"""Detección de vías: LAN, Tailscale (y serve) y Docker."""

import json
import time
from pathlib import Path

import pytest

from fogar_gateway import access
from fogar_gateway.access import (
    Route,
    in_docker,
    lan_route,
    recommend,
    serve_https_port,
    serve_port_owner,
    tailscale_routes,
)

DNS = "gh.tail1.ts.net."


def _serve(p: str = "443", proxy: str = "http://127.0.0.1:8004") -> dict:
    return {"TCP": {p: {"HTTPS": True}}, "Web": {f"gh.tail1.ts.net:{p}": {"Handlers": {"/": {"Proxy": proxy}}}}}


@pytest.fixture
def make_ts(tmp_path):
    def make(state: str = "Running", serve: dict | None = None) -> str:
        status = {"BackendState": state, "Self": {"DNSName": DNS}}
        script = tmp_path / "tailscale"
        script.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = serve ]; then cat <<\'EOF\'\n' + json.dumps(serve or {}) + "\nEOF\n"
            "else cat <<'EOF'\n" + json.dumps(status) + "\nEOF\nfi\n"
        )
        script.chmod(0o755)
        return str(script)

    return make


def test_tailscale_running_with_serve(make_ts):
    exe = make_ts(serve=_serve())
    assert [(r.kind, r.url, r.https) for r in tailscale_routes("0.0.0.0", 8004, exe)] == [
        ("tailscale_https", "https://gh.tail1.ts.net/", True),
        ("tailscale", "http://gh.tail1.ts.net:8004/", False),
    ]


def test_tailscale_serve_other_port(make_ts):
    routes = tailscale_routes("0.0.0.0", 8004, make_ts(serve=_serve("8443", "http://localhost:8004")))
    assert [(r.kind, r.url) for r in routes] == [
        ("tailscale_https", "https://gh.tail1.ts.net:8443/"),
        ("tailscale", "http://gh.tail1.ts.net:8004/"),  # #470: el HTTP del 8004 sigue por la tailnet
    ]


def test_tailscale_serve_points_elsewhere(make_ts):
    routes = tailscale_routes("0.0.0.0", 8004, make_ts(serve=_serve(proxy="http://127.0.0.1:3000")))
    assert [r.kind for r in routes] == ["tailscale"]


def test_tailscale_loopback_bind_only_serve(make_ts):
    routes = tailscale_routes("127.0.0.1", 8004, make_ts(serve=_serve()))
    assert [r.kind for r in routes] == ["tailscale_https"]


def test_tailscale_specific_bind_has_no_http_route(make_ts):
    assert tailscale_routes("192.168.1.5", 8004, make_ts()) == []
    routes = tailscale_routes("192.168.1.5", 8004, make_ts(serve=_serve()))
    assert [r.kind for r in routes] == ["tailscale_https"]


@pytest.mark.parametrize("state", ["Stopped", "NeedsLogin"])
def test_tailscale_not_running(make_ts, state):
    assert tailscale_routes("0.0.0.0", 8004, make_ts(state)) == []


def test_tailscale_hangs(tmp_path):
    script = tmp_path / "tailscale"
    script.write_text("#!/bin/sh\nsleep 10\n")
    script.chmod(0o755)
    t0 = time.monotonic()
    assert tailscale_routes("0.0.0.0", 8004, str(script)) == []
    assert time.monotonic() - t0 < 4


def test_tailscale_bad_json_or_failure(tmp_path):
    script = tmp_path / "tailscale"
    script.write_text("#!/bin/sh\necho no-json\n")
    script.chmod(0o755)
    assert access.tailscale_status(str(script)) is None
    script.write_text("#!/bin/sh\necho '{}'\nexit 1\n")
    assert access.tailscale_status(str(script)) is None


def test_tailscale_missing():
    assert tailscale_routes("0.0.0.0", 8004, "/nope/tailscale") == []


def test_serve_https_port_requires_https_listener():
    serve = _serve()
    serve["TCP"]["443"] = {"HTTPS": False}
    assert serve_https_port(serve, 8004) is None
    assert serve_https_port(None, 8004) is None


def test_lan_route_loopback_none():
    for host in ("127.0.0.1", "::1", "localhost"):
        assert lan_route(host, 8004) is None


def test_lan_route_ipv6():
    assert lan_route("fd00::5", 8004).url == "http://[fd00::5]:8004/"


def test_lan_route_all_interfaces(monkeypatch):
    monkeypatch.setattr(access, "lan_ip", lambda: "192.168.1.5")
    assert lan_route("0.0.0.0", 8004) == Route("lan", "http://192.168.1.5:8004/", False)
    monkeypatch.setattr(access, "lan_ip", lambda: None)
    assert lan_route("", 8004) is None


def test_route_as_dict():
    assert Route("lan", "u", False).as_dict() == {
        "kind": "lan", "url": "u", "https": False,
        "status": "sin_verificar", "detail": "", "recommended": False,
    }


def test_in_docker(tmp_path):
    assert not in_docker(str(tmp_path / "nope"))
    marker = tmp_path / ".dockerenv"
    marker.touch()
    assert in_docker(str(marker))


def _mi_servidor() -> dict:
    return json.loads((Path(__file__).parent.parent / "fixtures" / "tailscale_serve_mi_servidor.json").read_text())


def test_port_owner_sees_foreground_listener():
    js = _mi_servidor()
    assert serve_port_owner(js, 443) == "http://127.0.0.1:37921"
    assert serve_port_owner(js, 8443) == "http://127.0.0.1:8787"
    assert serve_port_owner(js, 8004) is None


def test_port_owner_unknown_when_unreadable():
    assert serve_port_owner(None, 8004) == "desconocido"


def test_serve_https_port_prefers_a_port_other_than_the_gateways():
    old, new = _serve("8004"), _serve("443")
    both = {"TCP": {**old["TCP"], **new["TCP"]}, "Web": {**old["Web"], **new["Web"]}}
    assert serve_https_port(both, 8004) == 443
    assert serve_https_port(old, 8004) == 8004


def test_serve_https_port_sees_foreground_serve():
    # un `tailscale serve` sin --bg vive en Foreground.*; serve_port_owner ya lo veía
    fg = {"Foreground": {"853bcdf8b838ebbc": _serve("443")}}
    assert serve_https_port(fg, 8004) == 443
    assert serve_https_port({**_serve("8004"), **fg}, 8004) == 443
    assert serve_https_port({"Foreground": {"x": _serve("443", "http://127.0.0.1:9")}}, 8004) is None


def test_own_serve_on_gateway_port_with_the_gateway_listening_is_a_normal_https_route(make_ts):
    # 5.2.1: tailscaled solo ocupa la IP de la tailnet; si el gateway escucha, arrancó bien
    routes = tailscale_routes("0.0.0.0", 8004, make_ts(serve=_serve("8004")), listening=True)
    assert [(r.kind, r.url, r.https, r.status) for r in routes] == [
        ("tailscale_https", "https://gh.tail1.ts.net:8004/", True, "sin_verificar")
    ]
    assert not any(r.status == "conflicto" for r in routes)


def test_own_serve_on_gateway_port_is_a_conflict_if_listening_cannot_be_checked(make_ts):
    routes = tailscale_routes("0.0.0.0", 8004, make_ts(serve=_serve("8004")), listening=False)
    assert [(r.kind, r.url, r.https, r.status) for r in routes] == [
        ("tailscale", "https://gh.tail1.ts.net:8004/", True, "conflicto")
    ]
    assert "`tailscale serve` ocupa el 8004" in routes[0].detail
    assert "puede impedir que el gateway arranque" in routes[0].detail


def test_two_serves_to_the_gateway_keep_the_new_route_and_mark_the_old_one(make_ts):
    old, new = _serve("8004"), _serve("443")
    both = {"TCP": {**old["TCP"], **new["TCP"]}, "Web": {**old["Web"], **new["Web"]}}
    routes = tailscale_routes("0.0.0.0", 8004, make_ts(serve=both))
    assert [(r.kind, r.url, r.status) for r in routes] == [
        ("tailscale_https", "https://gh.tail1.ts.net/", "sin_verificar"),
        ("tailscale", "https://gh.tail1.ts.net:8004/", "conflicto"),
    ]
    assert all(r.url != "http://gh.tail1.ts.net:8004/" for r in routes)


def test_two_serves_to_the_gateway_with_it_listening_have_no_conflict(make_ts):
    old, new = _serve("8004"), _serve("443")
    both = {"TCP": {**old["TCP"], **new["TCP"]}, "Web": {**old["Web"], **new["Web"]}}
    routes = tailscale_routes("0.0.0.0", 8004, make_ts(serve=both), listening=True)
    assert (routes[0].kind, routes[0].url, routes[0].status) == (
        "tailscale_https", "https://gh.tail1.ts.net/", "sin_verificar")
    assert not any(r.status == "conflicto" for r in routes)


def test_foreign_serve_on_gateway_port_is_a_conflict_too(make_ts):
    serve = _serve("8004")
    serve["Web"] = {k: {"Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}}} for k in serve["Web"]}
    for listening in (False, True):  # un serve ajeno es conflicto aunque el gateway escuche
        routes = tailscale_routes("0.0.0.0", 8004, make_ts(serve=serve), listening=listening)
        assert [(r.status, r.https) for r in routes] == [("conflicto", True)]
        assert "http://127.0.0.1:9999 ocupa el 8004" in routes[0].detail


def test_conflict_route_is_never_recommended():
    r = Route("tailscale", "https://x:8004/", True, "conflicto")
    assert not recommend([r])[0].recommended


def test_https_route_on_443_keeps_old_behaviour(make_ts):
    routes = tailscale_routes("0.0.0.0", 8004, make_ts(serve=_serve("443")))
    assert [(r.kind, r.url, r.status) for r in routes] == [
        ("tailscale_https", "https://gh.tail1.ts.net/", "sin_verificar"),
        ("tailscale", "http://gh.tail1.ts.net:8004/", "sin_verificar"),
    ]
