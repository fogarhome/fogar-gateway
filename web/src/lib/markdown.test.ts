import { describe, expect, it } from 'vitest'
import { parseInline, parseMarkdown } from './markdown'

describe('parseInline', () => {
  it('código, negrita, cursiva y enlaces https con su host', () => {
    expect(parseInline('a `x` **b** *c* _d_ [e](https://h.example/p?q=1)')).toEqual([
      { t: 'text', v: 'a ' },
      { t: 'code', v: 'x' },
      { t: 'text', v: ' ' },
      { t: 'strong', c: [{ t: 'text', v: 'b' }] },
      { t: 'text', v: ' ' },
      { t: 'em', c: [{ t: 'text', v: 'c' }] },
      { t: 'text', v: ' ' },
      { t: 'em', c: [{ t: 'text', v: 'd' }] },
      { t: 'text', v: ' ' },
      { t: 'link', c: [{ t: 'text', v: 'e' }], href: 'https://h.example/p?q=1', host: 'h.example' },
    ])
  })

  it('una URL https suelta es un enlace, sin la puntuación ni el paréntesis de alrededor', () => {
    const url = 'https://github.com/fogarhome/fogar-gateway/pull/516'
    expect(parseInline(`Mira (${url}).`)).toEqual([
      { t: 'text', v: 'Mira (' },
      { t: 'link', c: [{ t: 'text', v: url }], href: url, host: 'github.com', bare: true },
      { t: 'text', v: ').' },
    ])
  })

  it('los _ y * dentro de una URL no son cursiva', () => {
    const links = parseInline('ver https://h.example/a_b_c y *x*').filter((n) => n.t === 'link')
    expect(links).toHaveLength(1)
    expect(links[0]).toMatchObject({ href: 'https://h.example/a_b_c' })
  })

  it.each([
    '[x](javascript:alert(1))',
    '[x](http://h.example)',
    '[x](https://u@h.example)',
    '[x](//h.example)',
    'http://h.example',
    'javascript:alert(1)',
    'data:text/html,hola',
    'https://u@h.example',
    '<https://h.example>x',
    '[x](https://999.1.1.1)',
    '[x](https://h.example:99999)',
    'xhttps://h.example',
  ])('%s no lleva a ningún sitio que no sea https con host limpio', (text) => {
    for (const n of parseInline(text)) {
      if (n.t === 'link') {
        expect(n.href.startsWith('https://')).toBe(true)
        expect(n.href).not.toContain('@')
      }
    }
  })

  it.each(['[x](javascript:alert(1))', '[x](http://h.example)', '[x](https://u@h.example)', 'http://h.example'])(
    '%s no es un enlace',
    (text) => {
      expect(JSON.stringify(parseInline(text))).not.toContain('"link"')
    },
  )

  it('nunca hay un enlace dentro de otro', () => {
    const links = parseInline('[a [b](https://x.example) c](https://y.example)').filter((n) => n.t === 'link')
    expect(links[0]).toEqual({ t: 'link', c: [{ t: 'text', v: 'a [b' }], href: 'https://x.example', host: 'x.example' })
    for (const l of links) expect(JSON.stringify(l.t === 'link' && l.c)).not.toContain('"link"')
  })

  it('una URL como texto de un enlace es texto: el host que se enseña es el del destino', () => {
    expect(parseInline('[https://evil.example/x](https://github.com/a/b/pull/1) y **[*https://e.example*](https://h.example)**')).toEqual([
      { t: 'link', c: [{ t: 'text', v: 'https://evil.example/x' }], href: 'https://github.com/a/b/pull/1', host: 'github.com' },
      { t: 'text', v: ' y ' },
      {
        t: 'strong',
        c: [{ t: 'link', c: [{ t: 'em', c: [{ t: 'text', v: 'https://e.example' }] }], href: 'https://h.example', host: 'h.example' }],
      },
    ])
  })

  it('_ dentro de una palabra y * con espacios no son cursiva', () => {
    expect(parseInline('mi_fichero_viejo.txt')).toEqual([{ t: 'text', v: 'mi_fichero_viejo.txt' }])
    expect(parseInline('2 * 3 * 4')).toEqual([{ t: 'text', v: '2 * 3 * 4' }])
  })
})

describe('parseMarkdown', () => {
  it('párrafos por línea en blanco, saltos dentro y listas', () => {
    const md = parseMarkdown('uno\ndos\n\n- a\n- b\n\n1. c\n2) d\nfin')
    expect(md.map((b) => b.t)).toEqual(['p', 'ul', 'ol', 'p'])
    expect(md[0]).toEqual({ t: 'p', c: [{ t: 'text', v: 'uno\ndos' }] })
    expect(md[1]).toEqual({ t: 'ul', items: [[{ t: 'text', v: 'a' }], [{ t: 'text', v: 'b' }]] })
    expect(md[2]).toEqual({ t: 'ol', start: 1, items: [[{ t: 'text', v: 'c' }], [{ t: 'text', v: 'd' }]] })
  })

  it('una lista numerada tras un bloque de código sigue con su número', () => {
    const md = parseMarkdown('1. a\n```\nx\n```\n2. b')
    expect(md.map((b) => b.t)).toEqual(['ol', 'code', 'ol'])
    expect(md[2]).toMatchObject({ t: 'ol', start: 2 })
  })

  it('```python dentro de un bloque no lo cierra', () => {
    expect(parseMarkdown('```\na\n```python\nb\n```\nfin')).toEqual([
      { t: 'code', v: 'a\n```python\nb' },
      { t: 'p', c: [{ t: 'text', v: 'fin' }] },
    ])
  })

  it('títulos, separador, cita y código en bloque', () => {
    const md = parseMarkdown('## Resumen ##\ntexto\n\n---\n> citado\n> **sigue**\n\n```ts\nconst a = `x` **no**\n\n# tampoco\n```\nfin')
    expect(md.map((b) => b.t)).toEqual(['h', 'p', 'hr', 'quote', 'code', 'p'])
    expect(md[0]).toEqual({ t: 'h', level: 2, c: [{ t: 'text', v: 'Resumen' }] })
    expect(md[3]).toEqual({
      t: 'quote',
      c: [{ t: 'p', c: [{ t: 'text', v: 'citado\n' }, { t: 'strong', c: [{ t: 'text', v: 'sigue' }] }] }],
    })
    expect(md[4]).toEqual({ t: 'code', v: 'const a = `x` **no**\n\n# tampoco' })
  })

  it('un bloque de código sin cerrar llega hasta el final', () => {
    expect(parseMarkdown('a\n```\nx\ny')).toEqual([
      { t: 'p', c: [{ t: 'text', v: 'a' }] },
      { t: 'code', v: 'x\ny' },
    ])
  })

  it('tabla con su fila separadora; filas cortas se rellenan y las largas se recortan', () => {
    const md = parseMarkdown('| PR | Estado |\n|---|:---:|\n| #1 | `ok` |\n| #2 |\n| #3 | a | b |\n\nfin')
    expect(md.map((b) => b.t)).toEqual(['table', 'p'])
    const table = md[0] as Extract<(typeof md)[number], { t: 'table' }>
    expect(table.head).toEqual([[{ t: 'text', v: 'PR' }], [{ t: 'text', v: 'Estado' }]])
    expect(table.rows).toEqual([
      [[{ t: 'text', v: '#1' }], [{ t: 'code', v: 'ok' }]],
      [[{ t: 'text', v: '#2' }], []],
      [[{ t: 'text', v: '#3' }], [{ t: 'text', v: 'a' }]],
    ])
  })

  it('los enlaces de la primera celda también son enlaces', () => {
    const [table] = parseMarkdown('| PR | x |\n|---|---|\n| https://h.example | y |')
    expect(JSON.stringify(table)).toContain('"link"')
  })

  it('sin fila separadora (o con otro número de columnas) no hay tabla', () => {
    expect(parseMarkdown('a | b\nc | d').map((b) => b.t)).toEqual(['p'])
    expect(parseMarkdown('a | b\n---').map((b) => b.t)).toEqual(['p', 'hr'])
  })

  it('citas anidadas sin fondo: a partir de la tercera, texto', () => {
    const md = parseMarkdown('>'.repeat(5000) + ' x')
    let depth = 0
    let b = md[0]
    while (b?.t === 'quote') {
      depth++
      b = b.c[0]
    }
    expect(depth).toBe(3)
    expect(b?.t).toBe('p')
  })

  it('el HTML se queda en texto', () => {
    expect(parseMarkdown('<img src=x onerror=alert(1)>')).toEqual([
      { t: 'p', c: [{ t: 'text', v: '<img src=x onerror=alert(1)>' }] },
    ])
  })
})
