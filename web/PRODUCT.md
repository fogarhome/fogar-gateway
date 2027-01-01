# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users
El dueño de una instalación casera de Fogar (hoy, una sola persona: Sito). Entra desde el Mac o el móvil, en casa o por Tailscale, para comprobar que todo responde, gestionar y emparejar los clientes (pantalla, voz, Home Assistant, app), revisar sesiones y hablar con Fogar.

## Product Purpose
La web de fogar-gateway es su panel de administración y su cliente de chat. La sirve el propio gateway en `/`, comparte origen con la API y no necesita nada más instalado. Tiene éxito cuando el dueño ve de un vistazo si Fogar funciona y cambia lo que la API permite sin ir a la terminal (`fogar-gw`).

## Positioning
Es la cara de un asistente propio en casa: enseña el estado real del gateway, en vivo y sin adornos, con el lenguaje visual de la pantalla de Fogar (Fogar TV).

## Operating Context
- Pantallas: Conectar (token de administrador), Estado (con el acceso a OpenClaw: permisos, cómo entra y el comando para aprobarlo), Conversaciones (todas las de la casa; las del panel se crean con su agente y se siguen por texto en vivo, las de otros aparatos solo se leen), Sesiones, Clientes (con emparejamiento por código de 6 cifras) y Ajustes (una lista de secciones, `src/lib/ajustes.ts`; hoy, Orquestador: la conexión con OpenClaw y el plugin Fogar, con sus versiones e instalación).
- Datos en vivo por `/admin/state/stream` (fetch, sin EventSource) y endpoints de `/admin/*`; especificación en Obsidian, spec «Web en Vue» del 2026-11-02.
- Voz en la web: fuera de M19 (el chat es solo texto). Cuando llegue, el micrófono solo funciona con HTTPS o en `localhost`.

## Capabilities and Constraints
- Solo enseña lo que el gateway expone hoy; nada se pinta si la API no lo da.
- Credenciales en el navegador: solo el token de administrador; el chat entra con él en el WebSocket (`admin_token`, como el cliente «Panel web»), sin clave de cliente propia. CSP estricta, ningún recurso de fuera, nunca `v-html`; la clave de un cliente solo se ve al crearlo o rotarlo.
- La web es un cliente de administrador: abre códigos de emparejamiento, nunca los teclea.
- Mensajes del chat: estilo Transcripción (todo alineado a la izquierda; lo tuyo en un bloque de piedra y tal cual, lo de Fogar sobre la noche y en Markdown; un push lleva la brasa junto a «Fogar»). Las PR e issues públicas de GitHub salen como tarjeta con su estado (abierta, borrador, fusionada, cerrada) en texto y color.
- Decisiones abiertas: entrar sin pegar el token (enlace con token o código de un solo uso), onboarding en la web (fuera de M17).

## Brand Commitments
- Nombre: Fogar. Textos solo en español, tono cercano y directo («Hola. Conectemos con tu gateway.»).
- Sistema de diseño de fogar-brand (paleta «Lousa con humo de monte», Unbounded + Figtree, línea viva), alineado con Fogar TV; el modo oscuro es el único en la v1.

## Evidence on Hand
Ninguna: no hay testimonios, cifras ni capturas de usuarios. No inventarlos.

## Product Principles
- Decir la verdad del estado: si algo falla o no hay conexión, se ve.
- Lo que se usa cien veces al día va rápido; con teclado nada espera a una animación.
- Menos pantalla y menos código: nada que el gateway no sepa todavía.
- Las credenciales no se enseñan ni se registran más de lo imprescindible.

## Reglas de diseño de Sito
Fuente: Obsidian, «JGW Decisión 2026-12-09 - Reglas de diseño de Sito» (allí van primero las nuevas, con sus palabras).
- **Lo que indica trabajo va debajo de lo que se lee, nunca encima.** «Pensando», cargando, progreso o pasos en curso van bajo el contenido ya visible, nunca encima ni en su lugar: cambian, terminan o desaparecen sin mover nada. Busca la solución que quita el salto, no la que lo esconde.
- **Las marcas de estado no pueden parecer de IA.** Nada de tic dentro de un cuadrado o un círculo relleno, semáforos verde/ámbar/rojo ni iconos genéricos de librería para «bien», «falla» o «conectado». Lo que va bien no se dibuja, lo raro se dice con palabras y solo el fallo lleva marca: el arco roto, en `--error` (`docs/ui/status-marks.md`, elegido el 9 dic de 2026).
- **El estado no siempre lleva palabra.** Una marca puede ir sola cuando la fila o el contexto ya dicen qué es; entonces lleva nombre accesible y se distingue por forma, no solo por color (WCAG 1.4.1).
- **El movimiento es crítico.** Entradas, apariciones y despliegues completos, sin cortes y rápidos; curva, origen y parámetros elegidos con las skills (emil-design-eng, animate, choreograph, animation-performance) y medidos en el navegador.
- **Responsive en todas partes:** 390, 1440 y 2560 px.
- **No le hagas elegir lo que no puede juzgar: recomienda y sigue.** La sala de revisión enseña lo que se va a ver, en palabras llanas; lo técnico (WCAG, cableado, datos) no se pregunta. Si Sito solo dice qué le gusta, valen las recomendaciones del juez y se construye.
- **Lo que ya está resuelto no se pregunta: mira cómo lo hace Claude.** Ante una duda de cómo debe funcionar una pantalla, mira cómo lo hace la app de Claude; si es por comodidad de quien la usa y no por capricho, se hace así, sin montar una sala para algo obvio (`docs/ui/chat-files.md`, 31 dic de 2026).

## Accessibility & Inclusion
WCAG AA en oscuro. Siempre se respeta «reducir movimiento». Todo funciona con teclado y lector de pantalla.
