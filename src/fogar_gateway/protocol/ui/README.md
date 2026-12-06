# fogar.ui v1: chat surfaces

The single source of the chat UI contract shared by every Fogar client (web panel, macOS, TV, remote).
Clients copy this directory as-is; CI checks the copy against this one.

- `v1.schema.json`: a surface `{v, surfaceId, text, blocks[]}` with five closed block types:
  `markdown`, `options`, `approval`, `steps` and `card` (zero or one child, never another card).
- `fixtures/valid/*.json`: surfaces every client must render. Each has a `.txt` with the exact
  plain-text fallback (`text`) the gateway writes for it.
- `fixtures/invalid/*.json`: surfaces the schema rejects. The gateway never forwards them.

Rules for renderers:

- Never render HTML. Markdown is a subset (bold, italic, code, lists, `[text](https://host/...)`
  links). Turn off everything else your markdown library does: reference links, autolinks,
  linkify of bare URLs, images, raw HTML. Next to each link show its parsed host. A link your URL
  parser rejects (port over 65535, `https://999.1.1.1`) stays as plain text and never breaks the
  block (`fixtures/valid/link-unparseable.json`).
- `text` is plain text: never render it as markdown.
- Agents: in `markdown`, `][`, `]:`, `![` and `<` followed by a letter, `/`, `!` or `?` reject the
  block (they would open references, autolinks, images or HTML). Write `a < b`, not `a<b`.
- A block type you do not support: skip it. If you support none, show `text`.
- A new surface with the same `surfaceId` replaces the old one entirely.
- `answers` (written by the gateway) lists the answered blocks: mark the choice and disable their
  buttons. Answer a block with `POST /conversations/{id}/ui-actions` (client-protocol.md §20);
  each block takes one answer.
- Ids and option values are for replies to the gateway; never show or speak them.

The gateway validates (`services/ui.py`): it strips control, bidi and invisible characters, drops
any invalid block, repeated id or repeated option value on its own, and writes `text`.
