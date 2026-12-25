"""`fogar-gw roles …`: qué puede hacer cada rol, por la API /home/roles. Asignar uno es
`fogar-gw users edit REF --role ROL`."""

from typing import Any

import click

from fogar_gateway.cli import api
from fogar_gateway.cli.output import Out, confirm

COLUMNS = [("ROL", "name"), ("PERSONAS", "people"), ("PUEDE", "can")]


def _out(ctx: click.Context) -> Out:
    return Out(ctx.find_root().obj["json"])


def find(client: api.Api, ref: str) -> dict[str, Any]:
    """Por id o por nombre, sin distinguir mayúsculas."""
    for role in client.request("GET", "/home/roles")["roles"]:
        if ref.strip().casefold() in (role["id"].casefold(), role["name"].casefold()):
            return dict(role)
    raise api.ApiError(f"No hay ningún rol «{ref}». Mira `fogar-gw roles list`.")


@click.group()
def roles() -> None:
    """Qué puede hacer cada rol: ajusta los de serie y crea los tuyos."""


@roles.command("list")
@click.pass_context
def list_(ctx: click.Context) -> None:
    """Los roles, cuánta gente tiene cada uno y qué puede."""
    out = _out(ctx)
    data = api.from_context(ctx).request("GET", "/home/roles")
    if out.as_json:
        out.json(data["roles"])
        return
    everything = len(data["permissions"])
    out.table(COLUMNS, [
        {**r, "name": r["name"] + (" (ajustado)" if r["adjusted"] else ""),
         "can": "todo" if len(r["permissions"]) == everything else ", ".join(r["permissions"]) or "nada"}
        for r in data["roles"]
    ])


@roles.command()
@click.pass_context
def permissions(ctx: click.Context) -> None:
    """Los permisos que se le pueden dar a un rol."""
    out = _out(ctx)
    rows = api.from_context(ctx).request("GET", "/home/roles")["permissions"]
    if out.as_json:
        out.json(rows)
    else:
        out.table([("PERMISO", "id"), ("QUÉ DEJA HACER", "label"), ("NECESITA", "requires")], rows)


def _done(ctx: click.Context, data: dict[str, Any], message: str) -> None:
    out = _out(ctx)
    if out.as_json:
        out.json(data)
    else:
        out.message(message.format(**data))


@roles.command()
@click.argument("name")
@click.option("--from", "source", metavar="ROL", help="Parte de los permisos de este rol.")
@click.option("--allow", multiple=True, metavar="PERMISO", help="Le da este permiso (repetible).")
@click.option("--deny", multiple=True, metavar="PERMISO", help="Le quita este permiso (repetible).")
@click.pass_context
def add(ctx: click.Context, name: str, source: str | None, allow: tuple[str, ...], deny: tuple[str, ...]) -> None:
    """Crea un rol."""
    if not source and not allow:
        raise api.ApiError("Di qué puede hacer: --from ROL o --allow PERMISO (repetible).", 2)
    client = api.from_context(ctx)
    start = set(find(client, source)["permissions"]) if source else set()
    data = client.request("POST", "/home/roles", {
        "name": name, "permissions": sorted((start | set(allow)) - set(deny))})
    _done(ctx, data, "Rol «{name}» creado. Dáselo a alguien con `fogar-gw users edit REF --role \"{name}\"`.")


@roles.command()
@click.argument("ref")
@click.option("--name", help="Nombre nuevo (solo uno propio).")
@click.option("--allow", multiple=True, metavar="PERMISO", help="Le da este permiso (repetible).")
@click.option("--deny", multiple=True, metavar="PERMISO", help="Le quita este permiso (repetible).")
@click.pass_context
def edit(ctx: click.Context, ref: str, name: str | None, allow: tuple[str, ...], deny: tuple[str, ...]) -> None:
    """Cambia lo que puede un rol; vale enseguida para quien lo tiene."""
    if not (name or allow or deny):
        raise api.ApiError("Nada que cambiar: indica al menos una opción.", 2)
    client = api.from_context(ctx)
    role = find(client, ref)
    body: dict[str, Any] = {"name": name} if name else {}
    if allow or deny:
        body["permissions"] = sorted((set(role["permissions"]) | set(allow)) - set(deny))
    _done(ctx, client.request("PATCH", f"/home/roles/{role['id']}", body), "Rol «{name}» actualizado.")


@roles.command()
@click.argument("ref")
@click.pass_context
def remove(ctx: click.Context, ref: str) -> None:
    """Borra un rol propio; a uno de serie lo deja como venía."""
    client = api.from_context(ctx)
    role = find(client, ref)
    confirm(ctx, f"¿Dejar «{role['name']}» como venía?" if role["builtin"] else f"¿Borrar el rol «{role['name']}»?")
    client.request("DELETE", f"/home/roles/{role['id']}")
    _done(ctx, {"id": role["id"], "name": role["name"], "removed": not role["builtin"]},
          "«{name}» vuelve a estar como venía." if role["builtin"] else "Rol «{name}» borrado.")
