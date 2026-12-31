"""How the agent hands over a file in a reply, and the reply's text without it.

A line `MEDIA:<path>` of its own, or one made of links to local files (docs/openclaw-protocol.md, "Files
in a reply"). OpenClaw takes the line out when it saves the file, a moment after the last word, and only from
what it delivers itself: until then, and with some engines always, the line is in the text. Its path is of
OpenClaw's machine: it never leaves the gateway, in a client's text or in a log. Pure: no I/O."""

import re
from typing import Any

# Lines the agent dresses up (a list, bold, code) count too: OpenClaw does not take all of them, and then the
# file did not arrive, which is what the person needs to know.
_LEAD = r"[\s`*_\"'(\\>-]*"
_NUMBER = re.compile(r"\d{1,3}[.)]")  # it stays: a number alone may already be out when the rest comes
_DIRECTIVE = re.compile(rf"{_LEAD}MEDIA:\s*(\S.*)", re.IGNORECASE)
_FILE_LINK = re.compile(rf"{_LEAD}!?\[[^\]]*\]\(\s*<?((?:file:|sandbox:).*)\)\s*", re.IGNORECASE)
_LINK_START = re.compile(r"\)\s*!?\[[^\]]*\]\(\s*<?(?=file:|sandbox:)", re.IGNORECASE)


def _so_far(word: str, then: str = "") -> str:
    """`word`, or any beginning of it, for a text that is still arriving; whole, followed by `then`."""
    pattern = then
    for i, char in enumerate(reversed(word)):
        pattern = f"(?:{re.escape(char)}{pattern})" + ("?" if i < len(word) - 1 else "")
    return pattern


_MAY_DELIVER = re.compile(
    rf"{_LEAD}(?:{_so_far('MEDIA:', '.*')}"
    rf"|!|!?\[[^\]]*(?:\](?:\(\s*<?(?:{_so_far('file:', '.*')}|{_so_far('sandbox:', '.*')})?)?)?)?",
    re.IGNORECASE,
)
# Cheap look at new text: without one of these, no line of it delivers anything.
DELIVERY_HINT = re.compile(r"MEDIA:|\]\(\s*<?(?:file|sandbox):", re.IGNORECASE)
_FENCE = re.compile(r" {0,3}(`{3,}(?=[^`]*$)|~{3,})")
_CODE_INDENT = re.compile(r"(?: {4}|\t)\s*\S")
_SOURCE = re.compile(r"[/\\]|^~|^[a-z][a-z0-9+.-]*:|\.\w{1,10}$", re.IGNORECASE)
_NEXT_SOURCE = re.compile(r"\s+(?=[/~]|[a-z]:[\\/]|file:|https?:)", re.IGNORECASE)
_QUOTED = re.compile(r"""(["'`])(.+?)\1(?=\s*(?:[,\]]|$))""")
_TRIM = " \t\r`\"'*_[](){}<>,"


def _delivered(line: str) -> list[str]:
    """What the line hands over; empty if it is ordinary text."""
    if (link := _FILE_LINK.fullmatch(line)) is not None:
        return [part.strip(_TRIM) for part in _LINK_START.split(link[1])]
    directive = _DIRECTIVE.fullmatch(line)
    value = directive[1].strip(_TRIM) if directive is not None else ""
    if directive is None or not _SOURCE.search(value):
        return []  # «Media: 3,5 puntos»
    quoted = [q[1] for q in _QUOTED.findall(directive[1])]
    return quoted if len(quoted) > 1 else [part.strip(_TRIM) for part in _NEXT_SOURCE.split(value)]


def split_delivery(text: str, *, partial: bool = False) -> tuple[str, list[str]]:
    """`text` without its delivery lines, and what they hand over. `partial`: more text may come, so a last
    line that could still become one is left out; the result only grows with the text.

    shortcut: words left in a delivery line besides its paths are dropped (OpenClaw keeps some); parse it
    like `splitMediaFromOutput` if a real reply loses one."""
    kept: list[str] = []
    sources: list[str] = []
    fence = ""
    blank = True  # an indented line after a blank one is code
    lines = text.split("\n")
    for i, line in enumerate(lines):
        last = i == len(lines) - 1
        whole = line if last else line + "\n"
        if fence:
            kept.append(whole)
            closing = line.strip()
            if len(closing) >= len(fence) and not closing.strip(fence[0]):
                fence = ""
            continue
        number = found[0] if (found := _NUMBER.match(line)) is not None else ""
        if last and partial and _MAY_DELIVER.fullmatch(line, len(number)):
            kept.append(number)
            break
        code = blank and _CODE_INDENT.match(line) is not None
        if not code and (handed := _delivered(line[len(number):])):
            sources += handed
            if number:
                kept.append(number + whole[len(line):])
            continue
        if (opening := _FENCE.match(line)) is not None:
            fence = opening[1]
        kept.append(whole)
        blank = code or not line.strip()
    return "".join(kept), sources


# The blocks OpenClaw puts in a reply where the line was.
FILE_BLOCKS = frozenset({"image", "audio", "attachment", "attachment_error"})
_AUDIO_CAPTION = "Audio reply"  # OpenClaw's own words next to an `audio` block, not the agent's


def reply_text(message: object) -> tuple[str, list[str]]:
    """The text of a whole `assistant` message as the person reads it, and what its delivery lines hand over
    (still there: OpenClaw has not saved those files, or never will)."""
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return split_delivery(content)
    blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    audio = any(b.get("type") == "audio" for b in blocks)
    joined = ""
    after_file = False
    for block in blocks:
        if block.get("type") in FILE_BLOCKS:
            after_file = True
        text = block.get("text")
        if block.get("type") != "text" or not isinstance(text, str) or (audio and text == _AUDIO_CAPTION):
            continue
        if after_file and joined and not joined.endswith("\n") and not text.startswith("\n"):
            joined += "\n"  # the line break went away with the line
        joined += text
        after_file = False
    return split_delivery(joined)


# -- the `message` tool: the other way to hand over a file -------------------------------

_SAFE_ARGS = frozenset({"action", "channel", "message", "text", "caption", "attachments"})
_STAGED = re.compile(r"---[0-9a-f]{8}-[0-9a-f-]{27}(?=\.|$)", re.IGNORECASE)


def base_name(source: str) -> str:
    """The file's own name in a path or an address; "" if it has none."""
    if re.match(r"https?:", source, re.IGNORECASE):
        source = re.split(r"[?#]", source.partition("//")[2].partition("/")[2])[0]
    elif re.match(r"data:", source, re.IGNORECASE):
        return ""
    return _STAGED.sub("", re.split(r"[/\\]", source.rstrip("/\\"))[-1])


def is_message_tool(name: object) -> bool:
    """`message`, also as `claude-cli` names it (`mcp__<server>__message`)."""
    return isinstance(name, str) and name.rpartition("__")[2] == "message"


def shown_args(name: object, args: Any) -> Any:
    """The arguments of a tool call as a client may see them: those of `message` without the paths of what it
    sends. Any other tool shows its own, paths included."""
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


def shown_result(name: object, result: str | None) -> str | None:
    """What a tool answered as a client may see it: `message` may name the path it was given."""
    if result is None or not is_message_tool(name):
        return result
    return re.sub(r"(?<![\w:/])(?:~?/|[A-Za-z]:[\\/])[^\s\"'`]+", lambda m: base_name(m[0]), result)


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
    if details is None and is_message_tool(data.get("name")) and _SENT_HERE in str(result.get("content")):
        return "", _sources(data.get("args"))
    if not isinstance(reply, dict):
        return None
    several = reply.get("mediaUrls")
    sources = several if isinstance(several, list) and several else [reply.get("mediaUrl")]
    text = reply.get("text")
    return split_delivery(text)[0] if isinstance(text, str) else "", [s for s in sources if isinstance(s, str) and s]
