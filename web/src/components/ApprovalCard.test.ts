import { describe, expect, it } from 'vitest'
import { createApp, h, nextTick, reactive } from 'vue'
import type { Approval } from '@/lib/approvals'
import ApprovalCard from './ApprovalCard.vue'

// The approval card (§20): text only, named buttons, one answer at a time, and a closed one is one line.

const NOW = Date.parse('2026-12-07T17:58:00Z')

function approval(extra: Partial<Approval> = {}): Approval {
  return reactive({
    id: 'a1',
    kind: 'exec',
    title: 'Ejecutar <img src=x onerror=alert(1)> **ya**',
    summary: '<b>rm</b> -rf ~',
    risk: 'high',
    expiresAt: NOW + 90_000,
    outcome: null,
    by: null,
    answering: null,
    error: null,
    ...extra,
  }) as Approval
}

async function mount(a: Approval, now = NOW) {
  const answers: string[] = []
  const el = document.createElement('div')
  createApp({ render: () => h(ApprovalCard, { approval: a, now, onAnswer: (d: string) => answers.push(d) }) }).mount(el)
  await nextTick()
  return { el, answers }
}

const buttons = (el: HTMLElement) => [...el.querySelectorAll('button')]

describe('ApprovalCard', () => {
  it('shows what OpenClaw wants as text, its risk and the time left', async () => {
    const { el } = await mount(approval())
    const section = el.querySelector('section')!
    expect(section.getAttribute('aria-labelledby')).toBe('aprobacion-a1')
    expect(el.querySelector('h2#aprobacion-a1')?.textContent).toBe('Ejecutar <img src=x onerror=alert(1)> **ya**')
    expect(el.querySelector('.resumen')?.textContent).toBe('<b>rm</b> -rf ~') // never HTML nor Markdown
    expect(el.querySelector('b, img, strong')).toBeNull()
    expect(el.textContent).toContain('Riesgo alto · la aprueba un administrador')
    expect(el.textContent).toContain('Caduca en 1:30')
  })

  it('answers with named buttons; while one is sent, neither can be pressed again', async () => {
    const a = approval({ risk: 'normal' })
    const { el, answers } = await mount(a)
    expect(el.textContent).not.toContain('Riesgo alto')
    const [approve, deny] = buttons(el)
    expect(approve!.textContent?.trim()).toBe('Aprobar')
    expect(deny!.textContent?.trim()).toBe('Rechazar')
    deny!.click()
    expect(answers).toEqual(['deny'])
    a.answering = 'deny'
    await nextTick()
    expect(buttons(el).every((b) => b.disabled)).toBe(true)
  })

  it('an answer that did not apply is said, and the card stays answerable', async () => {
    const { el } = await mount(approval({ error: 'Ya estaba contestada.' }))
    expect(el.querySelector('[role="alert"]')?.textContent).toBe('Ya estaba contestada.')
    expect(buttons(el)).toHaveLength(2)
  })

  it('closed: one line with who answered, no buttons', async () => {
    const { el } = await mount(approval({ outcome: 'approved', by: 'Ana' }))
    expect(buttons(el)).toHaveLength(0)
    expect(el.querySelector('.resultado')?.textContent).toBe('Aprobado por Ana.')
  })

  it('past its time but not closed yet: no buttons; once the grace is over, it says it expired', async () => {
    const { el } = await mount(approval(), NOW + 95_000)
    expect(buttons(el)).toHaveLength(0)
    expect(el.textContent).toContain('Caducando…')
    const late = await mount(approval(), NOW + 120_000)
    expect(late.el.textContent).toContain('Caducó sin respuesta.')
  })
})
