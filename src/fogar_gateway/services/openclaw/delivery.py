"""How the agent hands over a file in a reply, and the reply's text without it.

A line `MEDIA:<path>` of its own, or one made of links to local files (docs/openclaw-protocol.md, "Files
in a reply"). OpenClaw takes the line out when it saves the file, a moment after the last word, and only from
what it delivers itself: until then, and with some engines always, the line is in the text. Its path is of
OpenClaw's machine: it never leaves the gateway, in a client's text or in a log. Pure: no I/O.

Everything here is linear in the text, whoever wrote it: every repetition is possessive."""

import re
from collections.abc import Iterator
from copy import deepcopy
from typing import Any
from urllib.parse import unquote

# What OpenClaw takes for a space (JavaScript's `\s`), and what may dress the line up: a list, a quote, bold,
# code. OpenClaw leaves most dressed lines in the text and delivers nothing: then the file did not arrive,
# which is what the person needs to know.
_SPACE = r"\s\ufeff"
_LEAD = rf"[{_SPACE}\u200b-\u200d\u2060`*_\"'(\\>•#+-]*+"
_NUMBER = re.compile(r"[\s>]*+\d{1,9}[.)]")  # it stays: a number alone may already be out when the rest comes
_WORD = "MEDIA:"
_DIRECTIVE = re.compile(rf"({_LEAD}){_WORD}(.*)", re.IGNORECASE | re.DOTALL)
_WRAPPERS = re.compile(r"\*{1,2}|_{1,2}|`+")  # around the whole line, OpenClaw takes them off
_TRIM = " \t\r\ufeff`\"'*[](){}<>,"

# A source nobody would write meaning something else; and a file's name, whose extension has some letter.
_ORIGIN = re.compile(
    r"/(?=\S)|~(?:[a-z_][\w.-]*+)?[\\/]|\.{1,2}[\\/]|[a-z]:[\\/]|\\\\|file:|sandbox:/|data:\w+/|[a-z][a-z0-9+.-]*+://", re.IGNORECASE
)
_NAME = re.compile(r"\.(?=\w*[a-z])\w{1,10}$", re.IGNORECASE | re.ASCII)
_ROOT = re.compile(r"(?:file:(?://)?)?(?:[a-z]:[\\/]|[/~]|\.{1,2}[\\/]|\\\\)", re.IGNORECASE)
_EXTENSION = re.compile(r"\.\w{1,10}$", re.ASCII)
_QUOTED = re.compile(r"""[\s,]*+(["'`])((?:(?!\1(?:\s|\Z|,\s*+["'`])).)++)\1""", re.DOTALL)

# Links to local files. Spaces are allowed in the path (Markdown does not, and then it would show).
_PLAIN = r"(?:[^\[\]\\]|\\.)*+"
_OPEN_LABEL = rf"\[(?:[^\[\]\\]|\\.|\[{_PLAIN}\])*+"
_LOCAL = r"(?:file:|sandbox:/)"
_TITLE = r"""(?:"[^"]*+"|'[^']*+')?+"""
_LINK = re.compile(
    rf"{_LEAD}(?:!?{_OPEN_LABEL}\]\(\s*+(?:<({_LOCAL}[^<>\n]*+)>?+|({_LOCAL}[^()<>\n]*+(?:\([^()\n]*+\)[^()<>\n]*+)*+))"
    rf"\s*+{_TITLE}\s*+(?:\)|\Z)|<({_LOCAL}[^<>\n]*+)>)[{_SPACE}`*_)\"'.,;:]*+",
    re.IGNORECASE | re.DOTALL,
)
# A closed line whose link goes on in the next one.
_LINK_OPEN = re.compile(rf"{_LEAD}!?{_OPEN_LABEL}(?:\Z|\]\(\s*+(?:\Z|<?{_LOCAL}[^)]*+\Z))", re.IGNORECASE | re.DOTALL)


def _so_far(word: str, then: str = "") -> str:
    """`word`, or any beginning of it, for a text that is still arriving; whole, followed by `then`."""
    pattern = then
    for i, char in enumerate(reversed(word)):
        pattern = f"(?:{re.escape(char)}{pattern})" + ("?" if i < len(word) - 1 else "")
    return pattern


_LOCAL_SO_FAR = f"(?:{_so_far('file:', '.*')}|{_so_far('sandbox:/', '.*')})?"
_LINK_SO_FAR = re.compile(
    rf"{_LEAD}(?:!?(?:{_OPEN_LABEL}(?:\[{_PLAIN})?+\\?|{_OPEN_LABEL}\](?:\(\s*+<?{_LOCAL_SO_FAR})?)?|<{_LOCAL_SO_FAR})",
    re.IGNORECASE | re.DOTALL,
)
# What is not settled in this much of a line waits for its end.
_HEAD = 1024


def _links(line: str) -> tuple[list[str], int]:
    """The files its links hand over, and where what is not one of them starts."""
    found, at = [], 0
    while at < len(line) and (link := _LINK.match(line, at)) is not None:
        source = (link[1] or link[2] or link[3]).strip()
        if source[-1] in "\"'" and source[:-1].rpartition(source[-1])[0][-1:].isspace():
            source = source[:-1].rpartition(source[-1])[0].rstrip()  # its title
        found.append(source)
        at = link.end()
    return found, at


def _sure(source: str, literal: bool) -> bool:
    """It names a file. `literal`: after a plain `MEDIA:` in capitals, OpenClaw's word and not a heading of the
    agent's («Media: 60 km/h»), so also a path from its folder or a name with spaces."""
    if _ORIGIN.match(source) is not None:
        return True
    spaced = re.search(r"\s", source) is not None
    if literal and not spaced and "/" in source:
        return True
    return (literal or not spaced) and _NAME.search(source) is not None


def _value(directive: re.Match[str]) -> tuple[str, bool]:
    """What comes after `MEDIA:`, and whether it is the plain directive in capitals."""
    lead, value = directive[1].strip(" \t\r\n\ufeff"), directive[2].strip(" \t\r\n\ufeff")
    wrapped = _WRAPPERS.fullmatch(lead) is not None and value.endswith(lead)
    literal = directive[0][len(directive[1]):].startswith(_WORD) and (not lead or wrapped)
    if wrapped:
        value = value[: -len(lead)].rstrip()
    elif "*" in lead or "_" in lead:
        value = value.strip("*_ ") if "_" in lead else value.strip("* ")
    return value, literal


def _delivered(line: str) -> tuple[list[str], str]:
    """What the line hands over, and the words left in it; nothing if it is ordinary text."""
    links, end = _links(line)
    if links:
        return (links, "") if end == len(line) else ([], "")
    directive = _DIRECTIVE.match(line)
    if directive is None:
        return [], ""
    value, literal = _value(directive)
    if not literal and not _sure(value.strip(_TRIM), False):
        return [], ""
    quoted = _quoted(value)
    if len(quoted) > 1:
        return quoted, ""
    if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'`":
        whole = value[1:-1].strip()
        return ([whole], "") if _sure(whole, literal) else ([], "")
    return _paths(value, literal)


def _quoted(value: str) -> list[str]:
    """`"a", "b"`, also as a JSON list."""
    if value[:1] == "[" and value[-1:] == "]":
        value = value[1:-1]
    found, at = [], 0
    while (quoted := _QUOTED.match(value, at)) is not None:
        found.append(quoted[2])
        at = quoted.end()
    return found if not value[at:].strip(" \t,") else []


def _paths(value: str, literal: bool) -> tuple[list[str], str]:
    """Paths one after another, each with its spaces: a path goes on until its extension or the next origin."""
    parts: list[list[int]] = []  # [start, end]
    rooted = extended = several = False
    for word in re.finditer(r"\S+", value):
        text = word[0].strip(_TRIM)
        origin = _ORIGIN.match(text) is not None
        if parts and rooted and not origin and not (extended and re.search(r"[/\\]", text)):
            parts[-1][1] = word.end()
        else:
            several = several or (bool(parts) and origin)
            parts.append([word.start(), word.end()])
            rooted = _ROOT.match(text) is not None
        extended = _EXTENSION.search(text) is not None
    sources: list[str] = []
    words: list[str] = []
    for start, end in parts:
        source = value[start:end].strip(_TRIM)
        local = _ORIGIN.match(source) is not None or (re.search(r"[/\\]", source) is not None and _sure(source, False))
        (sources if local else words).append(source if local else value[start:end])
    whole = value.strip(_TRIM)
    if words and len(sources) < 2 and not several and "://" not in whole and _sure(whole, literal):
        return [whole], ""
    return sources, " ".join(words) if sources else ""


def _may_deliver(line: str) -> bool:
    """A line still arriving that could end up handing something over. Once False, it stays so."""
    line = line[:_HEAD]
    _, at = _links(line)
    if _LINK_SO_FAR.fullmatch(line, at) is not None:
        return bool(line)
    directive = _DIRECTIVE.match(line)
    if directive is None:
        rest = line[re.match(_LEAD, line).end():]  # type: ignore[union-attr]  # it matches the empty text
        return _WORD.startswith(rest.upper())
    lead, value = directive[1].strip(" \t\r\n\ufeff"), directive[2].lstrip(_TRIM + "_")
    if directive[0][len(directive[1]):].startswith(_WORD) and (not lead or _WRAPPERS.fullmatch(lead)):
        return True
    return len(value.split(None, 1)) < 2 or _ORIGIN.match(value) is not None


# -- what is code, where nothing is handed over -----------------------------------------

_QUOTE_MARK = re.compile(r" {0,3}> ?")
_ITEM = re.compile(r" {0,3}(?:[-+*]|(\d{1,9})[.)])(?: +|\Z)")
_RULE = re.compile(r" {0,3}(?:(?:\* *+){3,}|(?:- *+){3,}|(?:_ *+){3,}|#{1,6}(?: .*)?)\Z", re.DOTALL)
_UNDERLINE = re.compile(r" {0,3}(?:=++|-++) *+\Z")  # of a title: only under a paragraph
_FENCE = re.compile(r" {0,3}(`{3,}+(?=[^`]*\Z)|~{3,}+)")
_BOXES = 50  # nested deeper, the rest is not followed


class _Blocks:
    """Which lines of a Markdown text are code, line by line: fenced or indented, also inside lists and quotes.

    shortcut: no tables, HTML or code spans over several lines; a line it takes wrongly for text only loses its
    path. Use a Markdown parser if a real reply loses more."""

    def __init__(self) -> None:
        self._boxes: list[int] = []  # what is open: a list item's width, 0 a quote
        self._fence = ""
        self._paragraph = False

    def code(self, line: str) -> bool:
        line = line.expandtabs(4)
        at = kept = 0
        for width in self._boxes:
            if width == 0:
                mark = _QUOTE_MARK.match(line, at)
                if mark is None:
                    break
                at = mark.end()
            elif line[at:at + width].strip(" "):
                break
            else:
                at += width
            kept += 1
        rest = line[at:]
        blank = not rest.strip()
        whole = kept == len(self._boxes)
        if self._fence and whole:
            closing = rest.strip()
            if len(rest) - len(rest.lstrip(" ")) < 4 and len(closing) >= len(self._fence) and not closing.strip(self._fence[0]):
                self._fence = ""
            return True
        self._fence = ""
        if not whole and not blank and self._paragraph and not self._starts(rest):
            return False  # the paragraph goes on, whatever box it is in
        if not whole:
            del self._boxes[kept:]
            self._paragraph = False
        while not blank and not self._indented(rest) and len(self._boxes) < _BOXES:
            mark, item = _QUOTE_MARK.match(rest), _ITEM.match(rest)
            if mark is not None:
                self._boxes.append(0)
                rest = rest[mark.end():]
            elif item is not None and _RULE.match(rest) is None and self._opens(item, rest):
                body = rest[item.end():]
                width = item.end() if body.strip() else len(item[0].rstrip(" ")) + 1
                if body.strip() and item.end() - len(item[0].rstrip(" ")) > 4:
                    width = len(item[0].rstrip(" ")) + 1  # code from its first line
                self._boxes.append(width)
                rest = rest[width:]
            else:
                break
            self._paragraph = False
            blank = not rest.strip()
        if blank:
            self._paragraph = False
            return False
        if self._indented(rest):
            return not self._paragraph
        fence = _FENCE.match(rest)
        self._fence = fence[1] if fence is not None else ""
        title = self._paragraph and _UNDERLINE.match(rest) is not None
        self._paragraph = fence is None and _RULE.match(rest) is None and not title
        return fence is not None

    @staticmethod
    def _indented(rest: str) -> bool:
        return rest.startswith("    ")

    def _opens(self, item: re.Match[str], rest: str) -> bool:
        return not self._paragraph or (item[1] in (None, "1") and bool(rest[item.end():].strip()))

    def _starts(self, rest: str) -> bool:
        """It is not one more line of the paragraph."""
        if self._indented(rest):
            return False
        item = _ITEM.match(rest)
        return any(p.match(rest) for p in (_QUOTE_MARK, _RULE, _FENCE)) or (item is not None and self._opens(item, rest))


# -- the text without its delivery lines ------------------------------------------------


def _line(text: str, at: int, partial: bool) -> tuple[str, int | None]:
    """The line at `at` and where the next one starts; None if it may go on (also after a `\\r`: its `\\n`)."""
    end = text.find("\n", at)
    if (back := text.find("\r", at, end if end >= 0 else len(text))) >= 0:
        if partial and back + 1 == len(text):
            return text[at:back], None
        return text[at:back], back + (2 if end == back + 1 else 1)
    if end >= 0:
        return text[at:end], end + 1
    return text[at:], None if partial else len(text)


class DeliveryText:
    """`split_delivery` for a text that arrives in pieces: each line is read once, when it is closed."""

    def __init__(self) -> None:
        self._text = ""  # of the lines read so far
        self._at = 0  # where they end
        self._blocks = _Blocks()
        self.sources: list[str] = []

    def read(self, text: str) -> str:
        """All of the text that has arrived, clean: more may come, so a last line that could still hand over a
        file is left out. The result only grows with the text."""
        self._text = "".join([self._text, *self._closed(text, partial=True)])
        line, end = _line(text, self._at, True)
        number = found[0] if (found := _NUMBER.match(line)) is not None else ""
        held = end is not None or _may_deliver(line[len(number):])  # closed: its link goes on in the next one
        return self._text + (number if held else line)

    def whole(self, text: str) -> tuple[str, list[str]]:
        """The text, clean, if it ends here; what comes next is read as if this had not been asked."""
        end = deepcopy(self)
        return "".join([end._text, *end._closed(text, partial=False)]), end.sources

    def _closed(self, text: str, partial: bool) -> Iterator[str]:
        while self._at < len(text):
            line, end = _line(text, self._at, partial)
            if end is None:
                return
            number = found[0] if (found := _NUMBER.match(line)) is not None else ""
            body = line[len(number):]
            ending = text[self._at + len(line):end]
            links, at = _links(body)
            if _LINK_OPEN.match(body, at if at < len(body) else 0) is not None and end < len(text) + partial:
                # shortcut: a link over two lines; read more if a real reply breaks one further.
                following, after = _line(text, end, partial)
                joined = f"{body}\n{following}"
                if after is None and _may_deliver(joined):
                    return
                links, at = _links(joined)
                if after is not None and links and at == len(joined) and following.strip():
                    code = self._blocks.code(line)
                    self._blocks.code(following)
                    ending = text[end + len(following):after]
                    yield from self._take(text[self._at:after], [] if code else links, number, "", ending)
                    self._at = after
                    continue
            sources, words = _delivered(body)
            code = self._blocks.code(line)
            yield from self._take(text[self._at:end], [] if code else sources, number, words, ending)
            self._at = end

    def _take(self, line: str, sources: list[str], number: str, words: str, ending: str) -> Iterator[str]:
        self.sources += sources
        if not sources:
            yield line
        elif number or words:
            yield " ".join(filter(None, (number, words))) + ending


_ANY = re.compile(rf"{_WORD}|{_LOCAL}", re.IGNORECASE)  # without one of these no line hands anything over


def split_delivery(text: str) -> tuple[str, list[str]]:
    """`text` without its delivery lines, and what they hand over. In doubt a line stays; a path is no doubt."""
    return DeliveryText().whole(text) if _ANY.search(text) is not None else (text, [])


# The blocks OpenClaw puts in a reply where the line was.
FILE_BLOCKS = ("image", "audio", "attachment", "attachment_error")  # a `type` may be anything
_AUDIO_CAPTION = "Audio reply"  # OpenClaw's own words next to an `audio` block, not the agent's


def reply_text(message: object) -> tuple[str, list[str]]:
    """The text of a whole `assistant` message as the person reads it, and what its delivery lines hand over
    (still there: OpenClaw has not saved those files, or never will)."""
    return reply_parts(message)[:2]


def reply_parts(message: object) -> tuple[str, list[str], list[int]]:
    """`reply_text`, and how long the text before each block is, as if the message ended there."""
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return *split_delivery(content), []
    blocks = content if isinstance(content, list) else []
    audio = next((n for n, b in enumerate(blocks) if isinstance(b, dict) and b.get("type") == "audio"), None)
    joined = ""
    sources: list[str] = []
    before: list[int] = []
    after_file = False
    for block in blocks:
        before.append(len(joined))
        if not isinstance(block, dict):
            continue
        if block.get("type") in FILE_BLOCKS:
            after_file = True
        text = block.get("text")
        if block.get("type") != "text" or not isinstance(text, str) or (audio is not None and text == _AUDIO_CAPTION):
            continue
        first = _line(text, 0, False)[0]
        text, handed = split_delivery(text)  # each block on its own: a line never goes on in the next one
        sources += handed
        apart = after_file or bool(handed and split_delivery(first)[1])
        if apart and joined and text and not joined.endswith("\n") and not text.startswith("\n"):
            joined += "\n"  # the line break went away with the line
        joined += text
        after_file = apart and not text
    if audio is not None:  # up to it, that caption is still text
        early, _, lengths = reply_parts({"content": blocks[:audio]})
        before[: audio + 1] = [*lengths, len(early)]
    return joined, sources, before


# -- the `message` tool: the other way to hand over a file -------------------------------

_SAFE_ARGS = frozenset({"action", "channel", "message", "text", "caption"})
_STAGED = re.compile(r"---[0-9a-f]{8}-[0-9a-f-]{27}(?=\.|$)", re.IGNORECASE)


def local_path(source: str) -> str:
    """A `file:` or `sandbox:` address as its path, so that one file is told the same way however it came."""
    if (address := re.match(r"(?:file:(?://)?|sandbox:(?=/))", source, re.IGNORECASE)) is None:
        return source
    return unquote(source[address.end():])


def base_name(source: str) -> str:
    """The file's own name in a path or an address; "" if it has none."""
    source = local_path(source)
    if re.match(r"https?:", source, re.IGNORECASE):
        source = re.split(r"[?#]", source.partition("//")[2].partition("/")[2])[0]
    elif re.match(r"data:", source, re.IGNORECASE):
        return ""
    return _STAGED.sub("", re.split(r"[/\\]|%2f|%5c", source.rstrip("/\\"), flags=re.IGNORECASE)[-1])


def is_message_tool(name: object) -> bool:
    """`message`, also as `claude-cli` names it (`mcp__<server>__message`)."""
    return isinstance(name, str) and name.rpartition("__")[2] == "message"


def shown_args(name: object, args: Any) -> Any:
    """The arguments of a tool call as a client may see them: those of `message` without the paths of what it
    sends (its result is not shown: it may name them). Any other tool shows its own, paths included."""
    if not is_message_tool(name):
        return args
    return _shown(args) if isinstance(args, dict) else None  # a text is JSON that could not be read


def _shown(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: split_delivery(v)[0] if k in _SAFE_ARGS and isinstance(v, str)
            else base_name(v) if isinstance(v, str) else _shown(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [base_name(v) if isinstance(v, str) else _shown(v) for v in value]
    return value


_SENT_HERE = "to the current source conversation"
_SOURCE_ARGS = ("media", "mediaUrl", "path", "filePath", "fileUrl")


def _sources(args: Any) -> list[str]:
    if not isinstance(args, dict):
        return []
    several = args.get("attachments")
    items = [args, *(a for a in several if isinstance(a, dict))] if isinstance(several, list) else [args]
    return [v for item in items for k in _SOURCE_ARGS if isinstance(v := item.get(k), str) and v]


def sent_reply(data: dict) -> tuple[str, list[str]] | None:
    """`(text, sources)` of what the `message` tool just sent to this very conversation, from its
    `session.tool` result; None if it is another tool, it failed or it went somewhere else. Through
    `claude-cli` the result says only that it was sent here: the sources are in its `args`, and the text comes
    by itself in the reply (2026.12.22)."""
    result = data.get("result")
    details = result.get("details") if isinstance(result, dict) else None
    reply = details.get("sourceReply") if isinstance(details, dict) else None
    if data.get("phase") != "result" or data.get("isError") or not isinstance(result, dict):
        return None
    if not is_message_tool(data.get("name")):
        return None
    if details is None and _SENT_HERE in str(result.get("content")):
        return "", _sources(data.get("args"))
    if not isinstance(reply, dict):
        return None
    several = reply.get("mediaUrls")
    sources = several if isinstance(several, list) and several else [reply.get("mediaUrl")]
    text = reply.get("text")
    return split_delivery(text)[0] if isinstance(text, str) else "", [s for s in sources if isinstance(s, str) and s]
