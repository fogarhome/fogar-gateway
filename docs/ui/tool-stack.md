# Tool stack («pila de herramientas»): build contract

Normative spec for the web panel's tool stack. Chosen 2026-12-09 by Sito in the design flow
(step 5, round 2): direction **Renglón**, motion **Cortina**, live line **(c)**. Discarded:
Margen, Cronograma (round 1); Desde el renglón, Mínimo (motion). Decision note in Obsidian:
«JGW Decisión 2026-12-08 - Flujo de diseño de UI». Wire contract: [`client-protocol.md`](../client-protocol.md)
§5 «`turn_step`: los pasos del turno» and §20 (approvals). Tokens: `web/src/styles/tokens.css`
(no new tokens). "Must" is normative; every string in «» is exact. **The marks (✓, ▲, rings) in this
document were replaced on 2026-12-09 by [`status-marks.md`](status-marks.md)**, which wins where they differ.

> **Changed 2026-12-10 (5.10, Sito after testing on green-house), wins over the rest of this document:**
>
> 1. **Each stack in its place.** The steps go where they happened in the reply: those before any
>    text above it, those after it below, those in between at their point (`replyPieces` in
>    `lib/toolStack.ts`; live, a step's place is the reply's length when it first arrives; in the
>    history, the step's `at`). Steps at the same point make one stack; stacks are keyed `g0`, `g1`…
>    by order. A stack is live while nothing follows it or one of its steps still runs; with several
>    stacks each shows its own span (first start → last end), one alone the turn's times. With no
>    steps, a live turn ends in the empty «Pensando» stack, the same `g0` its first step fills.
>    Joining mid-turn, the steps so far go after the text so far (the snapshot has no places).
> 2. **Real names, never «una herramienta externa».** A known tool keeps its phrase (§4); `tv_*`
>    and `ha_*` as before; a server tool (`<server>__<tool>`, `mcp__` dropped) reads «Usando
>    <Server>» (underscores and dashes as spaces, first letter up) with its own tool name on the
>    second line; any other name reads «Usando <name>» (cut at a word ~40); `null` reads «Usando una
>    herramienta». Type: the known one, else the server or the name in lowercase; `null` «herramientas».
> 3. **What the call did.** The second line is the tool's own name (server tools) and the call's
>    `detail` (the command, the query, the path…) joined by « · », cut at a word ~80 with `title`
>    and `dir="auto"`; the screen reader hears it after the row's sentence.
> 4. **Rows open.** A step with `input` or `output` is a `<button>` (`aria-expanded`,
>    `aria-controls`, a 12 px chevron in a fifth column) that unfolds, with the same Cortina motion,
>    «Entrada» and «Salida» («Error» in `--error` for a failed step): monospace 12.5 px, `pre-wrap`,
>    at most 240 px tall and scrolling inside (`tabindex="0"`, labelled by its title), as text, never
>    HTML. Sito reversed «ni argumentos ni resultados» (2026-12-08) for this.
> 5. **One step alone** says what it did on the line («Buscando herramientas · 1,2 s»), not «1 paso».
>
> **Changed again 2026-12-10 (5.10.1):** 6. **The live line follows the turn.** Folded and live, it
> shows the step that runs (the first, «y N más» if several) or, with none running, the last one
> done, then what it does (`stepSub`, tone `detail`: dim, the first piece to ellipsize), then
> «N pasos» from the second step, the failures and the counter: «Usando Obsidian · vault_read ·
> Diario/hoy.md · 2 pasos · 4 s». «N pasos» alone no longer stands for what is happening.

## 1. Purpose

Show what Fogar did to produce a reply (tools used, failures, approvals, time) in one quiet line
**below** the reply, expandable into a list. Below, live and done (Sito, 2026-12-09): the line can
change, end or leave without moving the text above it, and Fogar can keep working while its text
is already on screen. The reply stays the main thing: the stack never moves,
covers or delays it.

## 2. Anatomy

```
Fogar · 14:02                                ← header; «· 14:02» hidden while live
Reply text …                                    ← never moved by the stack below it
[›] ⌒ 3 pasos · 1 fallido · memoria, tele y casa · 8,1 s     ← the line: one <button> (⌒ = broken arch)
      Buscando en la memoria            0,6 s   ┐
    ⌒ Usando la tele          Falló     5 s     │ the list (<ol>), collapsed by default
      Usando la casa                    0,9 s   ┘
    [Ver N pasos más]                           ← only when rows are cut (§5)
```

- **The line** (`<button>`): chevron (16 px, `--hueso-tenue`) · icon slot (fixed 16 px, so text
  never shifts when the icon changes) · summary text · counter (live) or total (done).
- **The list** (`<ol>`): one row per step or resolved approval. Row grid: icon (16 px) · phrase
  (`1fr`, ellipsis) · state word (`auto`) · duration (`auto`, right-aligned). A second line
  (`.sub`) holds the approval result or an unknown tool's clean name.
- **Marks** (superseded 2026-12-09 by [`status-marks.md`](status-marks.md)): only a failed step has
  one, the broken arch in `--error` (14 px); done, running, unfinished and approvals draw nothing and
  keep the empty 16 px slot; running says «En curso», unfinished says «Sin terminar» (tenue). The
  rest of this item describes the old icons: approvals were a line circle with ✓ (approved), ✕ (denied), clock (expired),
  short dash (resolved), all `currentColor`. No filled squares (they read as checkboxes).
- **Live region**: one visually hidden `aria-live="polite"` element per live message (§4, §8).

## 3. States

L = collapsed line. R = rows when expanded. «·» separators are `--hueso-tenue`; «N fallido(s)»
is `--error`. Example data from the round 2 room.

| # | State | L (visible) | R / notes |
|---|---|---|---|
| 1 | Live, one tool, no text yet | ring «Ejecutando un comando · 3 s» | «Ejecutando un comando · En curso · 3 s» |
| 2 | Live, two at once, text arriving | ring «Leyendo una página y 1 más · 6 s» | ✓ «Buscando en la web 3,1 s»; «Leyendo una página · En curso · 2 s»; «Ejecutando un comando · En curso · 2 s». Reply text grows above it, pushing the line down |
| 3 | Done, 1 tool | ✓ «1 paso · web · 2,9 s» | ✓ «Buscando en la web 1,8 s» |
| 4 | Done, 4 tools + table | ✓ «4 pasos · comandos, web y páginas · 13 s» | Reply table capped at 860 px (§6) |
| 5 | Done, a step failed | ▲ «3 pasos · 1 fallido · memoria, tele y casa · 8,1 s» | ▲ «Usando la tele · Falló · 5 s» (gerund kept, Sito's choice A) |
| 6 | Done, 12 tools | ✓ «12 pasos · 40 s» (5 types > 3: none shown) | 10 rows + «Ver 2 pasos más» |
| 7 | Done, approval resolved | ✓ «2 pasos · 1 permiso · comandos · 19 s» | «Permiso para ejecutar un comando» / «Aprobado por Sito» (2 lines, never clamped) |
| 8 | Worst case: 40 rows, long name, minutes | ▲ «39 pasos · 1 permiso sin respuesta · 3 fallidos · 7 min 22 s» | Failures and approvals visible before «Ver 30 pasos más» |
| 9 | Live end to end | «Pensando» → «Ejecutando un comando · 1 s» → … → «4 pasos · 8 s» (nothing running, text arriving) → done ✓ «4 pasos · comandos, web y páginas · 9 s» | One announcement at the end (§4) |
| 10 | Live, text before the first tool | ring «Pensando» from `turn_start`, reply text above it; then «Ejecutando un comando · 5 s» | The line exists from `turn_start`: the first tool only changes its text, nothing jumps |
| 11 | Done, 0 steps and 0 approvals | nothing | The stack is removed at `turn_end` (close motion, §7); the reply above it does not move |

**Reopened** (from history; any of 3–8): same component, no durations anywhere, no total, no
duration column (not «—»). L: ✓ «4 pasos · comandos, web y páginas»; ▲ «3 pasos · 1 fallido ·
memoria, tele y casa». Rows: ✓ «Buscando en la web»; ▲ «Usando la tele · Falló». History has no
approvals and no running steps.

**Unfinished step** (still `running` at `turn_end`, wire rule): no mark, the word «Sin terminar» (status-marks.md),
no duration; counted in «N pasos».

**Disabled line**: live with 0 rows the button has `aria-disabled="true"`, chevron at opacity
0.35, click does nothing.

## 4. Copy

### Tool name → phrase (also once finished; no «…» anywhere)

| `name` | Phrase | Type (summary) |
|---|---|---|
| `exec` | Ejecutando un comando | comandos |
| `process` | Revisando un proceso | procesos |
| `read` | Leyendo un archivo | archivos |
| `write` | Escribiendo un archivo | archivos |
| `edit`, `apply_patch` | Editando un archivo | archivos |
| `web_search` | Buscando en la web | web |
| `web_fetch` | Leyendo una página | páginas |
| `browser` | Usando el navegador | navegador |
| `memory_search`, `memory_get` | Buscando en la memoria | memoria |
| `sessions_spawn` | Pidiendo ayuda a otro agente | otro agente |
| `image` | Mirando una imagen | imágenes |
| `pdf` | Leyendo un PDF | PDF |
| `tts` | Preparando la voz | voz |
| `cron` | Programando una tarea | tareas |
| `message` | Enviando un mensaje | mensajes |
| `tv_*` | Usando la tele | tele |
| `ha_*` | Usando la casa | casa |
| any other identifier | Usando una herramienta externa + clean name (below) | herramientas externas |
| `null` | Usando una herramienta externa (no second line) | herramientas externas |

Lookups use own-property checks (`Object.hasOwn`), so `constructor`, `__proto__` fall to
"other". Add these as new maps in `web/src/lib/labels.ts` (`TOOL_STEP`, `TOOL_TYPE`);
`TOOL_PROGRESS` and its «…» stay as they are for `.trabajando` (out of scope, §12).

**Unknown tool, clean name** (decision B(b)): shown dim (`--hueso-tenue`, 12.5/18 px) on the second
line, only when expanded. Clean = drop everything up to the last `__` (MCP prefix), replace runs of
non-letters/digits with one space, trim, lowercase; cut at a word boundary at ~40 characters with
«…». If the result is empty, no second line (never a fallback like «una herramienta»). The element
has `title` = full clean name and `dir="auto"`. Screen-reader prefix «Nombre: ».

**Failure**: state column «Falló». **Running**: «En curso» (`--hueso-tenue`).

### Approvals (from `approval_resolved`)

Phrase: «Permiso para » + the approval `title` with its first letter lowercased (rendered as text).
Second line by `decision`:

| decision | Second line (`by` present / `by` null) | Summary piece | Announcement tail |
|---|---|---|---|
| `approved` | «Aprobado por {by}» / «Aprobado» | «N permiso(s)» | none |
| `denied` | «Rechazado por {by}» / «Rechazado» | «N permiso(s) rechazado(s)» | «, N permiso(s) rechazado(s)» |
| `expired` | «Nadie respondió a tiempo» | «N permiso(s) sin respuesta» | «, N permiso(s) sin respuesta» |
| `resolved` | «Ya no está pendiente» | «N permiso(s)» | none |

Approvals have no duration and are not counted in «N pasos».

### The line

- **Live, a step running**: «{phrase of the first running}» or «{phrase} y N más» when several
  run (never «y 1 paso más»).
- **Live, nothing running** (option c): «Pensando» until the first tool step; after it,
  «N pasos». Never «Respondiendo». Approvals alone do not end «Pensando».
- Live, then if any failed: « · N fallido(s)»; then the counter « · 6 s» (absent below 1 s).
- **Done**: pieces in this order, joined by « · »: «N pasos» · approval pieces (table above) ·
  «N fallidos» · types (only if ≤ 3 distinct, in first-use order, joined «a, b y c»; hidden in a
  container < 560 px) · total. «1 paso», «1 fallido», «2 fallidos».
- **Reopened**: same as done without total.
- **«Ver N pasos más»** (N = hidden rows; «Ver 1 paso más»); if hidden rows include failures,
  append «, N fallido(s)». Expanded: «Ver menos».

### Screen reader

| Element | Accessible text |
|---|---|
| Line, done | «Pasos de esta respuesta: 3 pasos, 1 fallido, memoria, tele y casa, 8,1 segundos» (types included whenever ≤ 3, at any width) |
| Line, live | «Pasos de esta respuesta. En curso: Leyendo una página y 1 más, 1 fallido» (no counter) |
| Line, reopened | «Pasos de esta respuesta: 4 pasos, comandos, web y páginas» |
| Row done / failed / running | «Buscando en la web: hecho, 1,8 segundos» · «Usando la tele: ha fallado, 5 segundos» · «Leyendo una página: en curso» |
| Row unfinished / reopened | «Leyendo una página: sin terminar» · «Buscando en la web: hecho» |
| Row unknown tool | «Usando una herramienta externa: hecho, 1,8 segundos. Nombre: knowledge reconcile evidence…» |
| Row approval | «Permiso para ejecutar un comando: aprobado por Sito» (the second line, lowercased first letter) |
| «Ver N pasos más» | «Ver 30 pasos más, todos hechos» when every hidden row is done; else the visible text |
| List | `aria-label` «Pasos y lo que tardó cada uno» (live/done), «Pasos» (reopened) |

Visible fragments carry `aria-hidden="true"`; each row has one visually hidden sentence.

**The single announcement** (polite, once, ~60 ms after `turn_end`; never during the turn, never
for history):

| Case | Text |
|---|---|
| `reason: done`, ≥ 1 step | «Fogar ha terminado: 3 pasos en 8,1 segundos, 1 de ellos ha fallado.» (2+: «, 2 de ellos han fallado»), then approval tails, then «.» |
| `done`, 1 step | «Fogar ha terminado: 1 paso en 2,9 segundos.» |
| `done`, 0 steps | «Fogar ha terminado.» (with approval tails: «Fogar ha terminado: 1 permiso rechazado.») |
| `error`, `cancelled`, `interrupted`, `timeout`, `replaced` | «Fogar no ha podido terminar» + the same tail («: 3 pasos en 8,1 segundos, …») or «.», then why, the message's own notice («Se paró.», «Falló: …»), which is then not read again (`aria-live="off"`) |
| `closed` | nothing (the session is leaving) |

### Durations

| Value | Visible | Spoken |
|---|---|---|
| < 0.1 s | «<0,1 s» | «menos de 0,1 segundos» |
| < 9.95 s | one decimal, `,0` dropped: «1,8 s», «5 s» | «1,8 segundos», «1 segundo», «5 segundos» |
| < 60 s | «12 s» | «12 segundos» |
| < 1 h | «4 min 12 s», «4 min» | «4 minutos y 12 segundos» |
| ≥ 1 h (rounded to minutes) | «1 h 5 min», «2 h» | «1 hora y 5 minutos» |
| negative, non-finite, or done without `ms` | «—» | omitted |
| live counters | whole seconds, floored, empty below 1 s (never «0 s»), then the same min/h format | not spoken |
| history | nothing, no column | nothing |

Locale `es-ES` (decimal comma). The total is the whole turn (client clock from `turn_start` to
`turn_end`), not a sum of steps.

## 5. Data contract

- **Source**: `turn_step` (`turn_id`, `step`, `name`, `state`, `ms`), only with `"status"` in
  `output_mode`. Key rows by `step`; a repeated `step` updates that row in place (never re-renders
  the list). `ms` → seconds for display; `ms` is `null` while running.
- **Approvals**: `approval_resolved` has no `turn_id`. Place it as a row (keyed by its `id`), at
  arrival position, in the **open turn of the same `conversation`**. No open turn: it is not a stack
  row (the existing `ApprovalReceipt` handles it). History never carries approvals.
- **Live = finished**: the same component and the same `visibleRows()` run on every update, live and
  done; at any instant the live view equals what the finished view would show for the same rows
  (cut, «Ver N más», classes). No separate live rendering.
- **Cut**: up to 10 rows, all show. Over 10: the important rows show first, in this priority:
  failed, approvals, running/unfinished; then done rows fill the remaining slots in order. If the
  important rows alone exceed 10, show 10 by that priority (failures first). Visible rows keep
  their original order. Wire cap: 200 steps per turn.
- **Turn end**: rows still `running` become unfinished (§3). The line switches to the done summary.
  0 rows → remove the stack.
- **History** (`GET /conversations/{id}/messages`): `steps: [{name, state}]`, `state` `done` |
  `failed`; render reopened (no durations). Absent or empty `steps` → no stack.
- **Joining mid-turn**: the backlog of `turn_step` after `turn_start` builds the rows; no motion for
  backlog rows. Known limit: the counter and total start at this client's `turn_start`.
- **No text from tools**: only `name`. Approval `title` and `by` are rendered as text, never HTML.
- When a message has a stack, the old `.trabajando` line («Pensando…») is not shown for it.

## 6. Layout

Same structure at every width; the stack lives in the message column.

| | 390 | 1440 | 2560 |
|---|---|---|---|
| Line | fit-content, max 100%; one line, live and done alike (the reply never moves at `turn_end`): what runs, the approval pieces and the kinds ellipsize, the step count, failures and counter/total never shrink (WCAG 1.4.10); container < 320 px: the line wraps; types hidden (container < 560 px) | types shown if ≤ 3 | as 1440 |
| List | `padding-left: 22px`; `width: fit-content; min-width: min(100%, 360px); max-width: min(100%, 560px)` | same | same |
| Reply table | `width: fit-content; max-width: min(100%, 860px)`; horizontal scroll with an edge shadow hint | capped at 860 px | capped at 860 px |

- Line: `min-height: 32px`, padding `6px 8px 6px 4px`, `margin: -2px 0 0 -4px`, radius 8 px,
  14/20 px, `--hueso-suave`; hover (fine pointer only) `--hueso` on `--velo`. Hit area 44 px via
  `::before { inset: -6px 0 }`.
- Row: 13.5/20 px, padding 5 px 0, column gap 10 px; state and duration 13 px, `white-space: nowrap`.
- Long content never widens the list: phrase ellipsizes; approval phrase and result wrap
  (`overflow-wrap: anywhere`, no `line-clamp`); `.sub` ellipsizes.
- The phrase carries `title` with the whole phrase. «Ver N pasos más» is 44 px tall on a coarse pointer.
- Container < 320 px (200 % zoom on a phone): the phrase wraps (no clamp) and state + duration
  move to a second row. No horizontal scroll at 320 px or 195 px.
- Header time «· 14:02» in `--hueso-tenue`; while live it is mounted but transparent, so `turn_end`
  adds no node for the polite region to read.

## 7. Motion: Cortina

One curve everywhere: `--ease-out` = `cubic-bezier(0.23, 1, 0.32, 1)`. Only `grid-template-rows`,
`opacity`, `transform` animate. All CSS transitions (interruptible: a click mid-way reverses from
where it is). No loops, no stagger, no shimmer.

| Moment | What | Duration |
|---|---|---|
| Open | wrapper `grid-template-rows: 0fr → 1fr`; content opacity 0 → 1 **from 0 ms, no delay**; chevron `rotate(90deg)`; `visibility: visible` at 0 | rows 220 ms, opacity 160 ms, chevron 220 ms |
| Close | rows 1fr → 0fr; opacity → 0; chevron back; `visibility: hidden` after 160 ms | rows 160 ms, opacity 100 ms, chevron 160 ms |
| New step | the row grows and fades in place: `@starting-style { grid-template-rows: 0fr; opacity: 0 }` | 200 ms |
| Step changes state | its icon and state word fade in (`@starting-style` opacity 0) | 160 ms |
| Line while live | text swaps **in place, no crossfade**; icon slot and counter never fade | 0 |
| Line at turn end | old summary removed at once; new one opacity 0.4 → 1 (`@starting-style`) | 160 ms |
| Header time | appears at turn end, opacity 0 → 1 | 160 ms |
| Reply start | first reply block opacity 0 → 1, above the line; the stack never moves it | 200 ms |
| Stack removed (0 rows at end) | close transition, then unmount | as Close |
| Press | line `transform: scale(0.99)` on `:active` | 120 ms (`--t-pulsar`) |
| Hover | colour and background | 160 ms `ease` |

What stays still: the header and the reply text, through the whole turn and its end (measured: 0 px with and without steps). The line itself moves down only as the text above it grows.

**Reduced motion**, via `@media (prefers-reduced-motion: reduce)` (not a class): no height
transition (the space opens and closes at once), no chevron rotation transition, no scale; open and
new step = opacity only, 160 ms; close = instant; line, header and reply fades as above (opacity
only). These fades carry `transition-duration: 160ms !important`: `styles/base.css` cuts every
transition to 1 ms under reduced motion, and would otherwise remove them too.

## 8. Accessibility

- Line = native `<button type="button">` with `aria-expanded` and `aria-controls` → the list
  wrapper id. Collapsed list has `visibility: hidden` (out of tab order and the a11y tree).
- Focus: stays on the line when collapsing. «Ver N pasos más» moves focus to the first newly
  shown row (rows get `tabindex="-1"`); «Ver menos» keeps focus on the button. Focus ring: the
  panel's `:focus-visible`; the content wrapper has ≥ 6 px padding (negative margin to compensate)
  so the ring is never clipped by `overflow: hidden`.
- Contrast (measured in round 2): `--hueso-tenue` 6.34:1, `--hueso-suave` 10.19:1, `--error`
  8.86:1, icons ≥ 6.3:1. Colour is never alone: icon + «En curso» / «Falló» / «N fallido(s)».
- Exactly one live announcement per turn (§4); nothing during the turn.
- Targets: 44 px effective on the line; «Ver N pasos más» ≥ 36 px tall.

## 9. Acceptance criteria (round 2 record §3, the 13 build fixes)

1. Live converges with finished: with 30 live steps the cut, hidden rows and «Ver 20 pasos más» are
   identical to the reopened/finished view of the same rows, during and after the turn.
2. 10-row cap: failures first, then approvals; the button says what it hides (§4).
3. The live line counts failures: «… · 1 fallido · 12 s».
4. Approvals by result in the summary and in the announcement (rechazado, sin respuesta).
5. Announcement texts as §4, including «Fogar no ha podido terminar» on error or cancel.
6. Screen-reader texts as §4 (rows joined with «:», «1 segundo», «menos de 0,1 segundos»); types are
   also in the line's name.
7. Reduced motion through `@media (prefers-reduced-motion: reduce)`.
8. Below 320 px the phrase wraps to 2 lines (state and duration on a second row).
9. Types only when ≤ 3; concurrent running steps read «y N más».
10. Unknown tool name: cut at a word (~40 chars), no second line when the clean name is empty,
    `title` + `dir="auto"`.
11. Only the failure mark is drawn, the broken arch in `--error` (status-marks.md); every other state
    leaves its slot empty.
12. Focus ring not clipped («Ver N más», ≥ 6 px padding); scroll hint on tables at 390; «Ver N pasos
    más, todos hechos» / «Ver menos».
13. Measure `grid-template-rows` open/close on a mid-range phone (or Chrome 4× CPU throttle) with
    state 6 expanded inside a 30-message conversation. If frames drop, report to design before
    shipping; do not improvise another motion.

## 10. Tests the build must have

Unit (Vitest, pure functions in `web/src/lib/`):
- Durations: 0.05 → «<0,1 s»/«menos de 0,1 segundos»; 1.0 → «1 s»/«1 segundo»; 1.84 → «1,8 s»;
  9.96 → «10 s»; 59.6 → «1 min»; 252 → «4 min 12 s»; 3655 → «1 h 1 min»; 7200 → «2 h»; −1 and
  `Infinity` → «—»; live 0.9 → empty, 3.4 → «3 s».
- Phrase map: every row of §4 including `tv_state`, `ha_get_state`, `null`,
  `mcp__github__list_pull_requests` (→ external + «list pull requests»), `__proto__`,
  `constructor`, `"///"` (no second line), a 200-char name (cut at a word ≤ ~40 + «…»).
- `visibleRows()`: ≤ 10 all; 12 done → 10 + 2 hidden; 40 with 3 failed + 1 approval → all 4
  visible, 30 hidden; 100 all failed → 10 visible, 90 hidden; order preserved.
- Line text: states 1, 2, 5, 6, 7, 8, 9 (each phase), 10 and reopened, exact strings of §3.
- Announcement: done with 0/1/3 steps, with failures 1 and 2, denied and expired approvals,
  error/cancelled, `closed` → none.

Component (Vue Test Utils):
- `aria-expanded` toggles; `aria-controls` resolves; disabled line with 0 live rows.
- Convergence: feed 30 `turn_step` live, end the turn, compare DOM with the reopened render.
- A repeated `step` updates its row without re-creating the list element.
- `running` at `turn_end` → unfinished row, no duration, no state word.
- `approval_resolved` lands in the open turn of its conversation; with none open, not in a stack.
- Exactly one write to the live region per turn, after `turn_end`; none for history.
- State 10: the line exists before the first `turn_step`; state 11: no stack after `turn_end`.
- «Ver N pasos más» moves focus to the first revealed row; label switches to «Ver menos».

## 11. Differences per client

Web panel only. Other clients (TV, Mac, phone) do not request `"status"` and get no `turn_step`;
none is designed here.

## 12. Out of scope

- The `.trabajando` line's shimmer and «…» elsewhere in the panel (same problem; separate change).
- Pending approvals (`approval_requested`): `ApprovalCard` above the message box stays as is.
- Per-step start times, a timeline or mini-strip (decision D: no).
- Grouping identical failures («×40»).
- Any change to the wire protocol or to `TOOL_PROGRESS`.
