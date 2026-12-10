# Status marks («marcas de estado»): build contract

Normative spec for how the web panel says the state of things: services, devices, people,
permissions, notices, installs and the chat's steps. Chosen 2026-12-09 by Sito in the design flow
(step 5, round 1), taking every recommendation of the judge: direction **B · Silencio** with **one
failure shape** (the broken arch of direction A), nothing drawn for «all good», at most one moving
element, canvas threads that show state, device presence wired, line icons left for a later piece.
Discarded: A · Glifo propio (its «full» mark on every row was the tick in a new costume) and
C · Línea viva (it cuts the brand's living line, which `marca/reglas.md` forbids). Notes in Obsidian:
«JGW Tarea 2026-12-09 - Iconos y señales de estado» and «JGW Decisión 2026-12-09 - Reglas de diseño
de Sito». "Must" is normative; every string in «» is exact.

## 1. The rule

1. **What is fine draws nothing.** Connected, active, done, approved, in live: the data or the word,
   no mark. In dense lists even the word is visually silent and stays for the screen reader
   (`FgEstado callado`).
2. **The odd thing is said in words**, in its own phrase and place: «reconectando, 14 intentos»,
   «Falta aprobarlo en OpenClaw», «Desactivada», «sin administrar», «Sin terminar».
3. **Only a failure has a mark**: the hearth's **broken arch** (an arch whose right side has fallen,
   over its floor), in `--error`, with its phrase in `--error` weight 550. The shape tells it apart
   without colour (WCAG 1.4.1).
4. **One alarm colour.** `--error` only for what failed (a service that does not answer, a failed
   step or install, a stopped chat, an error toast). Never for a person's «no» (rejected), a closed
   PR, something switched off on purpose, or a destructive button. `--correcto`, `--degradado` and
   `--contra` are not used for state.
5. **The slot stays.** Where a mark can appear in a row, its 14 px slot is reserved (`hueco`), so a
   row never moves when its state changes.
6. **Motion only for work in progress, at most one element per turn, never a loop past 5 s**
   (WCAG 2.2.2). No spinners: an install in progress is its sentence («Instalando 0.4.0…»).

## 2. The mark

```
viewBox 0 0 16 16, stroke currentColor (= --error), round caps and joins
M2.6 13.4V8.6a5.4 5.4 0 0 1 4.1-5.25   left side and top of the arch, stopping short
M9.7 5.2l3.7 8.2                       the right side, fallen
M1.1 13.4h13.8                         the floor
```

Stroke 1.6 at 14 px, 1.75 at 12 px. Drawn at 14 px (default) or 12 px (chat status line). Always
`aria-hidden`: the phrase beside it says the state. Defined once in `FgEstado.vue` and once in
`ToolStack.vue` (render function); keep them identical.

## 3. `FgEstado`

`<FgEstado tono="ok|warn|bad|off" texto? tam? hueco? callado?>`

| tono | Mark | Phrase |
|---|---|---|
| `ok` | none | as is; with `callado`, screen reader only |
| `warn` | none | `--hueso` |
| `off` | none | `--hueso-tenue` |
| `bad` | broken arch, `--error` | `--error`, weight 550 |

Slot content (children) keeps the surrounding colour: use it when the phrase is a name that must not
turn pink (the canvas node «Transcripción»).

## 4. Where it applies

| Place | Fine | Odd | Failed |
|---|---|---|---|
| Estado canvas nodes | name; meta «Fogar · conectado» | meta «reconectando, N intentos» / «apagada en la configuración» (tenue) | arch + name; «no responde» in `--error` |
| Estado canvas threads | whole | reconnecting: whole · switched off: dotted, dim | cut in the middle (`--hueso-tenue`) |
| Canvas note | «El hilo encendido es un turno que está pasando ahora. Un hilo cortado es un servicio que no responde, y se reintenta solo; uno punteado, uno apagado a propósito.» Hidden below 760 px, where there are no threads. |||
| OpenClaw permissions | «Leer · Escribir · Administrar» | the missing one in tenue: «sin administrar» | — |
| Devices list, «Ahora» | «desde 07:02» (tenue, tabular), «Conectado,» for the reader; «ahora» / «puente» when there is no time | empty cell, «Sin sesión» for the reader | — |
| Devices tab | «Activos 40 · 3 conectados» (the count only when some are) |||
| Device page | «conectado ahora» | «desactivado» (tenue) | — |
| «Borrar» zone | plain «Borrar» heading: not a state, no mark |||
| People | «Activa» for the reader only | «Desactivada» (tenue) | — |
| Toasts | no mark, leave after 5 s | no mark | arch + 1 px `--error` outline, stays until closed |
| Plugin install | «Instalando 0.4.0…», no spinner | — | arch + sentence in `--error` |
| Chat status line | live: nothing visible, «En vivo» for the reader; the line keeps 20 px so the box never jumps | «Conectando…» (tenue), «Se cortó la conexión. Reconectando…» | stopped banner: arch + sentence |
| Chat steps (ToolStack) | done: no mark, duration · running: «En curso» + live seconds | «Sin terminar» (tenue) · approvals: their sentence («Aprobado por Ana», «Rechazado por Ana», «Caducó sin respuesta»), no mark | arch + «Falló» |
| Chat summary line | «3 pasos · 8,1 s» | below a 480 px container the approval pieces hide when a step count is there (never «1 pe…») | «1 fallido» in `--error`, arch in the slot |
| Approval receipts | «Ejecutar un comando · Aprobado por Ana.», no ✓/✕ |||
| GitHub badges | the icon's shape says the state; open in `--hueso-suave`, the rest `--hueso-tenue`; no green, purple or red |||

## 5. Presence (#473)

The devices list reads `connected` / `connected_since` from `GET /home/devices` and follows
`device_connected`, `device_disconnected`, `device_added`, `device_updated` and `device_removed` on
the tab's `/events` (`stores/clients.ts` `follow()`; a `resync` re-reads the list). A device holding
only `/events` counts as connected. A live `/ws/stream` session still counts too.

## 6. Out of scope (later pieces)

- The line icons (`FgIcono`, Lucide-like): a piece of their own after this one.
- fogar-brand: the broken arch is the panel's for now; it goes to `marca/` as *propuesto* when the
  brand repo can be written.
