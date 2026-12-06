import { describe, expect, it } from 'vitest'
import { parseInline, parseMarkdown } from './ui'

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

  // El gateway ya los rechaza; si alguno llegara, se queda en texto y nunca es un enlace.
  it.each([
    '[x](javascript:alert(1))',
    '[x](http://h.example)',
    '[x](https://u@h.example)',
    '[x](//h.example)',
    'https://h.example',
    '<https://h.example>',
    '[x](https://999.1.1.1)',
    '[x](https://h.example:99999)',
  ])('%s no es un enlace', (text) => {
    expect(JSON.stringify(parseInline(text))).not.toContain('"link"')
  })

  it('nunca hay un enlace dentro de otro', () => {
    const links = parseInline('[a [b](https://x.example) c](https://y.example)').filter((n) => n.t === 'link')
    expect(links).toEqual([
      { t: 'link', c: [{ t: 'text', v: 'a [b' }], href: 'https://x.example', host: 'x.example' },
    ])
  })
})

it('_ dentro de una palabra no es cursiva', () => {
  expect(parseInline('mi_fichero_viejo.txt')).toEqual([{ t: 'text', v: 'mi_fichero_viejo.txt' }])
})

describe('parseMarkdown', () => {
  it('párrafos por línea en blanco, saltos dentro y listas', () => {
    const md = parseMarkdown('uno\ndos\n\n- a\n- b\n\n1. c\n2) d\nfin')
    expect(md.map((b) => b.t)).toEqual(['p', 'ul', 'ol', 'p'])
    expect(md[0]).toEqual({ t: 'p', c: [{ t: 'text', v: 'uno\ndos' }] })
    expect(md[1]).toEqual({ t: 'ul', items: [[{ t: 'text', v: 'a' }], [{ t: 'text', v: 'b' }]] })
    expect(md[2]).toEqual({ t: 'ol', items: [[{ t: 'text', v: 'c' }], [{ t: 'text', v: 'd' }]] })
  })
})
