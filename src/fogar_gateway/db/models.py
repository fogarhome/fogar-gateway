import json
import uuid
from datetime import UTC, date, datetime

from sqlalchemy import (
    DDL,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    event,
    false,
    text,
)
from sqlmodel import Field, SQLModel

from fogar_gateway.services.scopes import DEFAULT_SCOPES, Role, to_list


def _gen_uuid() -> str:
    return str(uuid.uuid4())


# shortcut: un solo hogar por gateway (M20); su id es fijo y es el valor por defecto de
# `home_id`. Cuando haya varios hogares (Cloud), cada alta tendrá que decir el suyo.
DEFAULT_HOME_ID = "home"
DEFAULT_SCOPES_JSON = json.dumps(to_list(DEFAULT_SCOPES))
DEFAULT_HOME_NAME = "Mi hogar"


class HomeRecord(SQLModel, table=True):
    """El hogar (M20). `agent`: el que atiende lo común; NULL = la cascada de siempre.
    `notify_client_id` (5.0, #407): el dispositivo de avisos de lo común, cualquier aparato activo
    del hogar; NULL = ninguno. Retirar el aparato lo pone a NULL, salvo si es él quien cierra
    sesión y puede volver (`retire_client`). `timezone`: nombre IANA; NULL = sin elegir."""

    __tablename__ = "homes"

    id: str = Field(default_factory=_gen_uuid, primary_key=True)
    name: str
    agent: str | None = Field(default=None)
    # `use_alter`: `clients` apunta a `homes` y esto a `clients`; sin él SQLAlchemy no ordena el
    # ciclo (en SQLite la restricción sigue en línea, dentro del CREATE TABLE).
    notify_client_id: str | None = Field(
        default=None,
        sa_column_args=[ForeignKey(
            "clients.id", ondelete="SET NULL", use_alter=True,
            name="fk_homes_notify_client_id_clients",
        )],
    )
    timezone: str | None = Field(default=None)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class UserRecord(SQLModel, table=True):
    """Un usuario (M20). Global: no vive dentro del hogar, pertenece a hogares por
    `memberships`."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "must_change_password IN ('at_login', 'from_device')", name="ck_users_must_change_password"
        ),
    )

    id: str = Field(default_factory=_gen_uuid, primary_key=True)
    username: str = Field(unique=True, index=True)
    display_name: str
    password_hash: str
    # La puso otra persona: `at_login`, la elige al entrar; `from_device`, una de antes de 5.40 en una
    # cuenta ya usada, que se cambia desde una sesión suya o con la CLI. None = la eligió ella.
    must_change_password: str | None = Field(default=None)
    # El freno de intentos de esta cuenta (`LoginLimiter.wait_for`): guardado, un reinicio no lo borra.
    failed_logins: int = Field(default=0)
    login_blocked_until: datetime | None = Field(default=None)
    is_active: bool = Field(default=True)
    # De baja: cuándo se borra todo lo suyo (`services/departures.py`). Hasta entonces se puede recuperar.
    purge_at: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RoleRecord(SQLModel, table=True):
    """Un rol propio, o uno de serie que alguien ajustó (`builtin`: `admin` o `member`; sin fila, como
    vino). `permissions`: lista JSON de ids de `services/authz/permissions.py`."""

    __tablename__ = "roles"
    __table_args__ = (UniqueConstraint("home_id", "builtin", name="uq_roles_home_builtin"),)

    id: str = Field(default_factory=_gen_uuid, primary_key=True)
    home_id: str = Field(default=DEFAULT_HOME_ID, foreign_key="homes.id", ondelete="CASCADE")
    builtin: str | None = Field(default=None)
    name: str
    permissions: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class MembershipRecord(SQLModel, table=True):
    """Usuario ↔ hogar con su rol (`owner`, `admin`, `member`) y su agente (NULL = el del
    hogar). `notify_client_id` (5.0, #407): su dispositivo de avisos, solo uno de sus aparatos
    personales activos (un aviso privado nunca llega a un aparato del hogar); NULL = ninguno.
    `allowed_agents`: lista JSON de los agentes que puede usar (NULL = todos, `[]` = ninguno), como
    la de un aparato; valen los que estén en las dos. La de un dueño no cuenta: los tiene todos."""

    __tablename__ = "memberships"

    user_id: str = Field(foreign_key="users.id", primary_key=True, ondelete="CASCADE")
    home_id: str = Field(foreign_key="homes.id", primary_key=True, ondelete="CASCADE")
    # SQLModel no mapea Literal: la columna sigue siendo VARCHAR y no se valida al leer, así que una
    # fila antigua puede traer otro valor; `scope_cap` lo trata como sin permisos (falla cerrado).
    role: Role = Field(sa_type=String)
    agent: str | None = Field(default=None)
    notify_client_id: str | None = Field(
        default=None,
        sa_column_args=[ForeignKey(
            "clients.id", ondelete="SET NULL", name="fk_memberships_notify_client_id_clients"
        )],
    )
    allowed_agents: str | None = Field(default=None)
    # Su rol propio; entonces `role` es `member`. Un rol que alguien tiene no se borra.
    role_id: str | None = Field(
        default=None,
        sa_column_args=[ForeignKey("roles.id", ondelete="RESTRICT", name="fk_memberships_role_id_roles")],
    )


class PersonalAgentRecord(SQLModel, table=True):
    """Un agente que creó Fogar, cerrado (`services/personal_agents.py`). Con `user_id`, de una sola
    persona: nadie más lo usa, tampoco con «todos» ni desde un aparato del hogar. Con `shared`, común: de
    quien digan las listas, como uno sin fila, pero solo mientras esté listo. Sin ninguno de los dos, su
    persona se borró (antes de 5.44): el agente guarda lo suyo, así que no pasa a nadie. Con `purge_at`,
    eliminado y aún recuperable; borrado del todo, la fila queda sin nadie (`reason` = `purged`): OpenClaw
    no deja volver a usar ese id."""

    __tablename__ = "personal_agents"
    __table_args__ = (CheckConstraint("state IN ('pending', 'ready')", name="ck_personal_agents_state"),)

    agent_id: str = Field(primary_key=True)  # en minúsculas, como OpenClaw
    user_id: str | None = Field(default=None, foreign_key="users.id", index=True, ondelete="SET NULL")
    # `pending`: reservado, aún sin comprobar en OpenClaw. Mientras no tenga otro listo, su persona no habla.
    state: str = Field(default="pending")
    shared: bool = Field(default=False, sa_column_kwargs={"server_default": false()})
    name: str | None = Field(default=None)  # NULL = el de su persona
    tools: str | None = Field(default=None)  # grupos (`closed_agents.GROUPS`) con comas; NULL = los de siempre
    model: str | None = Field(default=None)  # NULL = el que tenga OpenClaw por defecto al crearlo
    reason: str | None = Field(default=None)  # por qué está parado (`services/agent_setup.py`)
    workspace: str | None = Field(default=None)  # la que lo distingue de uno ajeno; NULL = nunca se escribió
    ready_at: datetime | None = Field(default=None)
    purge_at: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ClientRecord(SQLModel, table=True):
    """Un dispositivo. `user_id` NULL = del hogar (emparejado); con valor = personal (un inicio
    de sesión de ese usuario). Retirar no borra (`retired_at`): sus conversaciones conservan
    siempre hogar y dispositivo (M20).

    `installation_id`: el identificador opaco de la instalación (lo manda en el login o al
    emparejarse, no es una credencial); con él, volver a entrar reutiliza su fila, también si se
    retiró. El índice único no frena a los del hogar (`user_id` NULL): esos van en serie por el
    candado de `PairingStore.redeem`."""

    __tablename__ = "clients"
    __table_args__ = (
        # Destino de la clave foránea compuesta de `conversations`.
        UniqueConstraint("id", "home_id", name="uq_clients_id_home"),
        Index("uq_clients_user_installation", "user_id", "installation_id", unique=True),
    )

    id: str = Field(default_factory=_gen_uuid, primary_key=True)
    home_id: str = Field(default=DEFAULT_HOME_ID, foreign_key="homes.id", index=True)
    user_id: str | None = Field(
        default=None, foreign_key="users.id", index=True, ondelete="CASCADE"
    )
    name: str
    key_hash: str = Field(unique=True, index=True)  # SHA-256 de la clave (services/auth.py)
    is_active: bool = Field(default=True)
    client_type: str | None = Field(default=None)
    default_agent: str | None = Field(default=None)
    allowed_agents: str | None = Field(default=None)  # JSON list serializado
    capabilities: str | None = Field(default=None)  # JSON list serializado
    # 5.0 (#410): los scopes concedidos, expandidos (services/scopes.py); JSON list serializado.
    # Lo efectivo es esto ∩ el tope de hoy (rol de su persona o el del hogar).
    scopes: str = Field(default=DEFAULT_SCOPES_JSON)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_seen_at: datetime | None = Field(default=None)
    retired_at: datetime | None = Field(default=None)
    installation_id: str | None = Field(default=None)

    # Pipeline config
    stt_language: str = Field(default="es")
    stt_vad_thold: float = Field(default=0.0)
    tts_voice: str = Field(default="af_heart")
    tts_speed: float = Field(default=1.0)
    output_mode: str | None = Field(default=None)  # JSON list, e.g. '["audio","text"]'
    silence_timeout_s: float = Field(default=2.0)
    push_enabled: bool = Field(default=True)
    tool_calls_enabled: bool = Field(default=False)


class ConversationRecord(SQLModel, table=True):
    """Una conversación (M19): el índice de una sesión de OpenClaw. Sin texto: lo dicho vive en
    OpenClaw (`chat.history`) y el título también se lee de allí.

    M20: siempre con hogar y dispositivo (el que la creó). `owner_user_id` NULL = del hogar.
    La clave compuesta impide que quede en otro hogar que su dispositivo; sin ON DELETE, un
    dispositivo con conversaciones no se borra (se retira). Borrar al usuario borra las suyas."""

    __tablename__ = "conversations"
    __table_args__ = (
        # Una conversación por defecto por dispositivo, agente y día. `day` es NULL en las demás,
        # y en SQLite los NULL no chocan entre sí en un índice único.
        Index("uq_conversations_default_day", "client_id", "agent", "day", unique=True),
        ForeignKeyConstraint(
            ["client_id", "home_id"],
            ["clients.id", "clients.home_id"],
            name="fk_conversations_client_home",
        ),
    )

    id: str = Field(default_factory=_gen_uuid, primary_key=True)
    home_id: str = Field(default=DEFAULT_HOME_ID, foreign_key="homes.id", index=True)
    client_id: str = Field(index=True)
    owner_user_id: str | None = Field(
        default=None, foreign_key="users.id", index=True, ondelete="CASCADE"
    )
    agent: str
    session_key: str = Field(unique=True, index=True)
    kind: str  # default | created
    day: date | None = Field(default=None)  # solo `default`
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_turn_at: datetime | None = Field(default=None)
    turn_count: int = Field(default=0)
    archived_at: datetime | None = Field(default=None)  # solo en Fogar; OpenClaw no se entera
    deleting_at: datetime | None = Field(default=None)  # eliminándose: cerrada a mensajes


class HaEntityPolicyRecord(SQLModel, table=True):
    """El ajuste de una entidad de Home Assistant (I3, #464), que pone un admin: `mode` es
    `all_delicate` (todas sus acciones cuentan como delicadas), `blocked` (nadie actúa desde
    Fogar) o `everyday` (lo que pedía permiso solo por no saberse qué hace deja de pedirlo, mientras
    `registry_id` siga siendo el de esa entidad en HA). Sin fila = el catálogo. Es configuración, no la copia de la casa: el `entity_id` se
    guarda a propósito, y la fila de una entidad que ya no está en HA se conserva.
    `updated_by_actor` dice quién lo puso (`machine` o `device`) y no se pierde nunca;
    `updated_by_client_id` es NULL para la máquina y para un aparato ya borrado."""

    __tablename__ = "ha_entity_policies"

    home_id: str = Field(default=DEFAULT_HOME_ID, foreign_key="homes.id", primary_key=True)
    entity_id: str = Field(primary_key=True)
    mode: str
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_by_actor: str
    updated_by_client_id: str | None = Field(
        default=None, foreign_key="clients.id", ondelete="SET NULL"
    )
    registry_id: str | None = None  # solo en `everyday`


class HaRuleRecord(SQLModel, table=True):
    """Una regla de la casa (`services/ha/rules.py`): lo que una persona, o quien tiene un rol, no puede
    tocar (`effect` `deny`) o la excepción (`allow`). `builtin`: `admin` o `member`; un rol propio va en
    `role_id`. `entity_id` se guarda para enseñarlo y por si HA no da `registry_id`."""

    __tablename__ = "ha_rules"
    __table_args__ = (
        CheckConstraint(
            "(user_id IS NOT NULL) + (role_id IS NOT NULL) + (builtin IS NOT NULL) = 1", name="ck_ha_rules_subject"
        ),
        CheckConstraint("builtin IN ('admin', 'member')", name="ck_ha_rules_builtin"),
        # Los NULL no chocan entre sí en un índice único: por eso `coalesce`.
        Index(
            "uq_ha_rules_subject_target", "home_id", text("coalesce(user_id, role_id, builtin)"), "target",
            text("coalesce(registry_id, entity_id, device_id, area_id, '')"), text("coalesce(domain, '')"),
            unique=True,
        ),
    )

    id: str = Field(default_factory=_gen_uuid, primary_key=True)
    home_id: str = Field(default=DEFAULT_HOME_ID, foreign_key="homes.id", ondelete="CASCADE")
    user_id: str | None = Field(default=None, foreign_key="users.id", ondelete="CASCADE")
    role_id: str | None = Field(default=None, foreign_key="roles.id", ondelete="CASCADE")
    builtin: str | None = Field(default=None)
    target: str
    entity_id: str | None = Field(default=None)
    registry_id: str | None = Field(default=None)
    device_id: str | None = Field(default=None)
    area_id: str | None = Field(default=None)
    domain: str | None = Field(default=None)
    effect: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class HomeActionRecord(SQLModel, table=True):
    """Una orden a la casa que llegó a la política (I3, #464): quién, sobre qué entidad, qué
    acción y cómo acabó (`outcome`, y `reason` si lo hay: siempre códigos, nunca texto de HA).
    Sin parámetros. `actor` (`machine` o `device`) dice quién fue y no se pierde nunca.
    `client_id` y `user_id` son NULL para la máquina; un aparato retirado sigue ahí, así que su
    fila conserva quién fue, y solo borrar a la persona (que se lleva sus aparatos personales)
    los pone a NULL: por eso «fue la máquina» se lee de `actor`, nunca de esos dos."""

    __tablename__ = "home_actions"

    id: int | None = Field(default=None, primary_key=True)
    home_id: str = Field(default=DEFAULT_HOME_ID, foreign_key="homes.id")
    at: datetime = Field(default_factory=lambda: datetime.now(UTC), index=True)
    actor: str
    client_id: str | None = Field(default=None, foreign_key="clients.id", ondelete="SET NULL")
    user_id: str | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL")
    entity_id: str
    action: str
    outcome: str
    reason: str | None = Field(default=None)


class ToolCallRecord(SQLModel, table=True):
    """Una llamada de un agente a una herramienta de un aparato (#480): quién, qué herramienta y
    cómo acabó (`outcome`, siempre un código). Sin argumentos ni resultados. Sin FK: el registro
    sobrevive a la conversación, al aparato y a la persona, y guarda sus ids tal cual."""

    __tablename__ = "tool_calls"

    id: int | None = Field(default=None, primary_key=True)
    at: datetime = Field(default_factory=lambda: datetime.now(UTC), index=True)
    conversation_id: str | None = Field(default=None)
    user_id: str | None = Field(default=None)
    provider_client_id: str | None = Field(default=None)
    tool: str
    outcome: str
    ms: int | None = Field(default=None)


class AuditEventRecord(SQLModel, table=True):
    """La auditoría unificada (ADR de autorización, §2.7): una decisión de `authorize` y, si se sabe,
    cómo acabó. Solo ids y códigos: nunca argumentos, resultados, texto del usuario ni secretos.
    Sin FK: sobrevive a la persona, al aparato y a la conversación, y guarda sus ids tal cual.
    `detail` es un JSON acotado (`services/audit.py`: claves de una lista cerrada)."""

    __tablename__ = "audit_events"

    id: int | None = Field(default=None, primary_key=True)
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC), index=True)
    trace_id: str
    home_id: str | None = Field(default=None)
    actor_kind: str
    user_id: str | None = Field(default=None)
    role: str
    device_id: str | None = Field(default=None)
    channel: str
    agent_id: str | None = Field(default=None)
    run_id: str | None = Field(default=None)
    action: str
    level: str
    resource_type: str | None = Field(default=None)
    resource_id: str | None = Field(default=None)
    effect: str
    reason: str | None = Field(default=None)
    outcome: str | None = Field(default=None)
    duration_ms: int | None = Field(default=None)
    conversation_id: str | None = Field(default=None)
    provider_device_id: str | None = Field(default=None)
    target: str | None = Field(default=None)
    call_id: str | None = Field(default=None)
    detail: str | None = Field(default=None)


class DeviceProfileRecord(SQLModel, table=True):
    """Un perfil personal de un aparato (Netflix, más adelante Spotify…), enlazado como mucho a
    una persona (#480). El aparato los publica; los que desaparecen se conservan (`seen_at` dice
    cuándo se vieron por última vez). Borrar a la persona deja el perfil sin enlazar."""

    __tablename__ = "device_profiles"

    client_id: str = Field(foreign_key="clients.id", primary_key=True)
    profile_id: str = Field(primary_key=True)
    label: str
    seen_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    user_id: str | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL")


class DisabledToolRecord(SQLModel, table=True):
    """Una herramienta de un aparato que un admin desactivó: no se ofrece al agente ni se puede
    llamar. Sin fila, activa. Retirar el aparato borra las suyas."""

    __tablename__ = "device_disabled_tools"

    client_id: str = Field(foreign_key="clients.id", primary_key=True, ondelete="CASCADE")
    tool: str = Field(primary_key=True)
    disabled_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ToolFamilyRecord(SQLModel, table=True):
    """Qué aparato del hogar tiene una familia del hogar (`tv`, `HOUSEHOLD_FAMILIES`): la que eligió
    un admin (`assigned`) o, si nadie la eligió, el primero que la declaró. Sobrevive a reinicios.
    `client_id` NULL = **vacante**: tuvo dueño y lo perdió (retirado, o un admin la dejó libre);
    nadie la toma hasta que un admin la asigne. Sin fila = nunca tuvo dueño (la toma el primero)."""

    __tablename__ = "tool_families"

    home_id: str = Field(foreign_key="homes.id", primary_key=True, ondelete="CASCADE")
    family: str = Field(primary_key=True)
    client_id: str | None = Field(default=None, foreign_key="clients.id", ondelete="SET NULL")
    assigned: bool = False  # True = un admin; False = el primero que la declaró
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class VocabularyTermRecord(SQLModel, table=True):
    """A word the transcriber should expect (a name, a technical term), of one person
    (`user_id`) or of the household (`user_id` NULL). Personal data: never in logs or
    `audit_events`. `term_key` is the case-folded `term`: the one a duplicate is judged by (in
    code too: SQLite's `lower()` only folds ASCII). `source`: `manual` (the person typed it) or
    `learned` (G2); only a learned one is ever forgotten to make room. `hits` and `last_used_at`
    are for G2's ranking. Deleting the person or the home deletes them."""

    __tablename__ = "vocabulary_terms"
    __table_args__ = (
        # NULL `user_id`s never collide in a unique index, so the household's owner is '' here.
        Index("uq_vocabulary_terms_owner_key", "home_id", text("coalesce(user_id, '')"), "term_key",
              unique=True),
        CheckConstraint("source IN ('manual', 'learned')", name="ck_vocabulary_terms_source"),
    )

    id: int | None = Field(default=None, primary_key=True)
    home_id: str = Field(foreign_key="homes.id", index=True, ondelete="CASCADE")
    user_id: str | None = Field(default=None, foreign_key="users.id", index=True, ondelete="CASCADE")
    term: str
    term_key: str
    source: str
    hits: int = Field(default=0)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_used_at: datetime | None = Field(default=None)


class VocabularyReplacementRecord(SQLModel, table=True):
    """A rule the transcriber applies to its text (`from_text` → `to_text`, whole words), of one
    person or of the household (`user_id` NULL). Same privacy and `source` rules as
    `VocabularyTermRecord`; `from_key` is the case-folded `from_text`. `undo_count` is for G2
    (a rule the person undoes twice is dropped); `last_used_at` is bumped when the transcriber
    reports the rule applied."""

    __tablename__ = "vocabulary_replacements"
    __table_args__ = (
        Index("uq_vocabulary_replacements_owner_key", "home_id", text("coalesce(user_id, '')"),
              "from_key", unique=True),
        CheckConstraint("source IN ('manual', 'learned')", name="ck_vocabulary_replacements_source"),
    )

    id: int | None = Field(default=None, primary_key=True)
    home_id: str = Field(foreign_key="homes.id", index=True, ondelete="CASCADE")
    user_id: str | None = Field(default=None, foreign_key="users.id", index=True, ondelete="CASCADE")
    from_text: str
    from_key: str
    to_text: str
    source: str
    undo_count: int = Field(default=0)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_used_at: datetime | None = Field(default=None)


class VocabularyCandidateRecord(SQLModel, table=True):
    """How many times a person has made the same correction (G2, D-V9/D-V11): the transcriber
    proposes `heard` → `term` and the gateway counts, learning it at the threshold
    (`services/vocabulary_learning.py`). Personal data like the vocabulary itself (never in logs or
    `audit_events`); a learned candidate's row is deleted. `heard_key`/`term_key` are the
    case-folded texts a duplicate is judged by. `blocked_until` is set when the person undid the
    learned rule twice: nothing is counted until then. Pruned 60 days after `last_seen`; deleting
    the person or the home deletes them."""

    __tablename__ = "vocabulary_candidates"
    __table_args__ = (
        UniqueConstraint(
            "home_id", "user_id", "kind", "heard_key", "term_key", name="uq_vocabulary_candidates_key"
        ),
        CheckConstraint(
            "kind IN ('vocabulary', 'replacement')", name="ck_vocabulary_candidates_kind"
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    home_id: str = Field(foreign_key="homes.id", index=True, ondelete="CASCADE")
    user_id: str = Field(foreign_key="users.id", index=True, ondelete="CASCADE")
    kind: str
    heard: str
    heard_key: str
    term: str
    term_key: str
    count: int = Field(default=0)
    first_seen: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_seen: datetime = Field(default_factory=lambda: datetime.now(UTC))
    blocked_until: datetime | None = Field(default=None)


class AutomationRecord(SQLModel, table=True):
    """Un temporizador, un recordatorio o un encargo al agente (`order`, `services/orders.py`; siempre de
    una persona) (`services/automations.py`). `owner_user_id` NULL = del hogar.
    `text` es dato personal: nunca en logs ni en `audit_events`; se borra con su persona y, ya
    terminado, a los 30 días. Una espera guarda `duration_s`; una hora, `local_time` (hora del
    hogar, sin zona) y `days` (`mon,tue`; vacío = una sola vez). `next_at`: cuándo toca o, si ya no
    está activa, cuándo tocó. `request_key` lleva dentro quién la pide: un reintento no crea dos.

    De un encargo: `name` (corto, para enseñarlo; también personal), `agent`, `every_h` (cada cuántas
    horas, en vez de `days`), `options` (JSON), `chat_id` (su chat) y `pause_reason`."""

    __tablename__ = "automations"
    __table_args__ = (
        Index("ix_automations_status_next_at", "status", "next_at"),
        CheckConstraint("kind IN ('timer', 'reminder', 'order')", name="ck_automations_kind"),
        CheckConstraint(
            "status IN ('active', 'paused', 'ended', 'cancelled')", name="ck_automations_status"
        ),
    )

    id: str = Field(default_factory=_gen_uuid, primary_key=True)
    home_id: str = Field(foreign_key="homes.id", ondelete="CASCADE")
    owner_user_id: str | None = Field(default=None, foreign_key="users.id", ondelete="CASCADE")
    created_by_user_id: str | None = Field(
        default=None, foreign_key="users.id", ondelete="SET NULL"
    )
    client_id: str | None = Field(default=None, foreign_key="clients.id", ondelete="SET NULL")
    conversation_id: str | None = Field(
        default=None, foreign_key="conversations.id", ondelete="SET NULL"
    )
    kind: str
    text: str | None = Field(default=None)
    duration_s: int | None = Field(default=None)
    local_time: str | None = Field(default=None)
    days: str = Field(default="")
    next_at: datetime
    status: str = Field(default="active")
    request_key: str = Field(unique=True)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    ended_at: datetime | None = Field(default=None)
    name: str | None = Field(default=None)
    agent: str | None = Field(default=None)
    every_h: int | None = Field(default=None)
    options: str | None = Field(default=None)
    chat_id: str | None = Field(default=None, foreign_key="conversations.id", ondelete="SET NULL")
    pause_reason: str | None = Field(default=None)


class AutomationRunRecord(SQLModel, table=True):
    """Una ejecución de un encargo (`services/orders.py`). `running` se guarda antes de enviar nada: lo
    que siga así al arrancar no se sabe si llegó a hacerse (`unconfirmed`) y no se repite. `client_id`:
    el aparato en cuyo nombre corre. Sin textos: el resultado está en su conversación."""

    __tablename__ = "automation_runs"
    __table_args__ = (
        UniqueConstraint("automation_id", "due_at", name="uq_automation_runs_due"),
        Index("ix_automation_runs_status", "status"),
        CheckConstraint(
            "status IN ('pending', 'running', 'waiting', 'done', 'failed', 'unconfirmed')",
            name="ck_automation_runs_status",
        ),
    )

    id: str = Field(default_factory=_gen_uuid, primary_key=True)
    automation_id: str = Field(foreign_key="automations.id", ondelete="CASCADE")
    conversation_id: str | None = Field(
        default=None, foreign_key="conversations.id", ondelete="SET NULL"
    )
    client_id: str | None = Field(default=None, foreign_key="clients.id", ondelete="SET NULL")
    status: str = Field(default="pending")
    resumed: bool = Field(default=False)  # la siguiente vuelta continúa la de antes
    error: str | None = Field(default=None)  # un código, nunca un texto
    due_at: datetime
    deadline_at: datetime  # sin empezar hasta entonces, ya no se lanza; esperando, se cierra
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    ended_at: datetime | None = Field(default=None)


class NoticeRecord(SQLModel, table=True):
    """Un aviso guardado hasta que alguien lo ve. `automation_id` + `due_at` son únicos: el mismo
    disparo no avisa dos veces. `target_client_id`: el aparato que suena (NULL = el dispositivo de
    avisos). La misma privacidad y limpieza que `AutomationRecord`.

    De un encargo: `run_id`, `outcome` (cómo acabó o qué espera), `sticky` (la tarjeta no se recoge
    sola), `voice` y, si se lee el resultado, `spoken` (su texto, también personal)."""

    __tablename__ = "notices"
    __table_args__ = (
        UniqueConstraint("automation_id", "due_at", name="uq_notices_automation_due"),
        CheckConstraint("kind IN ('timer', 'reminder', 'order')", name="ck_notices_kind"),
    )

    id: str = Field(default_factory=_gen_uuid, primary_key=True)
    home_id: str = Field(foreign_key="homes.id", ondelete="CASCADE")
    owner_user_id: str | None = Field(default=None, foreign_key="users.id", ondelete="CASCADE")
    conversation_id: str | None = Field(
        default=None, foreign_key="conversations.id", ondelete="SET NULL"
    )
    automation_id: str | None = Field(
        default=None, foreign_key="automations.id", ondelete="SET NULL"
    )
    target_client_id: str | None = Field(
        default=None, foreign_key="clients.id", ondelete="SET NULL"
    )
    kind: str
    text: str | None = Field(default=None)
    due_at: datetime
    ring_until: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    seen_at: datetime | None = Field(default=None)
    seen_by_user_id: str | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL")
    seen_by_client_id: str | None = Field(
        default=None, foreign_key="clients.id", ondelete="SET NULL"
    )
    run_id: str | None = Field(
        default=None, foreign_key="automation_runs.id", ondelete="SET NULL"
    )
    outcome: str | None = Field(default=None)
    sticky: bool = Field(default=False)
    voice: str | None = Field(default=None)
    spoken: str | None = Field(default=None)


class GatewayIdentityRecord(SQLModel, table=True):
    """La identidad fija del gateway (#472): `gateway_id`, un UUID que se genera una vez y no
    cambia al reiniciar ni si cambia la IP. Lo publican `/.well-known/fogar-gateway` y el TXT del
    anuncio mDNS, y Home Assistant lo usa de `unique_id`. Una sola fila (`id` = 1). Va en la BD
    y no en un archivo aparte: es la BD la que hace que un gateway sea el mismo (sus aparatos y
    sus claves), y una copia de seguridad o un traslado de gateway.db se lo lleva consigo."""

    __tablename__ = "gateway_identity"
    __table_args__ = (CheckConstraint("id = 1", name="ck_gateway_identity_single_row"),)

    id: int = Field(default=1, primary_key=True)
    gateway_id: str = Field(default_factory=_gen_uuid)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


# El hogar existe siempre: lo crea la migración inicial y, para `create_all` (tests), este DDL.
# Tras crear `clients`, no `homes`: con foreign_keys=ON, SQLite no deja escribir en `homes`
# mientras no exista la tabla a la que apunta `notify_client_id` (y `clients` va detrás de `homes`).
event.listen(
    ClientRecord.__table__,  # type: ignore[attr-defined]
    "after_create",
    DDL(f"INSERT INTO homes (id, name, created_at) VALUES "
        f"('{DEFAULT_HOME_ID}', '{DEFAULT_HOME_NAME}', CURRENT_TIMESTAMP)"),
)
