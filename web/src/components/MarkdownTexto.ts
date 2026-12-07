import { defineComponent, h, type PropType, type VNode } from 'vue'
import { isGithubLink } from '@/lib/linkPreview'
import { parseMarkdown, type Inline, type MdBlock } from '@/lib/markdown'
import TarjetaGithub from './TarjetaGithub.vue'

// El Markdown de un mensaje de Fogar, pintado nodo a nodo con `h()` (nunca HTML). Junto a cada enlace
// con texto va su host, para que se vea adónde lleva aunque el texto diga otra cosa. Con `cards`, un
// enlace a una PR o issue de GitHub pasa a `TarjetaGithub` (que enseña el enlace hasta tener la tarjeta).

/** Tarjetas que quedan en este mensaje: un mensaje con cien PR no gasta la cuota de GitHub del gateway. */
interface Cards {
  left: number
}
export const MAX_CARDS = 10
const NONE: Cards = { left: 0 }

function inline(nodes: Inline[], cards: Cards): (VNode | string)[] {
  return nodes.map((n) => {
    switch (n.t) {
      case 'text':
        return n.v
      case 'code':
        return h('code', n.v)
      case 'strong':
        return h('strong', inline(n.c, cards))
      case 'em':
        return h('em', inline(n.c, cards))
      case 'link': {
        const a = h('a', { href: n.href, target: '_blank', rel: 'noopener noreferrer nofollow' }, inline(n.c, NONE))
        const link = n.bare ? a : h('span', { class: 'enlace' }, [a, h('span', { class: 'host' }, ` (${n.host})`)])
        if (cards.left <= 0 || !isGithubLink(n.href)) return link
        cards.left--
        return h(TarjetaGithub, { href: n.href }, () => link)
      }
    }
  })
}

function block(b: MdBlock, cards: Cards): VNode {
  const ins = (c: Inline[]) => inline(c, cards)
  switch (b.t) {
    case 'p':
      return h('p', ins(b.c))
    // Dentro de un mensaje, un `#` no compite con los títulos de la página: h3 a h6.
    case 'h':
      return h(`h${Math.min(b.level + 2, 6)}`, { class: 'titulo' }, ins(b.c))
    case 'ul':
      return h('ul', b.items.map((it) => h('li', ins(it))))
    case 'ol':
      return h('ol', b.start === 1 ? {} : { start: b.start }, b.items.map((it) => h('li', ins(it))))
    case 'code':
      return h('pre', { tabindex: 0 }, h('code', b.v))
    case 'quote':
      return h('blockquote', b.c.map((q) => block(q, cards)))
    case 'table':
      return h('div', { class: 'tabla', tabindex: 0 }, [
        h('table', { class: 'fg-tabla' }, [
          h('thead', h('tr', b.head.map((c) => h('th', { scope: 'col' }, ins(c))))),
          h('tbody', b.rows.map((r) => h('tr', r.map((c) => h('td', ins(c)))))),
        ]),
      ])
    case 'hr':
      return h('hr')
  }
}

export default defineComponent({
  name: 'MarkdownTexto',
  props: {
    text: { type: String as PropType<string>, required: true },
    /** Tarjetas de GitHub: solo con el mensaje terminado (a medias, la URL puede estar incompleta). */
    tarjetas: { type: Boolean, default: false },
  },
  setup(props) {
    return () => {
      const cards: Cards = { left: props.tarjetas ? MAX_CARDS : 0 }
      return h('div', { class: 'markdown' }, parseMarkdown(props.text).map((b) => block(b, cards)))
    }
  },
})
