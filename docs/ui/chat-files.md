# Files in the chat («archivos en el chat»): design contract

How a file is shown in a conversation, whoever left it there: a person (`attachments` of a message)
or the agent (`attachments` of its reply). Chosen 2026-12-31 by Sito: direction **Mitad y mitad**,
the document at the right of the chat and resized «como una barra lateral cualquiera normal».
Discarded: the document in the place of the list of chats, and a full-size document with tabs and a
strip of pages. What the three left open follows Sito's rule 7 (`web/PRODUCT.md`): as Claude's app
does it, when it is for the comfort of who uses it. Notes in Obsidian: «FGA Plan 2026-12-31 - Ver
contenido en el chat». The wire is in `docs/client-protocol.md`; the sizes, keys and states of the
Mac app, in fogar-agent's `apps/macos/DESIGN.md`.

| Client | State |
|---|---|
| Mac (fogar-agent) | built as written here |
| Web panel | files of a message and of a reply, in `AdjuntosMensaje.vue`: images small and enlarged, the rest downloaded, and why one cannot be had. **Pending**, in a change of their own: documents open at the right, ← →, the outline, «Guardar todos…», and a file on its way that shows up by itself (today the conversation is opened again) |

## 1. In the thread

1. Under the text of its message or reply, in the order they came. Never over what is being read.
2. An image is seen small, whole, in a place kept from its `width` and `height` before it comes.
   Anything else is a row: icon, name cut in the middle, type and size, and a way to save it.
3. The one that is open is outlined.
4. A reply may be only its files: no empty bubble, nothing to copy, nothing to hear.
5. One on its way (`attachment_pending`) is a row with its name, as tall as the row it will be. When
   it comes, what is being read does not move.
6. One that cannot be had says what happens and what can be done, in its own row, with nothing to
   press. The broken arch (`status-marks.md`) only for what failed, not for what expired or was
   deleted.
7. Two or more that can be saved: «Guardar todos…». One folder, never over a file that is there; what
   failed is said by name and the rest are saved.

## 2. Open

1. **A document** (PDF, text, CSV) goes in a panel at the right, and the chat goes on beside it. Its
   edge is dragged and its width remembered. Short of room, the list of chats goes meanwhile.
2. **An image** goes over the whole window, on the dark, and the document under it waits.
3. ← → go between the files of the same message or reply; Esc closes one thing at a time.
4. Never an empty screen: what happens, what can be done and one way out. «Reintentar» only for what
   may come.
5. Nothing in a file is followed or run. Text is drawn as text, never as HTML or Markdown.
6. Another chat or another account closes it, and nothing of it is kept.

## 3. Out of scope

- The panel does not open by itself when a file comes: it would move what is being read.
- The list of every file of a conversation goes with the session's own window, a later piece.
- Audio and video, editing a file, and files over the gateway's download limit.
