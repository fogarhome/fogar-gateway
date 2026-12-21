"""
config.py
~~~~~~~~~
`fogar-gw config show | get | validate | set | unset`: la configuración efectiva y su edición.

Orden, como el gateway: variables del proceso → `<base>/config.env` → valores por defecto
(decisión «Rutas de configuración y datos»). Nunca el `.env` del directorio actual. Los
secretos salen siempre enmascarados, también en --json.
"""

import contextlib
import difflib
import functools
import json
import os
import re
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import click

from fogar_gateway import paths
from fogar_gateway.cli import api
from fogar_gateway.cli.output import Out

# --json carries these codes; the human output maps them to Spanish (MASK_ES, ORIGIN_ES).
MASK_SET = "<set>"
MASK_EMPTY = "<empty>"
DEFAULT = "default"
ENVIRON = "env"
MASK_ES = {MASK_SET: "•••• (definido)", MASK_EMPTY: "(vacío)"}
ORIGIN_ES = {DEFAULT: "por defecto", ENVIRON: "entorno"}  # anything else is the config.env path


def _settings_class() -> Any:
    return _config_module().Settings


def _config_module() -> Any:
    """`fogar_gateway.core.config`, importado solo al usarse (`--help` no carga pydantic).

    `fogar_gateway.core.config` construye un `Settings()` global al importarse: un valor inválido
    (entorno o config.env) lo rompe. Entonces se ejecuta el módulo aparte, sin registrarlo, y se
    toma la clase, definida antes de esa línea: la CLI sigue pudiendo validar
    y corregir el valor (`config set`/`unset`, #359) sin traceback.
    """
    import importlib
    import importlib.util

    from pydantic import ValidationError
    from pydantic_settings import SettingsError

    # OSError/UnicodeDecodeError: an unreadable config.env breaks the import just the same (#359).
    broken = (ValidationError, SettingsError, OSError, UnicodeDecodeError)
    try:
        return importlib.import_module("fogar_gateway.core.config")
    except broken:
        spec = importlib.util.find_spec("fogar_gateway.core.config")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except broken:
            pass  # el error lo da load() con campo + tipo
        return module


def _errors(exc: Any) -> list[str]:
    return _describe(exc.errors())


def _describe(errors: list[Any]) -> list[str]:
    # Campo y tipo de error, nunca el valor (podría ser un secreto).
    out = []
    for e in errors:
        loc = ".".join(str(p) for p in e["loc"])
        if e["type"] == "extra_forbidden":  # las claves de config.env llegan en minúsculas
            out.append(f"{loc.upper()}: {e['type']} (ajuste desconocido: quítalo con "
                       f"`fogar-gw config unset {loc.upper()}`)")
        elif e["type"] == "literal_error":
            # Los valores válidos son del esquema, no del usuario (#422).
            expected = str(e.get("ctx", {}).get("expected", "")).replace(" or ", " o ")
            out.append(f"{loc}: {e['type']} (usa {expected} con `fogar-gw config set {loc}` "
                       f"o quítalo con `fogar-gw config unset {loc}`)")
        else:
            out.append(f"{loc}: {e['type']}")
    return out


def _settings_error(exc: Exception) -> list[str]:
    # pydantic-settings no da tipo de error al fallar el JSON de un campo (p. ej. un dict).
    match = re.search(r'field "([^"]+)"', str(exc))
    return [f"{match.group(1) if match else 'configuración'}: formato no válido"]


@functools.cache
def _isolated(base: Any) -> Any:
    """`base` (la clase de ajustes) que solo lee sus argumentos y el fichero de entorno, nunca
    `os.environ`: lo que necesita un servidor, que no puede tocar el entorno de su proceso (la CLI
    lo hace con `_without_settings_env`, que es seguro en un proceso de una sola orden)."""
    class Isolated(base):  # type: ignore[misc]
        @classmethod
        def settings_customise_sources(cls, settings_cls, init_settings, env_settings,  # type: ignore[no-untyped-def]
                                       dotenv_settings, file_secret_settings):
            return init_settings, dotenv_settings

    return Isolated


def isolated_errors(values: Mapping[str, str]) -> list[str]:
    """Errores de validación (campo y tipo, nunca el valor) de estos ajustes SOLOS frente a los
    valores por defecto, sin tocar `os.environ`: los de cualquier otro ajuste se descartan."""
    from pydantic import ValidationError

    try:
        _isolated(_settings_class())(_env_file=None, **values)
    except ValidationError as e:
        return _describe([err for err in e.errors() if err["loc"] and err["loc"][0] in values])
    return []


def load(path: Path | None = None, *, isolated: bool = False) -> tuple[Any, list[str], dict[str, str]]:
    """(settings o None, errores de validación, origen de cada ajuste) de `path` (o config.env).
    `isolated`: sin `os.environ`, solo el fichero y los valores por defecto (lo que arrancaría el
    servicio), sin tocar el entorno del proceso."""
    from pydantic import ValidationError
    from pydantic_settings import SettingsError

    path = path or paths.config_file()
    from_file: dict[str, Any] = {}
    if path.is_file():
        try:
            from_file = api.read_env_file(path)  # mensaje legible si no hay permiso
        except api.ApiError as e:
            return None, [e.message], {}
    try:
        settings_cls = _settings_class()
        if isolated:
            settings_cls = _isolated(settings_cls)
        settings = settings_cls(_env_file=path if path.is_file() else None)
    except ValidationError as e:
        return None, _errors(e), {}
    except SettingsError as e:
        return None, _settings_error(e), {}
    environ = set() if isolated else {k.upper() for k in os.environ}
    origins = {
        name: ENVIRON if name in environ else str(path) if name in from_file else DEFAULT
        for name in type(settings).model_fields
    }
    return settings, [], origins


def is_secret(name: str, value: Any) -> bool:
    from pydantic import SecretStr

    return name.endswith(("_TOKEN", "_KEY")) or isinstance(value, SecretStr)


def shown(name: str, value: Any, human: bool = False) -> Any:
    if is_secret(name, value):
        raw = value.get_secret_value() if hasattr(value, "get_secret_value") else value
        mask = MASK_SET if raw else MASK_EMPTY
        return MASK_ES[mask] if human else mask
    if isinstance(value, dict | list):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, str) and "://" in value and "@" in value:
        return _mask_url_password(value)
    return value


def _mask_url_password(url: str) -> str:
    """`postgresql://u:pw@h/db` → `postgresql://u:••••@h/db` (p. ej. DATABASE_URL)."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    if not parts.password:
        return url
    netloc = parts.netloc.replace(f":{parts.password}@", ":••••@", 1)
    return parts._replace(netloc=netloc).geturl()


def validation_checks(settings: Any) -> list[dict[str, str]]:
    """Comprobaciones de la configuración, compartidas por `config validate` y `doctor`."""
    from fogar_gateway.core.startup_checks import (
        ADMIN_TOKEN_MIN_LEN,
        SpeechConfigError,
        check_speech_settings,
        insecure_tokens,
    )

    where = paths.config_file()
    checks: list[dict[str, str]] = []
    for name in _retired_in_config_env():
        checks.append(_check("warn", name, "Ya no se usa desde la 5.0 y se ignora: quítalo con "
                             f"`fogar-gw config unset {name}`."))
    if _auto_gate_in_config_env():
        checks.append(_check("warn", "STT_AUDIO_GATE", "«auto» ya no existe desde la 5.0 y se usa "
                             "energy: cámbialo con `fogar-gw config set STT_AUDIO_GATE energy`."))
    for name in insecure_tokens(settings):
        empty = not getattr(settings, name)
        if name == "ADMIN_TOKEN":
            checks.append(_check("fail", name, f"Vacío: /admin no funciona. Defínelo en {where}."
                                 if empty else f"Valor de ejemplo o de menos de "
                                 f"{ADMIN_TOKEN_MIN_LEN} caracteres ASCII sin espacios: adivinable. Cámbialo con "
                                 "`fogar-gw config set ADMIN_TOKEN`."))
        elif name == "TTS_TOKEN":
            checks.append(_check("warn", name, "Es un valor de ejemplo."))
        else:
            checks.append(_check("warn", name, "Vacío o con un valor de ejemplo."))
    try:
        check_speech_settings(
            settings, stt_provider=settings.STT_PROVIDER, tts_provider=settings.TTS_PROVIDER
        )
    except SpeechConfigError as e:
        checks.append(_check("fail", e.setting, "Inválido o ausente para el proveedor elegido."))
    for name, effect in _NETWORK_FIELDS.items():
        csv = getattr(settings, name)
        if bad := _bad_network_entries(csv, strict=False):  # lo que el gateway rechaza
            checks.append(_check("fail", name, f"Entradas no válidas: {bad}. {effect}"))
        if wide := _bad_network_entries(csv, only_wide=True):  # el gateway las usa
            checks.append(_check("fail", name, f"Redes demasiado amplias: {wide}. El gateway las "
                                 "usa: acótalas a tu proxy o a tu LAN."))
        if hosts := _host_bit_entries(csv):
            checks.append(_check("warn", name, f"{hosts}. El gateway usa la red indicada; "
                                 "escríbela así."))
    return checks


def _config_env() -> dict[str, str]:
    path = paths.config_file()
    if not path.is_file():
        return {}
    try:
        return api.read_env_file(path)
    except api.ApiError:
        return {}  # sin permiso: load() ya lo ha dicho


def _retired_in_config_env() -> list[str]:
    """Ajustes retirados que siguen en config.env (el gateway los ignora con un aviso)."""
    return sorted(set(_config_env()) & _config_module().RETIRED_KEYS)


def _auto_gate_in_config_env() -> bool:
    """`STT_AUDIO_GATE=auto` de la 4.x (#422): el gateway usa energy con un aviso."""
    return _config_env().get("STT_AUDIO_GATE", "").strip().lower() == "auto"


# Listas de IP/CIDR: sus entradas no son secretas y se muestran (F-r3-1).
_NETWORK_FIELDS = {
    "TRUSTED_PROXIES": "Mientras tanto ningún peer cuenta como proxy (los logs enseñan su IP).",
}


def _bad_network_entries(csv: str, *, strict: bool = True, only_wide: bool = False) -> str:
    from fogar_gateway.core.network import entry_problem, invalid_entries, wide_entries

    entries = wide_entries(csv) if only_wide else invalid_entries(csv, strict=strict)
    return "; ".join(f"«{raw}» ({entry_problem(raw, strict=strict)})" for raw in entries)


def _host_bit_entries(csv: str) -> str:
    import ipaddress

    from fogar_gateway.core.network import host_bits

    entries = (raw.strip() for raw in csv.split(","))
    return "; ".join(
        f"«{raw}» (bits de host: {ipaddress.ip_network(raw, strict=False)})"
        for raw in entries
        if host_bits(raw)
    )


def _check(level: str, name: str, detail: str) -> dict[str, str]:
    return {"level": level, "check": name, "detail": detail}


def _load_or_fail(out: Out) -> tuple[Any, dict[str, str]]:
    settings, errors, origins = load()
    if errors:
        if out.as_json:
            out.json({"errors": errors})
        else:
            out.error("La configuración no es válida:")
            for err in errors:
                out.error(f"  {err}")
        raise click.exceptions.Exit(1)
    return settings, origins


def _out(ctx: click.Context) -> Out:
    return Out(ctx.find_root().obj["json"])


@click.group()
def config() -> None:
    """Configuración: ver, validar y cambiar."""


@config.command()
@click.pass_context
def show(ctx: click.Context) -> None:
    """Todos los ajustes, con su valor y de dónde sale."""
    out = _out(ctx)
    settings, origins = _load_or_fail(out)
    rows = {n: {"value": shown(n, getattr(settings, n)), "origin": o} for n, o in origins.items()}
    if out.as_json:
        out.json(rows)
    else:
        out.table(
            [("AJUSTE", "name"), ("VALOR", "value"), ("ORIGEN", "origin")],
            [{"name": n, "value": shown(n, getattr(settings, n), human=True),
              "origin": ORIGIN_ES.get(r["origin"], r["origin"])} for n, r in rows.items()],
        )


@config.command()
@click.argument("name")
@click.pass_context
def get(ctx: click.Context, name: str) -> None:
    """Un ajuste (sin distinguir mayúsculas)."""
    out = _out(ctx)
    settings, origins = _load_or_fail(out)
    key = name.upper()
    if key not in origins:
        close = difflib.get_close_matches(key, origins, n=1)
        hint = f" ¿Querías decir {close[0]}?" if close else ""
        raise api.ApiError(f"No existe el ajuste «{name}».{hint}", 2)
    value = shown(key, getattr(settings, key))
    if out.as_json:
        out.json({"name": key, "value": value, "origin": origins[key]})
    else:
        out.pairs([(key, shown(key, getattr(settings, key), human=True)),
                   ("origen", ORIGIN_ES.get(origins[key], origins[key]))])


@config.command()
@click.pass_context
def validate(ctx: click.Context) -> None:
    """Comprueba la configuración; sale con 1 si hay algún fallo."""
    out = _out(ctx)
    settings, _ = _load_or_fail(out)
    checks = validation_checks(settings)
    if out.as_json:
        out.json(checks)
    elif not checks:
        out.message("La configuración es válida.")
    else:
        for c in checks:
            mark = "✗" if c["level"] == "fail" else "!"
            out.message(f"{mark} {c['check']}: {c['detail']}")
    if any(c["level"] == "fail" for c in checks):
        raise click.exceptions.Exit(1)


# --- set / unset ---------------------------------------------------------------------------

_BARE = re.compile(r"[A-Za-z0-9_./:@%+,-]+")


def _quote(value: str) -> str:
    # Comillas simples: dotenv no interpola `$VAR` en ellas (en las dobles, `${VAR}` sí). Solo
    # `\` y `'` se escapan. shortcut: `${X}` no es representable ni así; `_apply` lo rechaza.
    if _BARE.fullmatch(value):
        return value
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _line_re(key: str) -> "re.Pattern[str]":
    return re.compile(rf"\s*(export\s+)?{re.escape(key)}\s*=", re.IGNORECASE)


def _edit(text: str, key: str, value: str | None) -> str:
    """`set` (value) o `unset` (None) conservando comentarios y orden; duplicados fuera."""
    pat = _line_re(key)
    out: list[str] = []
    done = value is None
    for line in text.splitlines(keepends=True):
        if not pat.match(line):
            out.append(line)
        elif not done:
            out.append(f"{key}={_quote(value or '')}\n")
            done = True
    if not done:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append(f"{key}={_quote(value or '')}\n")
    return "".join(out)


@contextlib.contextmanager
def _without_settings_env() -> Iterator[None]:
    """Sin las variables del entorno que son ajustes (se restauran al salir): solo config.env y
    los valores por defecto, lo que lee el servicio (systemd no hereda esta shell)."""
    fields = set(_settings_class().model_fields)
    saved = {n: os.environ.pop(n) for n in [n for n in os.environ if n.upper() in fields]}
    try:
        yield
    finally:
        os.environ.update(saved)


def _own_errors(key: str, value: str) -> list[str]:
    """Errores de validación de KEY=value solo (campo + tipo, nunca el valor), frente a los
    valores por defecto: sin ningún otro ajuste del entorno, cuyo error (p. ej. un JSON malo)
    ocultaría el de KEY. Se valida como variable de entorno, que decodifica el JSON igual que
    config.env: `set` solo frena lo que deja inválido el propio KEY."""
    from pydantic import ValidationError
    from pydantic_settings import SettingsError

    settings_cls = _settings_class()
    with _without_settings_env():
        try:
            os.environ[key] = value
            settings_cls(_env_file=None)
        except ValidationError as e:
            return _errors(e)
        except SettingsError as e:
            return _settings_error(e)
        finally:
            os.environ.pop(key, None)
    return []


def problems(*, isolated: bool = False) -> tuple[list[str], bool]:
    """Lo que `config validate` marca como fallo en config.env, como «campo: motivo», visto
    como el servicio (sin los ajustes del entorno), y si le impide arrancar: un error de
    validación o la voz; un ADMIN_TOKEN corto o redes amplias arrancan (F-r8-2). `isolated`: sin
    quitar y devolver las variables de `os.environ` (lo usa la API, que no puede tocarlo)."""
    from fogar_gateway.core.startup_checks import SpeechConfigError, check_speech_settings

    if isolated:
        settings, errors, _ = load(isolated=True)
    else:
        with _without_settings_env():
            settings, errors, _ = load()
    if errors:
        return errors, True
    problems = [f"{c['check']}: {c['detail']}" for c in validation_checks(settings)
                if c["level"] == "fail"]
    try:
        check_speech_settings(
            settings, stt_provider=settings.STT_PROVIDER, tts_provider=settings.TTS_PROVIDER
        )
    except SpeechConfigError:
        return problems, True
    return problems, False


def _read_text(path: Path) -> str:
    try:
        return path.read_text()
    except (OSError, UnicodeDecodeError) as e:
        raise api.ApiError(f"No se puede leer {path} ({type(e).__name__}); revisa sus permisos "
                           "y que esté en UTF-8.", 1) from None


def _resolve_name(name: str, *, retired: bool = False) -> str:
    module = _config_module()
    fields = module.Settings.model_fields
    key = name.upper()
    if retired and key not in fields and paths.config_file().is_file() and any(
        _line_re(key).match(line) for line in _read_text(paths.config_file()).splitlines()
    ):
        return key  # `unset` quita un ajuste retirado que sigue en config.env
    if key not in fields:
        close = difflib.get_close_matches(key, list(fields), n=1)
        hint = f" ¿Querías decir {close[0]}?" if close else ""
        raise api.ApiError(f"No existe el ajuste «{name}».{hint}", 2)
    return key


def _config_path() -> Path:
    path = paths.config_file()
    if not path.is_file():
        from fogar_gateway.access import in_docker

        if in_docker():  # allí la configuración va en el .env de compose, no en config.env
            raise api.ApiError(f"No hay {path}: en Docker la configuración va en el .env de "
                               "docker-compose; edítalo y recrea el contenedor.", 1)
        raise api.ApiError(f"No hay {path}. Prepara la instalación con `fogar-gw init`.", 1)
    return path


def single_line(key: str, value: str | None) -> None:
    # Una sola línea de config.env: splitlines también corta en \x0b, \x0c, \x85, \u2028... y un
    # NUL no se puede pasar a os.environ (F-r8-1, F-r8-3). También para `onboard`.
    if value is not None and (value.splitlines() not in ([], [value]) or "\0" in value):
        raise api.ApiError(f"El valor de {key} no puede tener saltos de línea ni caracteres "
                           "nulos. No se ha escrito nada.", 1)


def validate_value(key: str, value: str | None, *, isolated: bool = False) -> None:
    """Lo que `_apply` comprueba antes de escribir KEY=value (None = quitarlo); lanza `ApiError`
    (campo y tipo de error, nunca el valor). No toca ningún fichero. También lo usa la API del
    dashboard (`api/config_routes.py`), con `isolated`: el valor no pasa por `os.environ`."""
    single_line(key, value)
    if key == "ADMIN_TOKEN":
        from fogar_gateway.core.startup_checks import ADMIN_TOKEN_MIN_LEN, admin_token_too_short

        # Aunque el actual ya sea corto (D-r5-1, F-r6-3).
        if value is None:
            raise api.ApiError("ADMIN_TOKEN no se puede quitar: sin él /admin queda inutilizable. "
                               "Cámbialo con `fogar-gw config set ADMIN_TOKEN`. No se ha "
                               "escrito nada.", 1)
        if admin_token_too_short(value):
            raise api.ApiError(f"ADMIN_TOKEN necesita al menos {ADMIN_TOKEN_MIN_LEN} caracteres "
                               "ASCII imprimibles, sin espacios. "
                               "Genera uno con `python3 -c \"import "
                               "secrets; print(secrets.token_urlsafe(32))\"`. No se ha escrito "
                               "nada.", 1)
    if key in _NETWORK_FIELDS and value is not None:
        if bad := "; ".join(filter(None, (_bad_network_entries(value), _host_bit_entries(value)))):
            raise api.ApiError(f"{key}: entradas no válidas: {bad}. Usa IPs o CIDRs separadas "
                               "por comas. No se ha escrito nada.", 1)
    # Solo el propio KEY: corregir un ajuste siempre se puede aunque otros fallen; lo demás lo
    # avisa _report y lo juzgan `config validate` y `doctor` (#359, F-r7-1).
    if value is not None and (
            errors := isolated_errors({key: value}) if isolated else _own_errors(key, value)):
        raise api.ApiError(f"Valor no válido: {'; '.join(errors)}. No se ha escrito nada.", 1)


def write_edits(edits: Mapping[str, str | None]) -> bool:
    """Aplica todos los cambios (None = quitar) a config.env con UN solo reemplazo atómico por un
    temporal 600: o entran todos o ninguno. False = sin cambios. No valida (`validate_value`)."""
    from dotenv import dotenv_values

    path = _config_path()
    old = _read_text(path)
    new = old
    for key, value in edits.items():
        new = _edit(new, key, value)
    if new == old:
        return False
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(new)
        saved = dotenv_values(tmp)
        for key, value in edits.items():
            if value is not None and saved.get(key) != value:
                raise api.ApiError(f"El valor de {key} no se puede guardar en config.env tal cual "
                                   "(p. ej. contiene `${...}` o saltos de línea).", 1)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return True


def _apply(out: Out, key: str, value: str | None) -> bool:
    """Valida KEY y escribe config.env por un temporal 600. False = sin cambios."""
    _config_path()  # antes de validar: sin config.env no hay nada que escribir
    validate_value(key, value)
    return write_edits({key: value})


def _offer_restart(ctx: click.Context, out: Out) -> bool:
    """Reinicia si la unidad existe y está activa y se acepta; True si reinició. Nunca aborta."""
    from fogar_gateway.cli import output, service

    try:
        service.require_systemd()
    except api.ApiError:
        return False
    if not service.unit_path().exists() or service.systemctl(
            "is-active", "--quiet", service.UNIT_NAME, check=False).returncode != 0:
        return False
    try:  # la unidad de otra base (p. ej. producción) no se reinicia por un cambio de esta
        service.own_unit_or_fail()
    except api.ApiError:
        return False
    # No `output.confirm`: sale con 2 al decir que no y aquí el cambio ya está hecho.
    # --json no es interactivo: solo reinicia con --yes.
    yes = bool(ctx.find_root().obj["yes"])
    if yes or (not out.as_json and output._stdin_isatty() and click.confirm(
            "¿Reiniciar el servicio para aplicarlo?", err=True)):
        _restart(ctx)
        return True
    return False


def _restart(ctx: click.Context) -> None:
    """Como `fogar-gw restart`; config.env ya está escrito, así que un fallo lo dice."""
    from fogar_gateway.cli import app, service

    obj = ctx.find_root().obj
    try:
        service.systemctl_or_fail("restart", service.UNIT_NAME)
        # El cambio pudo ser GATEWAY_HOST: la URL calculada antes de escribirlo ya no vale.
        service.wait_healthy(app._local_url() if obj.get("url_default") else obj["url"])
    except api.ApiError as e:
        if e.exit_code == service.STILL_STARTING_EXIT:
            raise api.ApiError(f"El cambio está guardado en config.env. {e.message}",
                               e.exit_code) from None
        hint = "" if "logs -n 50" in e.message else " Mira los registros con `fogar-gw logs -n 50`."
        raise api.ApiError("El cambio está guardado en config.env, pero el servicio no ha "
                           f"arrancado: {e.message}{hint}", 1) from None


def _report(ctx: click.Context, out: Out, key: str, value: str | None, changed: bool) -> None:
    # Siempre el valor guardado (nunca el del entorno), enmascarado si es un secreto.
    saved = None if value is None else shown(key, value)
    found, fatal = problems()
    if not out.as_json:
        if not changed:
            out.message(f"{key}: sin cambios.")
        elif saved is None:
            out.message(f"{key} quitado de config.env (vuelve al valor por defecto).")
        else:
            out.message(f"{key}={shown(key, value, human=True)}")
        if key in {k.upper() for k in os.environ}:
            out.message(f"Aviso: {key} está en el entorno y en esta shell manda sobre config.env.")
    # Antes del reinicio, también con --json (a stderr): si falla, el aviso ya ha salido.
    if found:
        out.error("Aviso: la configuración tiene fallos (no se ha deshecho nada): "
                  + "; ".join(found) + ". Revisa `fogar-gw config validate`.")
    # Con un fallo que impide arrancar no se reinicia, ni con --yes: el servicio caería (F-r8-2).
    restarted = changed and not fatal and _offer_restart(ctx, out)
    if out.as_json:
        out.json({"name": key, "value": saved, "changed": changed, "restarted": restarted,
                  "problems": found})
    elif restarted:
        out.message("Servicio reiniciado.")
    elif changed and fatal:
        out.error("No se reinicia: con estos fallos el servicio no arrancaría. Corrígelos y "
                  "después: fogar-gw restart")
    elif changed:
        out.message("Para aplicarlo: fogar-gw restart")


@config.command(name="set")
@click.argument("name")
@click.argument("value", required=False)
@click.pass_context
def set_(ctx: click.Context, name: str, value: str | None) -> None:
    """Fija un ajuste en config.env. VALUE `-` lo lee de stdin; los secretos solo así."""
    out = _out(ctx)
    key = _resolve_name(name)
    field = _settings_class().model_fields[key]
    secret = is_secret(key, field.default)
    if secret and value not in (None, "-"):
        raise api.ApiError(f"{key} es un secreto: no se pasa como argumento (queda en el "
                           "historial). Usa `-` y escríbelo por stdin, o no pongas valor.", 2)
    if value is None:
        if not secret:
            raise api.ApiError(f"Falta el valor de {key}.", 2)
        from fogar_gateway.cli import output

        if not output._stdin_isatty():
            raise api.ApiError(f"Sin terminal para pedir {key}: pásalo por stdin con `-`.", 2)
        value = click.prompt(key, hide_input=True, err=True)
    elif value == "-":
        from fogar_gateway.cli import output

        # Con terminal, el prompt oculto: leer stdin mostraría el secreto al teclearlo.
        value = (click.prompt(key, hide_input=True, err=True) if output._stdin_isatty()
                 else sys.stdin.read().rstrip("\r\n"))
    if "\n" in value or "\r" in value:
        raise api.ApiError(f"El valor de {key} no puede tener saltos de línea.", 2)
    changed = _apply(out, key, value)
    _report(ctx, out, key, value, changed)


@config.command()
@click.argument("name")
@click.pass_context
def unset(ctx: click.Context, name: str) -> None:
    """Quita un ajuste de config.env (vuelve a su valor por defecto)."""
    out = _out(ctx)
    key = _resolve_name(name, retired=True)
    changed = _apply(out, key, None)
    _report(ctx, out, key, None, changed)
