import { describe, expect, it } from 'vitest'
import {
  applyStep,
  approvalRow,
  durationSpoken,
  durationText,
  endAnnouncement,
  externalName,
  historyRows,
  lineView,
  liveDuration,
  moreLabel,
  rowView,
  stepPhrase,
  stepType,
  visibleRows,
  type ApprovalRow,
  type LineView,
  type StackRow,
  type StepRow,
} from './toolStack'

const T0 = 1_000_000
const at = (s: number) => T0 + s * 1000
let n = 0
function step(name: string | null, state: StepRow['state'] = 'done', ms: number | null = 1000, since = T0): StepRow {
  n += 1
  return { kind: 'step', key: `s${n}`, step: n, name, state, ms, since }
}
const approval = (decision: ApprovalRow['decision'], by: string | null = 'Sito', title = 'Ejecutar un comando'): ApprovalRow =>
  approvalRow({ id: `a${++n}`, title, outcome: decision, by })
const text = (v: LineView) => v.pieces.map((p) => p.text).join(' · ')

describe('durations (tool-stack.md §4)', () => {
  it.each([
    [0.05, '<0,1 s', 'menos de 0,1 segundos'],
    [1.0, '1 s', '1 segundo'],
    [1.84, '1,8 s', '1,8 segundos'],
    [5, '5 s', '5 segundos'],
    [9.96, '10 s', '10 segundos'],
    [12, '12 s', '12 segundos'],
    [59.6, '1 min', '1 minuto'],
    [252, '4 min 12 s', '4 minutos y 12 segundos'],
    [3655, '1 h 1 min', '1 hora y 1 minuto'],
    [3900, '1 h 5 min', '1 hora y 5 minutos'],
    [7200, '2 h', '2 horas'],
  ])('%s s → «%s» / «%s»', (s, visible, spoken) => {
    expect(durationText(s)).toBe(visible)
    expect(durationSpoken(s)).toBe(spoken)
  })

  it('negative, non-finite or unknown: «—» and nothing spoken', () => {
    for (const s of [-1, Infinity, NaN, null]) {
      expect(durationText(s)).toBe('—')
      expect(durationSpoken(s)).toBe('')
    }
  })

  it('live counters: whole seconds, floored, empty below one second', () => {
    expect(liveDuration(0.9)).toBe('')
    expect(liveDuration(0)).toBe('')
    expect(liveDuration(3.4)).toBe('3 s')
    expect(liveDuration(59.9)).toBe('59 s')
    expect(liveDuration(252.7)).toBe('4 min 12 s')
    expect(liveDuration(NaN)).toBe('')
  })
})

describe('tool names (§4)', () => {
  it.each([
    ['exec', 'Ejecutando un comando', 'comandos'],
    ['process', 'Revisando un proceso', 'procesos'],
    ['read', 'Leyendo un archivo', 'archivos'],
    ['write', 'Escribiendo un archivo', 'archivos'],
    ['edit', 'Editando un archivo', 'archivos'],
    ['apply_patch', 'Editando un archivo', 'archivos'],
    ['web_search', 'Buscando en la web', 'web'],
    ['web_fetch', 'Leyendo una página', 'páginas'],
    ['browser', 'Usando el navegador', 'navegador'],
    ['memory_search', 'Buscando en la memoria', 'memoria'],
    ['memory_get', 'Buscando en la memoria', 'memoria'],
    ['sessions_spawn', 'Pidiendo ayuda a otro agente', 'otro agente'],
    ['image', 'Mirando una imagen', 'imágenes'],
    ['pdf', 'Leyendo un PDF', 'PDF'],
    ['tts', 'Preparando la voz', 'voz'],
    ['cron', 'Programando una tarea', 'tareas'],
    ['message', 'Enviando un mensaje', 'mensajes'],
    ['tv_state', 'Usando la tele', 'tele'],
    ['ha_get_state', 'Usando la casa', 'casa'],
  ])('%s → «%s» (%s), no second line', (name, phrase, type) => {
    expect(stepPhrase(name)).toBe(phrase)
    expect(stepType(name)).toBe(type)
    expect(externalName(name)).toBeNull()
    expect(phrase).not.toContain('…')
  })

  it('null: external, no second line', () => {
    expect(stepPhrase(null)).toBe('Usando una herramienta externa')
    expect(stepType(null)).toBe('herramientas externas')
    expect(externalName(null)).toBeNull()
  })

  it('an unknown tool: external + its clean name (MCP prefix dropped)', () => {
    const name = 'mcp__github__list_pull_requests'
    expect(stepPhrase(name)).toBe('Usando una herramienta externa')
    expect(stepType(name)).toBe('herramientas externas')
    expect(externalName(name)).toEqual({ short: 'list pull requests', full: 'list pull requests' })
  })

  it('prototype keys are not tool names (own-property lookups)', () => {
    expect(stepPhrase('constructor')).toBe('Usando una herramienta externa')
    expect(stepType('constructor')).toBe('herramientas externas')
    expect(externalName('constructor')?.short).toBe('constructor')
    expect(stepPhrase('__proto__')).toBe('Usando una herramienta externa')
    expect(externalName('__proto__')).toBeNull() // nothing left after the last `__`
  })

  it('nothing left after cleaning: no second line, never a fallback', () => {
    expect(externalName('///')).toBeNull()
    expect(externalName('a__')).toBeNull()
  })

  it('a long name is cut at a word, at most ~40 characters, with «…»', () => {
    const name = `Knowledge_reconcile-evidence ${'across many sources '.repeat(9)}`.slice(0, 200)
    const clean = externalName(name)!
    expect(clean.full.startsWith('knowledge reconcile evidence across')).toBe(true)
    expect(clean.short.endsWith('…')).toBe(true)
    expect(clean.short.length).toBeLessThanOrEqual(41)
    expect(clean.full.startsWith(clean.short.slice(0, -1))).toBe(true)
    expect(clean.full[clean.short.length - 1]).toBe(' ') // the cut falls on a word boundary
  })
})

describe('visibleRows (the 10-row cut, §5)', () => {
  const keys = (rows: StackRow[]) => rows.map((r) => r.key)

  it('up to 10 rows: all show', () => {
    const rows = Array.from({ length: 10 }, () => step('exec'))
    expect(visibleRows(rows)).toEqual({ visible: rows, hidden: [] })
  })

  it('12 done: the first 10 and 2 hidden', () => {
    const rows = Array.from({ length: 12 }, () => step('exec'))
    const { visible, hidden } = visibleRows(rows)
    expect(keys(visible)).toEqual(keys(rows.slice(0, 10)))
    expect(keys(hidden)).toEqual(keys(rows.slice(10)))
  })

  it('40 rows with 3 failed and 1 approval at the end: all 4 visible, 30 hidden, order kept', () => {
    const rows: StackRow[] = Array.from({ length: 36 }, () => step('exec'))
    rows.push(step('tv_x', 'failed'), step('exec', 'failed'), approval('expired'), step('ha_x', 'failed'))
    const { visible, hidden } = visibleRows(rows)
    expect(visible).toHaveLength(10)
    expect(hidden).toHaveLength(30)
    expect(keys(visible)).toEqual([...keys(rows.slice(0, 6)), ...keys(rows.slice(36))])
    expect(moreLabel(hidden)).toEqual({ text: 'Ver 30 pasos más', spoken: 'Ver 30 pasos más, todos hechos' })
  })

  it('more important rows than slots: failures first, then approvals, then running', () => {
    const rows: StackRow[] = [
      ...Array.from({ length: 4 }, () => step('exec', 'running', null)),
      ...Array.from({ length: 4 }, () => approval('approved')),
      ...Array.from({ length: 8 }, () => step('exec', 'failed')),
    ]
    const { visible, hidden } = visibleRows(rows)
    expect(keys(visible)).toEqual([...keys(rows.slice(4, 6)), ...keys(rows.slice(8))])
    expect(moreLabel(hidden)).toEqual({ text: 'Ver 6 pasos más', spoken: 'Ver 6 pasos más' })
  })

  it('100 failed: 10 visible, 90 hidden, and the button says what it hides', () => {
    const rows = Array.from({ length: 100 }, () => step('exec', 'failed'))
    const { visible, hidden } = visibleRows(rows)
    expect(keys(visible)).toEqual(keys(rows.slice(0, 10)))
    expect(moreLabel(hidden).text).toBe('Ver 90 pasos más, 90 fallidos')
    expect(moreLabel([step('exec')]).text).toBe('Ver 1 paso más')
  })
})

describe('the line (§3)', () => {
  it('state 1: one tool running, no text yet', () => {
    const v = lineView([step('exec', 'running', null)], 'live', T0, null, at(3.4))
    expect(v.icon).toBe('running')
    expect(text(v)).toBe('Ejecutando un comando · 3 s')
    expect(v.spoken).toBe('Pasos de esta respuesta. En curso: Ejecutando un comando')
  })

  it('state 2: two running at once read «y 1 más», the counter is the whole turn', () => {
    const rows = [step('web_search', 'done', 3100), step('web_fetch', 'running', null, at(4)), step('exec', 'running', null, at(4))]
    expect(text(lineView(rows, 'live', T0, null, at(6.2)))).toBe('Leyendo una página y 1 más · 6 s')
    expect(rowView(rows[1]!, 'live', at(6.2))).toMatchObject({ phrase: 'Leyendo una página', word: 'En curso', duration: '2 s' })
  })

  it('live, a failure is counted: «… · 1 fallido · 12 s», and in its accessible name', () => {
    const rows = [step('tv_x', 'failed', 5000), step('web_fetch', 'running', null), step('exec', 'running', null)]
    const v = lineView(rows, 'live', T0, null, at(12.3))
    expect(text(v)).toBe('Leyendo una página y 1 más · 1 fallido · 12 s')
    expect(v.icon).toBe('failed') // the only mark, already while live
    expect(v.spoken).toBe('Pasos de esta respuesta. En curso: Leyendo una página y 1 más, 1 fallido')
  })

  it('state 3: done, one tool', () => {
    expect(text(lineView([step('web_search', 'done', 1800)], 'done', T0, at(2.9), 0))).toBe('1 paso · web · 2,9 s')
  })

  it('state 5: a step failed', () => {
    const rows = [step('memory_search', 'done', 600), step('tv_screenshot', 'failed', 5000), step('ha_call_service', 'done', 900)]
    const v = lineView(rows, 'done', T0, at(8.1), 0)
    expect(v.icon).toBe('failed')
    expect(text(v)).toBe('3 pasos · 1 fallido · memoria, tele y casa · 8,1 s')
    expect(v.spoken).toBe('Pasos de esta respuesta: 3 pasos, 1 fallido, memoria, tele y casa, 8,1 segundos')
    expect(v.pieces.map((p) => p.tone)).toEqual(['count', 'failed', 'types', 'time'])
  })

  it('state 6: 12 tools of 5 kinds: no kinds shown', () => {
    const names = ['memory_search', 'exec', 'exec', 'exec', 'read', 'read', 'read', 'exec', 'web_search', 'web_fetch', 'tts', 'exec']
    expect(text(lineView(names.map((x) => step(x)), 'done', T0, at(40.1), 0))).toBe('12 pasos · 40 s')
  })

  it('state 7: an approval resolved in the turn', () => {
    const rows = [step('exec', 'done', 900), approval('approved'), step('exec', 'done', 2300)]
    expect(text(lineView(rows, 'done', T0, at(19.2), 0))).toBe('2 pasos · 1 permiso · comandos · 19 s')
  })

  it('state 8: worst case, 40 rows over minutes', () => {
    const names = ['exec', 'read', 'web_fetch', 'browser']
    const rows: StackRow[] = Array.from({ length: 39 }, (_, i) => step(names[i % 4]!, i % 13 === 5 ? 'failed' : 'done'))
    rows.splice(20, 0, approval('expired', null))
    expect(text(lineView(rows, 'done', T0, at(442), 0))).toBe('39 pasos · 1 permiso sin respuesta · 3 fallidos · 7 min 22 s')
  })

  it('approvals by result: rechazados and sin respuesta apart from the plain ones', () => {
    const rows = [step('exec'), approval('approved'), approval('resolved'), approval('denied'), approval('denied'), approval('expired')]
    expect(text(lineView(rows, 'history', null, null, 0))).toBe('1 paso · 2 permisos · 2 permisos rechazados · 1 permiso sin respuesta · comandos')
  })

  it('state 9, each phase: «Pensando» → the tool → «4 pasos» → done', () => {
    const rows: StackRow[] = []
    expect(text(lineView(rows, 'live', T0, null, at(0.6)))).toBe('Pensando')
    const msg = (stepN: number, name: string, state: string, ms: number | null = null) => ({ step: stepN, name, state, ms })
    applyStep(rows, msg(1, 'exec', 'running'), at(0.2))
    expect(text(lineView(rows, 'live', T0, null, at(1.2)))).toBe('Ejecutando un comando · 1 s')
    applyStep(rows, msg(1, 'exec', 'done', 1100), at(1.3))
    applyStep(rows, msg(2, 'web_search', 'running'), at(1.4))
    expect(text(lineView(rows, 'live', T0, null, at(2.5)))).toBe('Buscando en la web · 2 s')
    applyStep(rows, msg(2, 'web_search', 'done', 1500), at(2.9))
    applyStep(rows, msg(3, 'web_fetch', 'running'), at(3))
    applyStep(rows, msg(4, 'exec', 'running'), at(3))
    expect(text(lineView(rows, 'live', T0, null, at(4)))).toBe('Leyendo una página y 1 más · 4 s')
    applyStep(rows, msg(3, 'web_fetch', 'done', 2000), at(5))
    applyStep(rows, msg(4, 'exec', 'done', 3000), at(6))
    expect(text(lineView(rows, 'live', T0, null, at(8.3)))).toBe('4 pasos · 8 s') // nothing running, text arriving
    expect(text(lineView(rows, 'done', T0, at(9), 0))).toBe('4 pasos · comandos, web y páginas · 9 s')
  })

  it('state 10: «Pensando» from turn_start (no counter below 1 s), then the first tool', () => {
    expect(text(lineView([], 'live', T0, null, at(0.4)))).toBe('Pensando')
    expect(text(lineView([], 'live', T0, null, at(3)))).toBe('Pensando · 3 s')
    expect(text(lineView([step('exec', 'running', null, at(4.1))], 'live', T0, null, at(5.8)))).toBe('Ejecutando un comando · 5 s')
  })

  it('approvals alone do not end «Pensando»', () => {
    expect(text(lineView([approval('approved')], 'live', T0, null, at(0.5)))).toBe('Pensando')
  })

  it('reopened: no total, no durations', () => {
    const rows = historyRows([
      { name: 'exec', state: 'done' },
      { name: 'web_search', state: 'done' },
      { name: 'web_fetch', state: 'done' },
      { name: 'exec', state: 'done' },
    ])
    const v = lineView(rows, 'history', null, null, 0)
    expect(text(v)).toBe('4 pasos · comandos, web y páginas')
    expect(v.spoken).toBe('Pasos de esta respuesta: 4 pasos, comandos, web y páginas')
    const failed = historyRows([{ name: 'memory_get', state: 'done' }, { name: 'tv_open', state: 'failed' }, { name: 'ha_x', state: 'done' }])
    expect(text(lineView(failed, 'history', null, null, 0))).toBe('3 pasos · 1 fallido · memoria, tele y casa')
  })
})

describe('rows (§3, §4)', () => {
  it('done, failed, running, unfinished and reopened', () => {
    expect(rowView(step('web_search', 'done', 1840), 'done', 0)).toMatchObject({
      icon: 'done', word: '', duration: '1,8 s', sub: null, spoken: 'Buscando en la web: hecho, 1,8 segundos',
    })
    expect(rowView(step('tv_click_at', 'failed', 5000), 'done', 0)).toMatchObject({
      icon: 'failed', word: 'Falló', duration: '5 s', spoken: 'Usando la tele: ha fallado, 5 segundos',
    })
    expect(rowView(step('web_fetch', 'running', null, T0), 'live', at(2.5))).toMatchObject({
      icon: 'running', word: 'En curso', duration: '2 s', spoken: 'Leyendo una página: en curso',
    })
    expect(rowView(step('web_search', 'done', 1000), 'done', 0).spoken).toBe('Buscando en la web: hecho, 1 segundo')
    expect(rowView(step('web_search', 'done', 40), 'done', 0).spoken).toBe('Buscando en la web: hecho, menos de 0,1 segundos')
  })

  it('a step still running at turn_end did not finish: no state word, no duration', () => {
    const row = step('web_fetch', 'running', null)
    expect(rowView(row, 'done', at(30))).toEqual({
      state: 'unfinished', icon: 'unfinished', phrase: 'Leyendo una página', word: 'Sin terminar', duration: null, sub: null,
      spoken: 'Leyendo una página: sin terminar',
    })
  })

  it('done without ms: «—» and no spoken duration', () => {
    expect(rowView(step('exec', 'done', null), 'done', 0)).toMatchObject({ duration: '—', spoken: 'Ejecutando un comando: hecho' })
  })

  it('history: no duration cell at all (not «—»)', () => {
    const [done, failed] = historyRows([{ name: 'web_search', state: 'done' }, { name: 'tv_x', state: 'failed' }])
    expect(rowView(done!, 'history', 0)).toMatchObject({ duration: null, word: '', spoken: 'Buscando en la web: hecho' })
    expect(rowView(failed!, 'history', 0)).toMatchObject({ duration: null, word: 'Falló', spoken: 'Usando la tele: ha fallado' })
  })

  it('history rows: only done/failed, a non-string name is external, garbage is no stack', () => {
    expect(historyRows(undefined)).toEqual([])
    expect(historyRows('x')).toEqual([])
    const rows = historyRows([{ name: 'exec', state: 'running' }, null, { name: 7, state: 'done' }])
    expect(rows.map((r) => [r.name, r.state, r.ms])).toEqual([[null, 'done', null]])
  })

  it('an unknown tool: «Nombre: …» after its sentence, the clean name on its second line', () => {
    const v = rowView(step('mcp__brain__knowledge_reconcile_evidence_across_all_sources', 'done', 1800), 'done', 0)
    expect(v.phrase).toBe('Usando una herramienta externa')
    expect(v.sub).toEqual({ text: 'knowledge reconcile evidence across all…', title: 'knowledge reconcile evidence across all sources' })
    expect(v.spoken).toBe('Usando una herramienta externa: hecho, 1,8 segundos. Nombre: knowledge reconcile evidence across all…')
    expect(rowView(step(null), 'done', 0).sub).toBeNull()
  })

  it('approvals: «Permiso para …» and the result on the second line, never a duration', () => {
    expect(rowView(approval('approved', 'Sito'), 'done', 0)).toMatchObject({
      icon: 'approved', phrase: 'Permiso para ejecutar un comando', sub: { text: 'Aprobado por Sito' }, duration: null,
      spoken: 'Permiso para ejecutar un comando: aprobado por Sito',
    })
    expect(rowView(approval('approved', null), 'done', 0).sub).toEqual({ text: 'Aprobado' })
    expect(rowView(approval('denied', 'Ana'), 'done', 0).sub).toEqual({ text: 'Rechazado por Ana' })
    expect(rowView(approval('denied', null), 'done', 0).sub).toEqual({ text: 'Rechazado' })
    expect(rowView(approval('expired'), 'done', 0).sub).toEqual({ text: 'Nadie respondió a tiempo' })
    expect(rowView(approval('resolved'), 'done', 0).sub).toEqual({ text: 'Ya no está pendiente' })
  })
})

describe('applyStep', () => {
  it('a repeated step updates its row in place; invalid ones are ignored', () => {
    const rows: StackRow[] = []
    expect(applyStep(rows, { step: 1, name: 'exec', state: 'running', ms: null }, at(0))).toBe(true)
    const row = rows[0]
    expect(applyStep(rows, { step: 1, name: 'exec', state: 'failed', ms: 2310 }, at(3))).toBe(true)
    expect(rows).toHaveLength(1)
    expect(rows[0]).toBe(row)
    expect(rows[0]).toMatchObject({ state: 'failed', ms: 2310, since: at(0) })
    for (const bad of [{ step: 0, state: 'done' }, { step: 1.5, state: 'done' }, { step: '2', state: 'done' }, { step: 2, state: 'nope' }]) {
      expect(applyStep(rows, bad, 0)).toBe(false)
    }
    applyStep(rows, { step: 2, name: 7, state: 'done', ms: -4 }, 0)
    expect(rows[1]).toMatchObject({ name: null, ms: null })
  })
})

describe('the end announcement (§4)', () => {
  const rows3 = (failed: number) => [step('memory_search'), step('tv_x', failed ? 'failed' : 'done'), step('ha_x', failed > 1 ? 'failed' : 'done')]

  it('done with 0, 1 and 3 steps, with 1 and 2 failures', () => {
    expect(endAnnouncement([], 'done', 1.2)).toBe('Fogar ha terminado.')
    expect(endAnnouncement([step('web_search')], 'done', 2.9)).toBe('Fogar ha terminado: 1 paso en 2,9 segundos.')
    expect(endAnnouncement(rows3(0), 'done', 8.1)).toBe('Fogar ha terminado: 3 pasos en 8,1 segundos.')
    expect(endAnnouncement(rows3(1), 'done', 8.1)).toBe('Fogar ha terminado: 3 pasos en 8,1 segundos, 1 de ellos ha fallado.')
    expect(endAnnouncement(rows3(2), 'done', 8.1)).toBe('Fogar ha terminado: 3 pasos en 8,1 segundos, 2 de ellos han fallado.')
  })

  it('denied and expired approvals add their tails; approved ones do not', () => {
    const rows = [step('exec'), approval('denied'), approval('approved'), approval('expired'), step('exec')]
    expect(endAnnouncement(rows, 'done', 19.2)).toBe('Fogar ha terminado: 2 pasos en 19 segundos, 1 permiso rechazado, 1 permiso sin respuesta.')
    expect(endAnnouncement([approval('denied')], 'done', 4)).toBe('Fogar ha terminado: 1 permiso rechazado.')
    expect(endAnnouncement([approval('approved')], 'done', 4)).toBe('Fogar ha terminado.')
  })

  it('error, cancelled and the rest: «Fogar no ha podido terminar»; closed: nothing', () => {
    expect(endAnnouncement(rows3(1), 'error', 8.1)).toBe('Fogar no ha podido terminar: 3 pasos en 8,1 segundos, 1 de ellos ha fallado.')
    expect(endAnnouncement([], 'cancelled', 3)).toBe('Fogar no ha podido terminar.')
    for (const reason of ['interrupted', 'timeout', 'replaced']) expect(endAnnouncement([], reason, 1)).toBe('Fogar no ha podido terminar.')
    expect(endAnnouncement(rows3(1), 'closed', 8.1)).toBeNull()
  })

  it('a step unfinished at the end still counts', () => {
    expect(endAnnouncement([step('exec'), step('web_fetch', 'running', null)], 'cancelled', 5)).toBe(
      'Fogar no ha podido terminar: 2 pasos en 5 segundos.',
    )
  })
})
