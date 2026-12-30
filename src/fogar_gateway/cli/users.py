"""`fogar-gw users …`: las personas del hogar, por la API /home/users (M20).

Con el `ADMIN_TOKEN` de la máquina: es también la recuperación (`reset-password`) cuando alguien
pierde la contraseña, la única forma de poner la de otra persona. La que pone es provisional: al
entrar, la persona elige la suya. Las contraseñas se piden ocultas o se leen de stdin, nunca como
argumento (no acaban en el historial de la shell).
"""

import sys
from typing import Any, get_args

import click

from fogar_gateway.cli import api
from fogar_gateway.cli.output import MUTED, Out, confirm
from fogar_gateway.services.scopes import ADMIN, MEMBER, OWNER, Role

ROLES = get_args(Role)
ROLE_NAMES = {OWNER: "dueño", ADMIN: "administrador", MEMBER: "miembro"}

COLUMNS = [
    ("USUARIO", "username"),
    ("NOMBRE", "display_name"),
    ("ROL", "role_name"),
    ("AGENTE", "agent_text"),
    ("PUEDE USAR", "allowed_text"),
    ("ACTIVO", "active_text"),
    ("CONTRASEÑA", "password_text"),
]
# Quien aún no ha elegido la suya (`must_change_password`): la puso otra persona.
PASSWORD_TEXT = {None: "suya", "at_login": "provisional", "from_device": "cambiarla en un aparato"}

SHARED_NOTE = ("* comparte agente con otra persona: su memoria es común aunque las conversaciones "
               "sean privadas.")


def _role(client: api.Api, ref: str) -> dict[str, Any]:
    """Lo que se manda para dar un rol: uno de serie o el id de uno propio (por su nombre)."""
    from fogar_gateway.cli.roles import find

    if ref not in ROLES:
        role = find(client, ref)
        if not role["builtin"]:
            return {"role": MEMBER, "role_id": role["id"]}
        ref = role["id"]
    # Quien tiene uno propio ya cuenta como `member`: hay que decir que lo deja.
    return {"role": ref, "role_id": None} if ref == MEMBER else {"role": ref}


def _agents(allow: tuple[str, ...], all_agents: bool) -> list[str] | None:
    if allow and all_agents:
        raise api.ApiError("--allow-agent y --all-agents no van juntos.", 2)
    return None if all_agents else list(allow)


def _out(ctx: click.Context) -> Out:
    return Out(ctx.find_root().obj["json"])


def _allowed_text(agents: list[str] | None) -> str:
    return "todos" if agents is None else ", ".join(agents) or "ninguno"


def _stdin_isatty() -> bool:
    return sys.stdin.isatty()


def _password() -> str:
    """Oculta y dos veces en una terminal; una línea de stdin si no la hay."""
    if _stdin_isatty():
        value = click.prompt("Contraseña (8 o más)", hide_input=True,
                             confirmation_prompt="Repítela", err=True)
    else:
        value = sys.stdin.readline().rstrip("\n")
    if not value:
        raise api.ApiError("No ha llegado ninguna contraseña.", 2)
    return str(value)


def _find(client: api.Api, ref: str) -> dict[str, Any]:
    """Por nombre de usuario (sin distinguir mayúsculas) o por id."""
    users = client.request("GET", "/home/users")
    ref = ref.strip()
    for u in users:
        if u["id"] == ref or u["username"] == ref.lower():
            return dict(u)
    raise api.ApiError(f"No hay ningún usuario «{ref}». Mira `fogar-gw users list`.")


@click.group()
def users() -> None:
    """Gestiona las personas del hogar (por nombre de usuario o id)."""


@users.command("list")
@click.pass_context
def list_(ctx: click.Context) -> None:
    """Lista las personas, su rol y el agente que las atiende."""
    out = _out(ctx)
    rows = api.from_context(ctx).request("GET", "/home/users")
    if out.as_json:
        out.json(rows)
        return
    if not rows:
        out.message("Sin usuarios. Crea el dueño con `fogar-gw users add USERNAME --role owner`.")
        return
    out.table(COLUMNS, [
        {**r, "role_name": r.get("role_name") or ROLE_NAMES.get(r["role"], r["role"]),
         "agent_text": f"{r.get('effective_agent') or '?'}{' *' if r.get('agent_shared') else ''}",
         "allowed_text": _allowed_text(r.get("allowed_agents")),
         "active_text": f"de baja, se borra el {r['purge_at'][:10]}" if r.get("purge_at") else r["is_active"],
         "password_text": PASSWORD_TEXT.get(r.get("must_change_password"), "?")}
        for r in rows
    ])
    if any(r.get("agent_shared") for r in rows):
        out.message(SHARED_NOTE, MUTED)


@users.command()
@click.argument("username")
@click.option("--name", "display_name", help="Nombre visible (por defecto, el de usuario).")
@click.option("--role", default=MEMBER, show_default=True, metavar="ROL",
              help="owner, admin, member o uno tuyo (`fogar-gw roles list`).")
@click.option("--agent", help="Agente que la atiende (por defecto, el de lo común).")
@click.option("--allow-agent", "allow", multiple=True, metavar="AGENT",
              help="Solo puede usar este agente (repetible).")
@click.option("--all-agents", is_flag=True, help="Puede usar todos los agentes.")
@click.option("--own-agent", is_flag=True,
              help="Un agente nuevo solo para esta persona, sin terminal, que crea Fogar en OpenClaw. "
                   "Con --agent, ese es su nombre.")
@click.pass_context
def add(ctx: click.Context, username: str, display_name: str | None, role: str,
        agent: str | None, allow: tuple[str, ...], all_agents: bool, own_agent: bool) -> None:
    """Da de alta a una persona; la contraseña, oculta o por stdin."""
    if own_agent and (allow or all_agents):
        raise api.ApiError("--own-agent no va con --allow-agent ni --all-agents.", 2)
    if not allow and not all_agents and not own_agent and role != OWNER:
        raise api.ApiError("Di qué agentes puede usar: --own-agent (uno nuevo y suyo), "
                           "--allow-agent AGENT (repetible) o --all-agents.", 2)
    if own_agent:
        agents: dict[str, Any] = {"own_agent": {"id": agent} if agent else {}}
    else:
        agents = {"allowed_agents": _agents(allow, all_agents or (role == OWNER and not allow)),
                  **({"agent": agent} if agent else {})}
    client = api.from_context(ctx)
    given = _role(client, role)
    body: dict[str, Any] = {"username": username, "display_name": display_name or username,
                            **{k: v for k, v in given.items() if v is not None},
                            **agents, "password": _password()}
    data = client.request("POST", "/home/users", body)
    out = _out(ctx)
    if out.as_json:
        out.json(data)
    else:
        out.message(f"«{data['username']}» dado de alta como {ROLE_NAMES.get(role, role)}. "
                    "Ya puede entrar en el dashboard con su usuario y esa contraseña, que solo sirve "
                    "para la primera vez: al entrar elegirá la suya."
                    + (" Su agente se está preparando: mira cómo va en Personas." if own_agent else ""))


def _patch(ctx: click.Context, ref: str, body: dict[str, Any], done: str) -> None:
    client = api.from_context(ctx)
    data = client.request("PATCH", f"/home/users/{_find(client, ref)['id']}", body)
    out = _out(ctx)
    if out.as_json:
        out.json(data)
    else:
        out.message(done.format(**data))


@users.command()
@click.argument("ref")
@click.option("--name", "display_name", help="Nombre visible nuevo.")
@click.option("--role", metavar="ROL", help="owner, admin, member o uno tuyo (`fogar-gw roles list`).")
@click.option("--agent", help="Agente que la atiende.")
@click.option("--common-agent", is_flag=True, help="Que la atienda el agente de lo común.")
@click.option("--allow-agent", "allow", multiple=True, metavar="AGENT",
              help="Solo puede usar este agente (repetible; sustituye a los de antes).")
@click.option("--all-agents", is_flag=True, help="Puede usar todos los agentes.")
@click.pass_context
def edit(ctx: click.Context, ref: str, display_name: str | None, role: str | None,
         agent: str | None, common_agent: bool, allow: tuple[str, ...], all_agents: bool) -> None:
    """Cambia el nombre, el rol o los agentes de una persona."""
    if agent and common_agent:
        raise api.ApiError("--agent y --common-agent no van juntos.", 2)
    body: dict[str, Any] = {}
    if display_name:
        body["display_name"] = display_name
    if role:
        body |= _role(api.from_context(ctx), role)
    if agent:
        body["agent"] = agent
    if common_agent:
        body["agent"] = None
    if allow or all_agents:
        body["allowed_agents"] = _agents(allow, all_agents)
    if not body:
        raise api.ApiError("Nada que cambiar: indica al menos una opción.", 2)
    _patch(ctx, ref, body, "«{username}» actualizado.")


@users.command()
@click.argument("ref")
@click.pass_context
def enable(ctx: click.Context, ref: str) -> None:
    """Reactiva a una persona."""
    _patch(ctx, ref, {"is_active": True}, "«{username}» activado.")


@users.command()
@click.argument("ref")
@click.pass_context
def disable(ctx: click.Context, ref: str) -> None:
    """Desactiva a una persona: no entra y sus dispositivos se cortan ya."""
    _patch(ctx, ref, {"is_active": False},
           "«{username}» desactivado; sus dispositivos se han desconectado.")


@users.command("reset-password")
@click.argument("ref")
@click.pass_context
def reset_password(ctx: click.Context, ref: str) -> None:
    """Pone una contraseña provisional (la recuperación, desde la máquina del gateway): al entrar con
    ella, la persona elige la suya."""
    client = api.from_context(ctx)
    target = _find(client, ref)
    client.request("PUT", f"/home/users/{target['id']}/password", {"password": _password()})
    out = _out(ctx)
    if out.as_json:
        out.json({"id": target["id"], "password_set": True})
    else:
        out.message(f"Contraseña provisional de «{target['username']}» puesta: al entrar con ella elegirá "
                    "la suya, y entonces se cierran sus otros aparatos con sesión.")


@users.command()
@click.argument("ref")
@click.pass_context
def remove(ctx: click.Context, ref: str) -> None:
    """Da de baja a una persona: deja de entrar y a los 30 días se borra. Hasta entonces, `recover`."""
    client = api.from_context(ctx)
    target = _find(client, ref)
    confirm(ctx, f"¿Dar de baja a «{target['username']}»? Deja de poder entrar ya. Durante 30 días puedes "
                 "recuperar su cuenta, su agente y sus conversaciones; después se borran.")
    client.request("DELETE", f"/home/users/{target['id']}")
    out = _out(ctx)
    if out.as_json:
        out.json({"id": target["id"], "removed": True})
    else:
        out.message(f"«{target['username']}» de baja. Para deshacerlo: fogar-gw users recover {target['username']}")


@users.command()
@click.argument("ref")
@click.pass_context
def recover(ctx: click.Context, ref: str) -> None:
    """Recupera a una persona de baja, con su agente y sus conversaciones."""
    client = api.from_context(ctx)
    target = _find(client, ref)
    user = client.request("POST", f"/home/users/{target['id']}/recover")
    out = _out(ctx)
    if out.as_json:
        out.json(user)
    else:
        out.message(f"«{target['username']}» recuperado. Tendrá que iniciar sesión otra vez en sus aparatos.")
