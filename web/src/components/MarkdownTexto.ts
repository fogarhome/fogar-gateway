import { defineComponent, h, type PropType, type VNode } from 'vue'
import { isGithubLink } from '@/lib/linkPreview'
import { parseMarkdown, type Inline, type MdBlock } from '@/lib/markdown'
import GithubBadge from './GithubBadge.vue'

// A Fogar message's Markdown, rendered node by node with `h()` (never HTML). Next to every link with
// text goes its host, so where it leads shows even if the text says otherwise. With `badges`, a link to
// a GitHub PR or issue becomes a `GithubBadge` (its repo and number come from the URL, so the host is
// not needed): every one of them, with no cap; the badge asks for its state only when on screen.

interface Cards {
  badges: boolean
}
const NONE: Cards = { badges: false }

/** The visible text of some inline nodes. */
function plain(nodes: Inline[]): string {
  return nodes.map((n) => (n.t === 'text' || n.t === 'code' ? n.v : n.t === 'link' || n.t === 'strong' || n.t === 'em' ? plain(n.c) : '')).join('')
}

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
        const github = cards.badges && isGithubLink(n.href)
        // A bare URL, or a text that only says the number ("#522"), is just the badge; a link with
        // its own words keeps them, with the badge after it instead of the host.
        if (github && (n.bare || /^\s*#?\d+\s*$/.test(plain(n.c)))) return h(GithubBadge, { href: n.href })
        const a = h('a', { href: n.href, target: '_blank', rel: 'noopener noreferrer nofollow' }, inline(n.c, NONE))
        const after = github ? h(GithubBadge, { href: n.href }) : h('span', { class: 'host' }, `(${n.host})`)
        return n.bare ? a : h('span', { class: 'enlace' }, [a, ' ', after])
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
    /** GitHub badges: only once the message is complete (mid-stream, the URL may be cut). */
    tarjetas: { type: Boolean, default: false },
  },
  setup(props) {
    return () => {
      const cards: Cards = { badges: props.tarjetas }
      return h('div', { class: 'markdown' }, parseMarkdown(props.text).map((b) => block(b, cards)))
    }
  },
})
