import asyncio
import logging
import math
import socket
from collections.abc import Callable
from contextlib import asynccontextmanager
from functools import partial

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm.exc import StaleDataError

from fogar_gateway import access, paths
from fogar_gateway._version import __version__
from fogar_gateway.api.agent_routes import router as agent_router
from fogar_gateway.api.announce_routes import router as announce_router
from fogar_gateway.api.approval_routes import router as approval_router
from fogar_gateway.api.auth_routes import router as auth_router
from fogar_gateway.api.automation_routes import router as automation_router
from fogar_gateway.api.config_routes import ConfigState
from fogar_gateway.api.config_routes import router as config_router
from fogar_gateway.api.conversation_routes import router as conversation_router
from fogar_gateway.api.dictation_routes import router as dictation_router
from fogar_gateway.api.events_routes import router as events_router
from fogar_gateway.api.ha_control_routes import prune_actions_loop
from fogar_gateway.api.ha_control_routes import router as ha_control_router
from fogar_gateway.api.ha_home_routes import router as ha_home_router
from fogar_gateway.api.ha_routes import router as ha_router
from fogar_gateway.api.ha_rules_routes import router as ha_rules_router
from fogar_gateway.api.health_routes import router as health_router
from fogar_gateway.api.home_routes import close_person_events
from fogar_gateway.api.home_routes import router as home_router
from fogar_gateway.api.link_routes import router as link_router
from fogar_gateway.api.openai_routes import router as openai_router
from fogar_gateway.api.pairing_routes import INSTANCE_ID
from fogar_gateway.api.pairing_routes import admin_router as pairing_admin_router
from fogar_gateway.api.pairing_routes import public_router as pairing_public_router
from fogar_gateway.api.role_routes import router as role_router
from fogar_gateway.api.routes import router as stream_router
from fogar_gateway.api.system_routes import close_all_state_streams
from fogar_gateway.api.system_routes import router as system_router
from fogar_gateway.api.tools_routes import prune_calls_loop
from fogar_gateway.api.tools_routes import router as tools_router
from fogar_gateway.api.vocabulary_routes import router as vocabulary_router
from fogar_gateway.api.web_routes import WEB_DIR, web_available
from fogar_gateway.api.web_routes import router as web_router
from fogar_gateway.core import server_exit
from fogar_gateway.core.body_limit import BodySizeLimitMiddleware
from fogar_gateway.core.config import settings
from fogar_gateway.core.logging import configure_logging, pin_websockets_logging
from fogar_gateway.core.network import warn_if_open_proxy_config
from fogar_gateway.core.request_id import RequestIdMiddleware
from fogar_gateway.core.startup_checks import (
    acquire_single_process_lock,
    check_speech_settings,
    release_single_process_lock,
    warn_insecure_tokens,
)
from fogar_gateway.core.transport import TransportCaptureMiddleware
from fogar_gateway.db.database import (
    dispose_engine,
    get_engine,
    require_database,
    run_migrations,
)
from fogar_gateway.models.schemas import PROTOCOL_VERSION
from fogar_gateway.services import device_feed, reminder_tools
from fogar_gateway.services.agent_setup import AgentSetup
from fogar_gateway.services.approvals import Approvals
from fogar_gateway.services.audit import AuditUnavailable, prune_audit_loop
from fogar_gateway.services.auth import LoginLimiter
from fogar_gateway.services.authz import Resource
from fogar_gateway.services.automations import Automations
from fogar_gateway.services.channel import ChannelHub
from fogar_gateway.services.conversation_deletion import ConversationDeletion
from fogar_gateway.services.conversations import (
    Conversation,
    ConversationService,
    ConversationTitler,
    TitleCache,
    note_turn_safely,
)
from fogar_gateway.services.db_client import db_client
from fogar_gateway.services.departures import Departures
from fogar_gateway.services.events import EventHub, GroupChanges
from fogar_gateway.services.gateway_identity import load_gateway_id
from fogar_gateway.services.ha import agent_tools as ha_agent_tools
from fogar_gateway.services.ha.home import HomeAssistantHome
from fogar_gateway.services.ha_link import HomeAssistantLink
from fogar_gateway.services.home_isolation import HomeIsolationGuard
from fogar_gateway.services.link_preview import LinkPreviews
from fogar_gateway.services.mdns import (
    Listen,
    MdnsAnnouncer,
    build_txt,
    select_addresses,
    uvicorn_listen,
)
from fogar_gateway.services.notice_speaker import NoticeSpeaker
from fogar_gateway.services.openclaw.client import OpenClawClient
from fogar_gateway.services.openclaw.dispatcher import FrameDispatcher
from fogar_gateway.services.openclaw.models import OrchestratorAccess
from fogar_gateway.services.openclaw.reconnecting import ReconnectingOpenClawClient
from fogar_gateway.services.openclaw.registry import ClientRegistry, TurnRegistry
from fogar_gateway.services.orders import Orders
from fogar_gateway.services.pairing import PairingStore
from fogar_gateway.services.plugin_updates import PluginUpdates
from fogar_gateway.services.presence import DevicePresence
from fogar_gateway.services.reconnection import (
    ConnectionState,
    describe_error,
    to_wire_state,
    traceback_no_message,
)
from fogar_gateway.services.session_registry import SessionRegistry
from fogar_gateway.services.speech.factory import build_stt_provider, build_tts_provider
from fogar_gateway.services.speech.registry import SpeechProviders
from fogar_gateway.services.teardown import Teardown
from fogar_gateway.services.tools.calls import ToolCalls
from fogar_gateway.services.tools.catalog import ToolCatalog
from fogar_gateway.services.tools.plugin_link import PluginLink
from fogar_gateway.services.tools.store import load_settings as load_tool_settings
from fogar_gateway.services.tools.store import may_resolve_sensitive
from fogar_gateway.services.transcriber_candidates import client as candidates_client
from fogar_gateway.services.vocabulary_learning import Pairing, prune_vocabulary_loop

configure_logging(settings.LOG_FORMAT)
logger = logging.getLogger(__name__)


async def start_speech_providers(*providers) -> None:
    """Start the speech providers at once (CI1): with ElevenLabs each start() is a network
    probe, and uvicorn only listens once the lifespan is done.

    Only the orchestrator is fatal: a provider whose start() fails degrades, it must not abort
    startup with OpenClaw already connected and never closed (#110). Anything else (a
    cancellation) is re-raised once every start() has finished, the first provider's first."""

    async def start(provider) -> None:
        try:
            await provider.start()
        except Exception as e:  # noqa: BLE001 — frontera: solo OpenClaw es fatal (#110)
            logger.error("Speech provider %s failed to start (%s)", provider.name, describe_error(e))

    # return_exceptions: a child's cancellation must neither be lost nor leave the other one
    # running unawaited; a cancellation of this task still cancels both (gather does).
    for outcome in await asyncio.gather(*map(start, providers), return_exceptions=True):
        if isinstance(outcome, BaseException):
            raise outcome


@asynccontextmanager
async def lifespan(app: FastAPI):
    # M6f (#218): un solo proceso por base de datos. El estado vivo (sesiones, cachés,
    # ClientRegistry) es por proceso, así que varios workers sobre la misma BD no están
    # soportados. El lock se toma antes que nada y se suelta al final del apagado; si el
    # arranque falla a medias, también (finally). El SO lo libera si el proceso muere.
    # Regla 5 de las rutas (M14c): dónde está cada cosa, antes de tocar nada. De la URL de una BD
    # que no es un fichero solo sale el esquema (podría llevar contraseña).
    config = paths.config_file()
    logger.info(
        "Rutas: base %s · configuración %s%s · BD %s", paths.home(), config,
        "" if config.is_file() else " (no existe)",
        paths.sqlite_file(settings.DATABASE_URL) or settings.DATABASE_URL.split(":", 1)[0],
    )
    if not web_available():
        logger.warning("Sin la web compilada en %s: / no sirve el panel (la API va igual)", WEB_DIR)
    # Decisión 5 de M14c: sin BD se para aquí, antes de que el candado cree data/ y gateway.lock.
    require_database()
    lock_handle = None
    if settings.SINGLE_PROCESS_LOCK:
        lock_handle = acquire_single_process_lock(settings.DATABASE_URL)
    try:
        async with _lifespan_body(app):
            yield
    finally:
        release_single_process_lock(lock_handle)


@asynccontextmanager
async def _lifespan_body(app: FastAPI):
    # config.env as it is when this process starts: `pending_restart` is «it is no longer this».
    app.state.config_state = ConfigState()
    run_migrations()
    logger.info("BD inicializada")
    # Identificador fijo del gateway (#472): lo publican /.well-known y el anuncio mDNS.
    app.state.gateway_id = load_gateway_id(get_engine())
    warn_if_open_proxy_config()
    warn_insecure_tokens(settings)
    # B-r4-2: `websockets` a DEBUG volcaría las tramas de OpenClaw (el connect lleva el token),
    # no solo las de ElevenLabs.
    pin_websockets_logging()
    # Fatal en arranque: un proveedor de pago mal configurado no debe esperar al primer uso.
    check_speech_settings(
        settings, stt_provider=settings.STT_PROVIDER, tts_provider=settings.TTS_PROVIDER
    )

    # Conversaciones (M19): el índice sessionKey → conversación, cargado de la BD, reparte el push.
    conversations = ConversationService()
    await conversations.load()
    turn_registry = TurnRegistry()
    # Quién está conectado ahora (#473): las sesiones de /ws/stream, el puente /ws/ha y /events.
    presence = DevicePresence()
    client_registry = ClientRegistry(conversations.index, presence=presence)
    # Un canal por conversación (5.0, #406): el único dueño de sus runs; reparte cada turno a
    # las sesiones adjuntas. Su orquestador se pone en cuanto existe (el cliente necesita el
    # dispatcher, y el dispatcher los canales).
    channel_hub = ChannelHub(
        index=conversations.index,
        turn_registry=turn_registry,
        note_turn=lambda conversation_id: _count_turn(conversation_id),
        # 2c.3: dónde suena un aviso. Su dispositivo de avisos, leído de la BD en cada aviso
        # (en un hilo), y las sesiones vivas de ese aparato (la más reciente al final).
        notify_device=lambda conversation: db_client.notify_device(
            conversation.home_id, conversation.owner_user_id
        ),
        sessions_of=lambda client_id: [b.turns for b in client_registry.for_client(client_id)],
    )

    def _count_turn(conversation_id: str) -> None:
        channel_hub.spawn(note_turn_safely(conversations, conversation_id), "conversation_turn")

    dispatcher = FrameDispatcher(turn_registry, channel_hub)
    # Acceso a OpenClaw (permisos, emparejamiento): lo actualiza el cliente, lo lee /system/state.
    openclaw_access = OrchestratorAccess()
    inner = OpenClawClient(
        host=settings.OPENCLAW_HOST,
        port=settings.OPENCLAW_PORT,
        tls=settings.OPENCLAW_TLS,
        token=settings.OPENCLAW_TOKEN,
        turn_registry=turn_registry,
        dispatcher=dispatcher,
        access=openclaw_access,
    )
    openclaw = ReconnectingOpenClawClient(
        inner,
        name="openclaw",
        initial_backoff=settings.ORCHESTRATOR_RECONNECT_INITIAL_BACKOFF,
        max_backoff=settings.ORCHESTRATOR_RECONNECT_MAX_BACKOFF,
    )
    channel_hub.orchestrator = openclaw
    openclaw.sealed = conversations.index.sealed  # las que se eliminan: nadie les escribe
    # OpenClaw command and plugin approvals in the chat (chat UI piece 2): wired before connecting
    # so none is missed; the ones from before are recovered with `backfill`.
    approvals = Approvals(conversations.index, channel_hub, openclaw.request)
    dispatcher.on_approval = approvals.on_event
    channel_hub.approval_waiting = approvals.waiting
    app.state.approvals = approvals
    # Never raises: a failed first connect is logged and retried in the background.
    await openclaw.connect()
    channel_hub.spawn(approvals.backfill(), "approvals-backfill")

    # Wired *after* the initial connect on purpose: on_state_change firing
    # CONNECTED on a normal first-time success would send a spurious
    # "restored" notice to every connected-but-idle client, even though
    # nothing was ever broken.
    # `_notification_tasks` holds a strong reference to each fire-and-forget
    # broadcast task so the event loop's weak reference doesn't let it get
    # GC'd mid-flight; discarded (and its failure logged) once it completes.
    _notification_tasks: set[asyncio.Task] = set()

    def _notification_done(task: asyncio.Task) -> None:
        _notification_tasks.discard(task)
        if not task.cancelled() and (e := task.exception()) is not None:
            logger.warning("Aviso de estado a los clientes falló (%s)", describe_error(e))
            logger.debug("aviso de estado: %s", traceback_no_message(e))

    def _broadcaster(service: str) -> Callable[[ConnectionState], None]:
        def _on_state_change(state: ConnectionState) -> None:
            task = asyncio.create_task(
                client_registry.broadcast_status(service, to_wire_state(state))
            )
            _notification_tasks.add(task)
            task.add_done_callback(_notification_done)

        return _on_state_change

    openclaw.on_state_change = _broadcaster("orchestrator")
    # 5.0 PR 2b.2: tras una reconexión, cada canal relee los mensajes en cola de OpenClaw
    # (`chat.history` `pendingInputs`) y confirma o da por perdidos los suyos.
    openclaw.on_connected = channel_hub.reconnected

    # Proveedores de voz singleton (STT_PROVIDER / TTS_PROVIDER), inyectados al bridge.
    stt = build_stt_provider(settings)
    tts = build_tts_provider(settings)

    await start_speech_providers(stt, tts)
    # Wired after start() on purpose (same reason as the orchestrator): a first-time
    # success must not broadcast a spurious "restored".
    stt.on_state_change = _broadcaster("transcriber")
    tts.on_state_change = _broadcaster("tts")
    speech = SpeechProviders(stt, tts)

    app.state.openclaw = openclaw
    app.state.openclaw_access = openclaw_access
    app.state.speech = speech
    app.state.turn_registry = turn_registry  # read by routes.py for queue depths (#219)
    app.state.client_registry = client_registry
    app.state.channel_hub = channel_hub
    events = EventHub(channel_hub, tts=lambda: speech.tts)  # /events de cada aparato (5.0, #412)
    app.state.events = events
    # The dictations waiting for their message, and what is learned from the pair (G2): in
    # memory only; what it learns reaches the person on their `/events`.
    app.state.vocabulary_pairing = Pairing(notify=events.tell_person)  # (home_id, user_id, event)
    # Temporizadores y recordatorios: su reloj recoge al arrancar lo que venció con el gateway apagado.
    app.state.automations = Automations(events)
    app.state.automations_clock = asyncio.create_task(
        app.state.automations.run(), name="automations-clock"
    )
    # Su voz en los aparatos con sesión de audio: al tocar un aviso y al volver el aparato.
    app.state.notice_speaker = NoticeSpeaker(
        app.state.automations, lambda: app.state.speech.tts,
        lambda client_id: [b.turns for b in client_registry.for_client(client_id)],
    )
    app.state.automations.on_ring = app.state.notice_speaker.poke
    app.state.presence = presence
    # Cada conexión o desconexión de un aparato, por /events a quien puede leer /home/devices.
    presence.on_change = lambda client_id, connected, since: events.publish_home(
        device_feed.presence_event(client_id, connected, since),
        personal=presence.is_personal(client_id),
    )
    # El dispositivo de avisos puede escuchar por /events?audio=1 (5c): sus adaptadores cuentan.
    channel_hub.sessions_of = lambda client_id: [
        *(b.turns for b in client_registry.for_client(client_id)),
        *events.sessions_of(client_id),
    ]
    app.state.conversations = conversations
    app.state.conversation_titles = TitleCache()  # títulos de /conversations
    app.state.groups_lock = asyncio.Lock()  # el tope de grupos (conversation_routes)
    # #451: a conversation with no title gets one when its first message's turn opens.
    titler = ConversationTitler(openclaw, app.state.conversation_titles, channel_hub.spawn)
    channel_hub.on_user_message = lambda conv, text: titler.note_message(
        conv.session_key, conv.agent, text
    )

    async def unarchive(conversation: Conversation) -> None:
        if await conversations.set_archived(conversation.id, False):
            events.publish_conversation("conversation_unarchived", conversation)

    channel_hub.on_person_wrote = lambda conv: channel_hub.spawn(unarchive(conv), "unarchive")
    app.state.conversation_deletion = ConversationDeletion(
        conversations, channel_hub, openclaw, approvals, events, app.state.conversation_titles,
        bridges=client_registry.bridges, admin=lambda: openclaw_access.admin,
    )
    # Los cambios de grupos de OpenClaw a /events (5.19), y la caché de grupos al día.
    group_changes = GroupChanges(events, conversations.index, app.state.conversation_titles.forget)
    dispatcher.on_sessions_changed = group_changes.on_sessions_changed
    app.state.session_registry = SessionRegistry()
    app.state.ha_link = HomeAssistantLink()  # el puente de Home Assistant, una conexión (#457)
    app.state.ha_home = HomeAssistantHome()  # la copia de la casa, por su túnel (#462)
    # El registro de acciones de la casa (#464): se poda al arrancar y una vez al día.
    app.state.ha_actions_prune = asyncio.create_task(
        prune_actions_loop(), name="ha-actions-prune"
    )
    # La auditoría unificada de la autorización: se poda al arrancar y una vez al día.
    app.state.audit_prune = asyncio.create_task(prune_audit_loop(), name="audit-prune")
    # What was learned and nobody uses (G2), and the candidates not seen in a while: same rhythm.
    app.state.vocabulary_prune = asyncio.create_task(
        prune_vocabulary_loop(), name="vocabulary-prune"
    )
    # Las herramientas de los aparatos para el agente (#480): el catálogo vivo, las llamadas y el
    # enlace con el plugin Fogar de OpenClaw, y la poda diaria de su registro.
    tool_catalog = ToolCatalog()
    # Lo que decidió un admin (familias del hogar, herramientas desactivadas): sin poder leerlo no
    # se arranca, como sin `gateway_id` (empezar sin ello volvería a activar lo desactivado).
    tool_catalog.load(*load_tool_settings())
    tool_calls = ToolCalls(
        tool_catalog, events, conversations.index,
        # El turno abierto de la conversación: de quién es la llamada del agente (`Actor`).
        turn_of=lambda key: getattr(channel_hub.get(key), "current_turn", None),
        # Who sent a run of the conversation whose turn is not the open one (`RunOrigin`).
        run_of=lambda key, run_id: (
            channel.run_origin(run_id) if (channel := channel_hub.get(key)) is not None else None
        ),
        # A `sensitive` call runs only with an approval in Fogar behind it (one use).
        take_grant=approvals.wait_grant,
    )
    tool_link = PluginLink(openclaw, tool_calls, tool_catalog, conversations.index)
    # The agent's Home Assistant tools (`ha`), served by the gateway while the copy is ready.
    ha_agent_tools.register(tool_catalog, app.state.ha_home)
    reminder_tools.register(tool_catalog, app.state.automations)

    def _tools_changed() -> None:
        tool_calls.catalog_changed()
        tool_link.catalog_changed()

    tool_catalog.on_change = _tools_changed
    conversations.index.on_change = tool_link.catalog_changed  # las audiencias del plugin

    def _openclaw_connected() -> None:
        channel_hub.reconnected()
        app.state.conversation_titles.reconnected()
        tool_link.on_reconnected()
        channel_hub.spawn(approvals.backfill(), "approvals-backfill")
        app.state.agent_setup.poke()
        channel_hub.spawn(app.state.conversation_deletion.resume(), "deletions-resume")
        app.state.home_isolation.reconnected()

    def _openclaw_config_changed() -> None:
        app.state.agent_setup.poke()
        app.state.home_isolation.changed()

    # El agente propio de cada persona: lo crea cerrado en OpenClaw y vigila que siga así.
    app.state.agent_setup = AgentSetup(openclaw, partial(close_person_events, app))
    # La conversación del hogar solo se atiende con OpenClaw aislando las conversaciones.
    app.state.home_isolation = HomeIsolationGuard(openclaw)
    channel_hub.home_refusal = app.state.home_isolation.refusal

    async def _command_gate(client_id: str, conversation: Conversation) -> bool:
        """Una orden de OpenClaw escrita en el chat sale solo de quien puede decidir aprobaciones."""
        return await asyncio.to_thread(may_resolve_sensitive, client_id, Resource(
            "conversation", conversation.id, home_id=conversation.home_id,
            owner_user_id=conversation.owner_user_id, agent=conversation.agent.lower(),
        ))

    channel_hub.command_gate = _command_gate
    # Personas y agentes de baja: pasado su plazo, se borra lo suyo.
    app.state.departures = Departures(
        lambda: app.state.agent_setup, app.state.conversation_deletion, conversations, events,
        app.state.conversation_titles,
    )
    app.state.departures_task = asyncio.create_task(app.state.departures.run(), name="departures")
    dispatcher.on_config_changed = _openclaw_config_changed
    app.state.agent_setup_task = asyncio.create_task(app.state.agent_setup.run(), name="agent-setup")
    openclaw.on_connected = _openclaw_connected
    channel_hub.spawn(app.state.conversation_deletion.resume(), "deletions-resume")
    # Los encargos programados: lanza los que el reloj deja pendientes y avisa de cómo acaban.
    app.state.orders = Orders(
        app.state.automations, channel_hub, conversations, approvals,
        revalidate=db_client.revalidate,
        connected=lambda: openclaw.state == ConnectionState.CONNECTED,
        tools_sent=tool_link.catalog_sent,
    )
    app.state.orders_task = asyncio.create_task(app.state.orders.run(), name="orders")
    app.state.tool_catalog = tool_catalog
    app.state.tool_calls = tool_calls
    app.state.tool_link = tool_link
    app.state.tools_known = tool_link.known
    app.state.tools_prune = asyncio.create_task(prune_calls_loop(), name="tools-calls-prune")
    tool_link.start()
    # Las versiones publicadas del plugin y su instalación desde el gateway.
    plugin_updates = PluginUpdates(
        lambda: tool_link.state()["version"], tool_link.refresh,
        tools=lambda: {name for names in tool_link.known().values() for name in names},
    )
    app.state.plugin_updates = plugin_updates
    app.state.plugin_check = asyncio.create_task(
        plugin_updates.refresh_loop(), name="plugin-releases"
    )
    app.state.pairing = PairingStore()  # códigos de emparejamiento, en memoria (#317)
    app.state.login_limiter = LoginLimiter()  # intentos de inicio de sesión, en memoria (M20)
    app.state.link_previews = LinkPreviews()  # tarjetas de PR e issues de GitHub del chat
    # Anuncio mDNS para Home Assistant (#472): se registra en segundo plano y nunca para el
    # arranque; un fallo queda como aviso y en /system/state.
    app.state.mdns = _build_mdns(app.state.gateway_id)
    app.state.mdns.start()

    # D1: uvicorn waits for every open response before running the shutdown below, so from the
    # moment it starts stopping the long-lived streams end now (each one as its own end: 25 s,
    # `/home/ha/stream` 600 s).
    def _end_streams() -> None:
        close_all_state_streams()
        events.end_streams()
        app.state.ha_home.cut_listeners()

    app.state.server_exit = asyncio.create_task(
        server_exit.watch(_end_streams), name="server-exit-watch"
    )

    try:
        yield
    finally:
        # uvicorn closes every WebSocket (1012) and waits for its handler before this
        # runs, so each session has already closed itself (close_all) by now.
        # 1. Unhook the state-change broadcasts first (G-68): nothing closing below
        #    may schedule a new notification task.
        openclaw.on_state_change = None
        openclaw.on_connected = None
        tool_catalog.on_change = None
        app.state.ha_home.on_ready_change = None
        conversations.index.on_change = None
        dispatcher.on_sessions_changed = None
        dispatcher.on_config_changed = None
        group_changes.close()
        stt.on_state_change = None
        tts.on_state_change = None
        # The devices' /events let go of their channels before those close.
        presence.on_change = None
        presence.close()
        app.state.events.close_all()
        # Every step runs even if the lifespan is cancelled; failures go to DEBUG (#221).
        async with Teardown("apagado") as td:
            await td.cancel(app.state.server_exit, "end of the streams on stopping")
            # 1b. El anuncio mDNS se retira lo primero: el gateway ya no acepta conexiones.
            await td.step(app.state.mdns.aclose(), "anuncio mDNS")
            # 2. Speech providers, then OpenClaw.
            for provider in (speech.stt, speech.tts):
                await td.step(provider.aclose(), f"cierre del proveedor {provider.name}")
            await td.step(app.state.conversation_titles.aclose(), "títulos de conversaciones")
            await td.step(app.state.ha_home.aclose(), "copia de la casa de Home Assistant")
            await td.cancel(app.state.automations_clock, "reloj de recordatorios")
            await td.cancel(app.state.orders_task, "encargos programados")
            await td.step(app.state.orders.aclose(), "encargos en marcha")
            await td.step(app.state.notice_speaker.aclose(), "voz de los avisos")
            await td.cancel(app.state.ha_actions_prune, "poda del registro de la casa")
            await td.cancel(app.state.tools_prune, "poda del registro de herramientas")
            await td.cancel(app.state.audit_prune, "poda de la auditoría")
            await td.cancel(app.state.vocabulary_prune, "caducidad del vocabulario")
            await td.step(app.state.vocabulary_pairing.aclose(), "aprendizaje del vocabulario")
            await td.step(candidates_client.aclose(), "cliente de candidatos del transcriptor")
            await td.cancel(app.state.departures_task, "bajas")
            await td.cancel(app.state.agent_setup_task, "agentes propios")
            app.state.home_isolation.close()
            await td.cancel(app.state.plugin_check, "consulta de versiones del plugin")
            await td.step(plugin_updates.aclose(), "instalación del plugin Fogar")
            # Antes que OpenClaw: sus llamadas en vuelo se cierran y se registran.
            await td.step(tool_link.aclose(), "enlace con el plugin Fogar")
            # Los turnos que siguen en los canales (sin nadie adjunto) antes que OpenClaw.
            await td.step(
                channel_hub.aclose(settings.SESSION_TEARDOWN_S), "canales de conversación"
            )
            await td.step(openclaw.close(), "cierre de OpenClaw")
            # 3. Notification tasks still in flight.
            for task in list(_notification_tasks):
                await td.cancel(task, "aviso de estado")
            # 4. Dispose the DB engine last — nothing above touches the DB.
            dispose_engine()


def _build_mdns(gateway_id: str) -> MdnsAnnouncer:
    """El anuncio con el puerto y el TLS del uvicorn que sirve (o los de `fogar-gw serve`)."""
    from fogar_gateway.cli.serve import PORT

    listen = uvicorn_listen() or Listen(settings.GATEWAY_HOST or "0.0.0.0", PORT, False)

    def addresses(bind: str) -> list[str]:
        import ifaddr

        return select_addresses(bind, ifaddr.get_adapters(), access.lan_ip())

    return MdnsAnnouncer(
        mode=settings.MDNS_ANNOUNCE,
        in_docker=access.in_docker(),
        listen=listen,
        addresses=addresses,
        txt=build_txt(
            version=__version__,
            gateway_id=gateway_id,
            instance_id=INSTANCE_ID,
            protocol=PROTOCOL_VERSION,
            https=listen.https,
        ),
        hostname=socket.gethostname(),
    )


app = FastAPI(
    title="Fogar Gateway",
    description="Puerta de entrada de Fogar en casa: aparatos, OpenClaw, voz y administración.",
    lifespan=lifespan,
    # Sin /docs, /redoc ni /openapi.json: el mapa de la API no se publica y Swagger no carga
    # scripts de un CDN en el origen del panel (auditoría 3.0, D-4).
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)



def _json_safe(value):
    """Sustituye NaN/Infinity por su texto: no son JSON válido y romperían el 422."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


@app.exception_handler(RequestValidationError)
async def _validation_error_handler(request: Request, exc: RequestValidationError):
    # Mismo cuerpo que el handler por defecto de FastAPI ({"detail": [...]}), pero un
    # `NaN`/`Infinity` en la entrada ya no convierte el 422 en 500 (#217). Sin `input`: el 422
    # nunca refleja el cuerpo (claves, códigos o megas de basura; auditoría 3.0, D-3).
    errors = [{k: v for k, v in e.items() if k != "input"} for e in exc.errors()]
    return JSONResponse(
        status_code=422,
        content=jsonable_encoder({"detail": _json_safe(errors)}),
    )


@app.exception_handler(AuditUnavailable)
async def _audit_unavailable_handler(request: Request, exc: AuditUnavailable):
    # Un acto de `manage` que no se pudo apuntar no se hace (ADR §2.7): mismo cuerpo que `/home/ha`.
    return JSONResponse(status_code=503, content={"detail": {"code": "audit_unavailable"}})


@app.exception_handler(StaleDataError)
async def _stale_data_handler(request: Request, exc: StaleDataError):
    # The row a route was changing was deleted meanwhile (a person's removal cascades to their
    # devices, #379): the same 404 as if it had been gone when the route started.
    return JSONResponse(status_code=404, content={"detail": "Not found"})


app.add_middleware(RequestIdMiddleware)
# Captures uvicorn's transport per WebSocket so a slow client can be dropped (issue #130 S2).
app.add_middleware(TransportCaptureMiddleware)
# La última que se añade es la más externa: corta el cuerpo antes de cualquier parseo (D-3).
app.add_middleware(BodySizeLimitMiddleware)

app.include_router(stream_router)  # WS /ws/stream
app.include_router(ha_router)  # WS /ws/ha (#457, puente de Home Assistant)
app.include_router(openai_router)  # HTTP /v1/*
app.include_router(health_router)  # HTTP /healthz, /ready
app.include_router(auth_router)  # HTTP /auth/* (M20)
app.include_router(system_router)  # HTTP /system/* (5.0)
app.include_router(config_router)  # HTTP /system/config/voice, /system/restart (dashboard voice settings)
app.include_router(home_router)
app.include_router(agent_router)  # HTTP /home/agents, /home/users/{id}/agent
app.include_router(role_router)  # HTTP /home, /home/users, /home/devices (5.0)
app.include_router(announce_router)  # HTTP /home/devices/{id}/say (#471)
app.include_router(vocabulary_router)  # HTTP /me/vocabulary*, /homes/{id}/vocabulary* (G1)
app.include_router(ha_home_router)  # HTTP /home/ha (#462, copia de la casa de HA)
app.include_router(ha_control_router)  # HTTP /home/ha (#464, control, ajustes y registro)
app.include_router(ha_rules_router)  # HTTP /home/ha/rules (qué no puede tocar cada quien)
app.include_router(tools_router)  # HTTP /tools/*, /home/tools/calls (#480)
app.include_router(conversation_router)  # HTTP /conversations
app.include_router(automation_router)  # HTTP /automations, /notices (recordatorios y avisos)
app.include_router(events_router)  # HTTP /events (5.0, SSE por aparato)
app.include_router(dictation_router)  # WS /speech/dictation (5.0, dictado)
app.include_router(link_router)  # HTTP /links/preview (tarjetas de enlaces del chat)
app.include_router(approval_router)  # HTTP /approvals, /conversations/{id}/approvals (piece 2)
app.include_router(pairing_public_router)  # HTTP /.well-known/fogar-gateway, /pair
app.include_router(pairing_admin_router)  # HTTP /home/pairing
# La web va la última: su GET /{path} recoge lo que no es de la API (rutas de Vue).
app.include_router(web_router)  # HTTP / (panel)
