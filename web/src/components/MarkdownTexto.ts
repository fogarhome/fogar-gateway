import { defineComponent, h, type PropType, type VNode } from 'vue'
import { parseMarkdown, type Inline, type MdBlock } from '@/lib/markdown'

// El Markdown de un mensaje de Fogar, pintado nodo a nodo con `h()` (nunca HTML). Junto a cada enlace
// con texto va su host, para que se vea adónde lleva aunque el texto diga otra cosa.
function inline(nodes: Inline[]): (VNode | string)[] {
  return nodes.map((n) => {
    switch (n.t) {
      case 'text':
        return n.v
      case 'code':
        return h('code', n.v)
      case 'strong':
        return h('strong', inline(n.c))
      case 'em':
        return h('em', inline(n.c))
      case 'link': {
        const a = h('a', { href: n.href, target: '_blank', rel: 'noopener noreferrer nofollow' }, inline(n.c))
        return n.bare ? a : h('span', { class: 'enlace' }, [a, h('span', { class: 'host' }, ` (${n.host})`)])
      }
    }
  })
}

function block(b: MdBlock): VNode {
  switch (b.t) {
    case 'p':
      return h('p', inline(b.c))
    // Dentro de un mensaje, un `#` no compite con los títulos de la página: h3 a h6.
    case 'h':
      return h(`h${Math.min(b.level + 2, 6)}`, { class: 'titulo' }, inline(b.c))
    case 'ul':
    case 'ol':
      return h(b.t, b.items.map((it) => h('li', inline(it))))
    case 'code':
      return h('pre', { tabindex: 0 }, h('code', b.v))
    case 'quote':
      return h('blockquote', b.c.map(block))
    case 'table':
      return h('div', { class: 'tabla', tabindex: 0 }, [
        h('table', { class: 'fg-tabla' }, [
          h('thead', h('tr', b.head.map((c) => h('th', { scope: 'col' }, inline(c))))),
          h('tbody', b.rows.map((r) => h('tr', r.map((c) => h('td', inline(c)))))),
        ]),
      ])
    case 'hr':
      return h('hr')
  }
}

export default defineComponent({
  name: 'MarkdownTexto',
  props: { text: { type: String as PropType<string>, required: true } },
  setup(props) {
    return () => h('div', { class: 'markdown' }, parseMarkdown(props.text).map(block))
  },
})
