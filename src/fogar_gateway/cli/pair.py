"""`fogar-gw pair`: abre un código de emparejamiento y espera a que un cliente lo use (#317).

El cliente escribe el código en su pantalla de emparejamiento y llama a `POST /pair`; aquí se fija
cómo se comportará (agente, voz…), igual que con `clients add`.
"""

import time
from datetime import datetime
from typing import Any

import click

from fogar_gateway.cli import api
from fogar_gateway.cli.clients import HA_SCOPES, HOUSEHOLD_SCOPES, set_values
from fogar_gateway.cli.output import ACCENT, MUTED, Out
from fogar_gateway.services.scopes import CONVERSATIONS_WRITE, HA, HA_BRIDGE

POLL_S = 1.0
# `/system/access` con la caché vacía sondea cada vía (el panel le da 20 s); los 5 s de la CLI no bastan.
ACCESS_TIMEOUT_S = 20.0


def _sleep(seconds: float) -> None:
    time.sleep(seconds)  # aparte para que los tests no esperen


def _usable_for_ha(r: dict[str, Any]) -> bool:
    """Una vía por la que llega la integración de HA (#481): como `access._rank`, pero sin `protected`
    (un Cloudflare Access delante no lo atraviesa la integración)."""
    if r.get("kind") == "public":
        return r.get("status") == "ok"
    return r.get("status") not in ("unreachable", "other_gateway", "conflict")


def _ha_address(client: api.Api) -> tuple[str | None, bool, bool]:
    """(dirección que se escribe en Home Assistant, ¿también está en «Descubiertos»?, ¿solo queda el serve
    antiguo en el puerto del gateway?) (#481). La dirección es la primera vía utilizable en el orden de
    `/system/access`. Solo lee; si no se puede leer, (None, False, False)."""
    timeout, client.timeout = client.timeout, ACCESS_TIMEOUT_S
    try:
        routes = client.request("GET", "/system/access")["routes"]
        # el serve antiguo en el 8004 (#470) sale como `conflict`; si hay uno nuevo, ya no importa
        old_serve = (any(r.get("status") == "conflict" for r in routes)
                     and not any(r.get("kind") == "tailscale_https" and _usable_for_ha(r) for r in routes))
        rec = next((r for r in routes if _usable_for_ha(r)), None)
        if rec is None:
            return None, False, old_serve
        address = str(rec["url"]).rstrip("/")
        if rec["kind"] != "lan":  # el mDNS no cruza la tailnet: «Descubiertos» solo vale en la LAN
            return address, False, old_serve
    except (api.ApiError, KeyError, TypeError, AttributeError):  # otra versión del gateway: sin dirección
        return None, False, False
    finally:
        client.timeout = timeout
    try:
        mdns = client.request("GET", "/system/state").get("mdns", {}).get("state")
    except (api.ApiError, AttributeError):  # solo se omite «o búscalo en Descubiertos»
        return address, False, old_serve
    return address, mdns == "announced", old_serve


def _ha_replaced(client: api.Api) -> list[str]:
    """Los nombres de los puentes de Home Assistant emparejados ahora (`ha` con `homeassistant:bridge`):
    emparejar uno nuevo los sustituye (solo hay un puente vivo). Solo lee; si no se puede leer, []."""
    try:
        return [str(d["name"]) for d in client.request("GET", "/home/devices")
                if d.get("client_type") == HA and d.get("user_id") is None
                and HA_BRIDGE in (d.get("scopes") or [])]
    except (api.ApiError, KeyError, TypeError, AttributeError):  # otra versión del gateway: sin aviso
        return []


@click.command()
@click.option("--name", help="Nombre del cliente. Si no se da, lo propone el cliente.")
@click.option("--type", "client_type", help="Tipo: ha, esp32, web, app o screen.")
@click.option("--agent", help="Agente por defecto.")
@click.option("--allowed-agent", "allowed", multiple=True, help="Agente permitido (repetible).")
@click.option("--scope", "scopes", multiple=True, type=click.Choice(HOUSEHOLD_SCOPES),
              help="Permiso que se le concede (repetible; home:control deja actuar sobre la "
                   "casa). Sin ninguno, conversations:write; con --type ha, los permisos del "
                   "puente de Home Assistant, y los que des se añaden a esos.")
@click.option("--set", "sets", multiple=True, metavar="FIELD=TEXT|FIELD:=JSON",
              help="Cualquier otro campo del cliente (voz, turno…). Con := el valor va como JSON.")
@click.option("--no-wait", is_flag=True, help="Enseña el código y termina, sin esperar.")
@click.pass_context
def pair(
    ctx: click.Context,
    name: str | None,
    client_type: str | None,
    agent: str | None,
    allowed: tuple[str, ...],
    scopes: tuple[str, ...],
    sets: tuple[str, ...],
    no_wait: bool,
) -> None:
    """Abre un código para que un cliente se dé de alta solo."""
    from fogar_gateway.models.admin_schemas import ClientCreate

    body: dict[str, Any] = {}
    if name:
        body["name"] = name
    if client_type:
        body["client_type"] = client_type
    if agent:
        body["default_agent"] = agent
    if allowed:
        body["allowed_agents"] = list(allowed)
    if client_type == HA:  # el puente de HA necesita su scope (#457): lo pedido se suma, no lo sustituye
        body["scopes"] = list(dict.fromkeys((*HA_SCOPES, *scopes)))
    elif scopes:
        body["scopes"] = list(scopes)
    body.update(set_values(sets, set(ClientCreate.model_fields) - {"client_key", "scopes"}))

    out = Out(ctx.find_root().obj["json"])
    client = api.from_context(ctx)
    item = client.request("POST", "/home/pairing", body)
    code = item["code"]
    expires = datetime.fromisoformat(item["expires_at"]).astimezone().strftime("%H:%M")
    granted = item.get("template", {}).get("scopes") or [CONVERSATIONS_WRITE]
    if out.as_json:
        address = _ha_address(client)[0] if client_type == HA else None
        out.json({"id": item["id"], "code": code, "expires_at": item["expires_at"],
                  "scopes": granted, **({"address": address} if client_type == HA else {})})
        return
    out.message(f"{code[:3]} {code[3:]}", ACCENT)  # el código antes de consultar la dirección, que puede tardar
    out.message(f"Permisos que concede: {', '.join(granted)}.", MUTED)
    if client_type == HA:
        if names := _ha_replaced(client):
            out.message(f"Sustituye al Home Assistant emparejado ahora ({', '.join(names)}): "
                        "dejará de conectar.", ACCENT)
        address, discover, old_serve = _ha_address(client)
        if address:
            out.message(f"Dirección en Home Assistant: {address}"
                        f"{' o búscalo en Descubiertos' if discover else ''}", ACCENT)
        else:
            out.message("Sin dirección recomendable para Home Assistant: mira `fogar-gw access`.", MUTED)
        if old_serve:
            out.message("Tienes `tailscale serve` en el puerto del gateway: ejecuta `fogar-gw access setup` "
                        "para moverlo.", MUTED)
    if no_wait:
        out.message(f"Caduca a las {expires}.", MUTED)
        return
    try:
        # El nombre de la casa es solo para la frase: si no se lee (o la respuesta trae otra
        # forma), va sin él.
        try:
            home = client.request("GET", "/home")
        except api.ApiError:
            home = None
        casa = home.get("name") if isinstance(home, dict) else None
        casa = casa if isinstance(casa, str) else None
        con_casa = f" con la casa «{casa}»" if casa else ""
        out.message(
            f"Escríbelo en el cliente para emparejarlo{con_casa}. Caduca a las {expires}; "
            "Ctrl+C lo anula.",
            MUTED,
        )
        while True:
            _sleep(POLL_S)
            state = client.request("GET", f"/home/pairing/{item['id']}")
            if state["state"] == "used":
                out.message(f"Cliente «{state['client_name']}» emparejado (id {state['client_id'][:8]}).")
                return
            if state.get("burned"):  # failed attempts at /pair, not an admin (#340)
                raise api.ApiError(
                    "El código se ha quemado: alguien falló el canje varias veces en /pair y se "
                    "anularon todos los códigos abiertos. Si no has sido tú, mira `fogar-gw logs` "
                    "(origen del intento) y la auditoría (`GET /home/audit`, acción `pairing.burn`). "
                    "Abre otro con `fogar-gw pair`."
                )
            if state["state"] != "open":
                verb = "caducado" if state["state"] == "expired" else "sido anulado"
                raise api.ApiError(f"El código ha {verb}. Abre otro con `fogar-gw pair`.")
    except KeyboardInterrupt:
        _cancel(client, item["id"])
        raise api.ApiError("Código anulado.") from None
    except api.ApiError:
        _cancel(client, item["id"])  # nadie vigila ya el código: que no quede abierto
        raise


def _cancel(client: api.Api, pairing_id: str) -> None:
    try:
        client.request("DELETE", f"/home/pairing/{pairing_id}", accept=(404,))
    except api.ApiError:
        pass  # si el gateway no responde, el código caduca solo en 10 minutos
