import { defineComponent, h, type PropType, type VNode } from 'vue'
import { parseMarkdown, type Inline } from '../lib/ui'

// El markdown de un bloque, pintado nodo a nodo con `h()` (nunca HTML). Junto a cada enlace va su
// host, para que se vea adónde lleva aunque el texto diga otra cosa.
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
      case 'link':
        return h('span', { class: 'enlace' }, [
          h('a', { href: n.href, target: '_blank', rel: 'noopener noreferrer nofollow' }, inline(n.c)),
          h('span', { class: 'host fg-meta' }, ` (${n.host})`),
        ])
    }
  })
}

export default defineComponent({
  name: 'MarkdownUi',
  props: { text: { type: String as PropType<string>, required: true } },
  setup(props) {
    return () =>
      h(
        'div',
        { class: 'markdown' },
        parseMarkdown(props.text).map((b) =>
          b.t === 'p' ? h('p', inline(b.c)) : h(b.t, b.items.map((it) => h('li', inline(it)))),
        ),
      )
  },
})
