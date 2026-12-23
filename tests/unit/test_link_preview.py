"""Vista previa de PR e issues de GitHub (`services/link_preview.py`) con un GitHub falso."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from fogar_gateway.services import link_preview as lp
from fogar_gateway.services.link_preview import LinkPreviews, parse_github


class FakeGitHub:
    def __init__(
        self, status: int = 200, body: object = None, delay: float = 0.0, headers: dict | None = None
    ) -> None:
        self.status, self.delay, self.urls = status, delay, []
        self.reply_headers = headers or {}
        self.active = self.peak = 0
        self.headers: list[httpx.Headers] = []
        self.body = body if body is not None else {"title": "Arreglo", "state": "open"}

    async def handler(self, request: httpx.Request) -> httpx.Response:
        self.urls.append(str(request.url))
        self.headers.append(request.headers)
        self.active += 1
        self.peak = max(self.peak, self.active)
        if self.delay:
            await asyncio.sleep(self.delay)
        self.active -= 1
        content = self.body if isinstance(self.body, bytes) else json.dumps(self.body).encode()
        return httpx.Response(self.status, content=content, headers=self.reply_headers)


# Los mismos casos que lee el panel (`web/src/lib/linkPreview.ts`): las dos formas tienen que coincidir.
SHARED = json.loads(
    (Path(__file__).resolve().parents[2] / "web/src/lib/githubLinks.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("url", SHARED["accept"])
def test_shared_cases_accept(url):
    assert parse_github(url) is not None


@pytest.mark.parametrize("url", SHARED["reject"])
def test_shared_cases_reject(url):
    assert parse_github(url) is None


def previews(gh: FakeGitHub, clock=None) -> LinkPreviews:
    kw = {"clock": clock} if clock else {}
    return LinkPreviews(transport=httpx.MockTransport(gh.handler), **kw)


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("https://github.com/fogarhome/fogar-gateway/pull/516", "fogarhome/fogar-gateway#516"),
        ("https://github.com/Foo/Bar.js/issues/7", "foo/bar.js#7"),
        ("https://github.com/a/b/pull/3/files", "a/b#3"),
        ("https://github.com/a/b/pull/3/", "a/b#3"),
        ("https://github.com/a/b/issues/3#issuecomment-1", "a/b#3"),
        ("https://github.com/a/b/pull/3?w=1", "a/b#3"),
    ],
)
def test_parse_github_accepts(url, key):
    ref = parse_github(url)
    assert ref is not None and ref.key == key


def test_parse_github_rejects_too_long():
    assert parse_github("https://github.com/a/b/pull/1?" + "x" * 3000) is None


async def test_unsupported_url_never_touches_the_network():
    gh = FakeGitHub()
    assert await previews(gh).preview("https://example.com/a/b/pull/1") is None
    assert gh.urls == []


@pytest.mark.parametrize(
    ("body", "kind", "state"),
    [
        ({"title": "t", "state": "open"}, "issue", "open"),
        ({"title": "t", "state": "closed"}, "issue", "closed"),
        ({"title": "t", "state": "open", "pull_request": {"merged_at": None}}, "pr", "open"),
        ({"title": "t", "state": "open", "draft": True, "pull_request": {}}, "pr", "draft"),
        ({"title": "t", "state": "closed", "pull_request": {"merged_at": None}}, "pr", "closed"),
        ({"title": "t", "state": "closed", "pull_request": {"merged_at": "2026-12-07T10:00:00Z"}}, "pr", "merged"),
    ],
)
async def test_states(body, kind, state):
    gh = FakeGitHub(body=body)
    got = await previews(gh).preview("https://github.com/Fogarhome/Gw/pull/5")
    assert got == {"kind": kind, "repo": "Fogarhome/Gw", "number": 5, "title": "t", "state": state}
    # La URL de la API se construye con las piezas validadas; sin token ni nada del entorno.
    assert gh.urls == ["https://api.github.com/repos/Fogarhome/Gw/issues/5"]
    assert "authorization" not in gh.headers[0]


@pytest.mark.parametrize("status", [301, 403, 404, 429, 500])
async def test_github_errors_give_no_preview(status):
    assert await previews(FakeGitHub(status=status)).preview("https://github.com/a/b/pull/1") is None


@pytest.mark.parametrize(
    "body",
    [b"no es json", [], {"title": 1, "state": "open"}, {"title": "t", "state": "x"},
     {"title": "t", "state": "open", "pull_request": "sí"}],
)
async def test_malformed_body_gives_no_preview(body):
    assert await previews(FakeGitHub(body=body)).preview("https://github.com/a/b/issues/1") is None


async def test_too_large_and_timeout_give_no_preview(monkeypatch):
    monkeypatch.setattr(lp, "MAX_BYTES", 10)
    assert await previews(FakeGitHub()).preview("https://github.com/a/b/issues/1") is None
    monkeypatch.setattr(lp, "TIMEOUT_S", 0.01)
    assert await previews(FakeGitHub(delay=1)).preview("https://github.com/a/b/issues/2") is None


async def test_title_is_cleaned_and_cut():
    title = "a‮b​c\x07\nd" + "x" * 300
    got = await previews(FakeGitHub(body={"title": title, "state": "open"})).preview(
        "https://github.com/a/b/issues/1"
    )
    assert got is not None
    assert got["title"].startswith("abc d") and len(got["title"]) == lp.TITLE_MAX
    assert got["title"].endswith("…")


async def test_cache_one_call_per_key_also_for_failures_until_ttl():
    now = [0.0]
    gh = FakeGitHub(status=404)
    p = previews(gh, clock=lambda: now[0])
    for url in ("https://github.com/a/b/pull/1", "https://github.com/A/B/issues/1"):
        assert await p.preview(url) is None
    assert len(gh.urls) == 1
    now[0] = lp.TTL_S + 1
    await p.preview("https://github.com/a/b/pull/1")
    assert len(gh.urls) == 2


async def test_concurrent_requests_share_one_call():
    gh = FakeGitHub(delay=0.05)
    p = previews(gh)
    results = await asyncio.gather(*(p.preview("https://github.com/a/b/pull/1") for _ in range(5)))
    assert len(gh.urls) == 1 and all(r and r["state"] == "open" for r in results)


@pytest.mark.parametrize(
    ("status", "headers"),
    [(403, {}), (429, {}), (200, {"x-ratelimit-remaining": str(lp.RESERVE)})],
)
async def test_low_quota_pauses_the_network(status, headers):
    now = [0.0]
    gh = FakeGitHub(status=status, headers=headers)
    p = previews(gh, clock=lambda: now[0])
    await p.preview("https://github.com/a/b/pull/1")
    assert await p.preview("https://github.com/a/b/pull/2") is None  # en pausa: sin red
    assert len(gh.urls) == 1
    now[0] = lp.PAUSE_DEFAULT_S + 1
    gh.status, gh.reply_headers = 200, {}
    assert await p.preview("https://github.com/a/b/pull/3") is not None
    assert len(gh.urls) == 2


async def test_at_most_four_requests_at_once():
    gh = FakeGitHub(delay=0.02)
    p = previews(gh)
    await asyncio.gather(*(p.preview(f"https://github.com/a/b/pull/{n}") for n in range(1, 13)))
    assert len(gh.urls) == 12 and gh.peak == lp.CONCURRENCY


async def test_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(lp, "MAX_ENTRIES", 2)
    gh = FakeGitHub()
    p = previews(gh)
    for n in (1, 2, 3, 1):
        await p.preview(f"https://github.com/a/b/issues/{n}")
    assert len(gh.urls) == 4  # el 1 salió al entrar el 3


@pytest.mark.parametrize(
    ("location", "followed"),
    [
        ("https://api.github.com/repositories/1097365711/issues/90", True),
        ("https://api.github.com/repositories/1097365711/issues/91", False),
        ("https://api.github.com/repositories/1097365711/issues/90?x=1", False),
        ("https://api.github.com.evil.test/repositories/1/issues/90", False),
        ("http://169.254.169.254/repositories/1/issues/90", False),
        ("", False),
    ],
)
async def test_renamed_repo_is_followed_once_and_nothing_else(location, followed):
    urls: list[str] = []

    async def github(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        if "/repos/" in request.url.path:
            return httpx.Response(301, headers={"location": location})
        body = {"title": "t", "state": "closed", "pull_request": {"merged_at": "2026-12-09T09:43:36Z"}}
        return httpx.Response(200, json=body)

    got = await LinkPreviews(transport=httpx.MockTransport(github)).preview(
        "https://github.com/fogarhome/jota-transcriber/pull/90"
    )
    assert (got is not None and got["state"] == "merged") is followed
    assert len(urls) == (2 if followed else 1)


async def test_a_second_redirect_is_not_followed():
    gh = FakeGitHub(301, headers={"location": "https://api.github.com/repositories/1/issues/90"})
    assert await previews(gh).preview("https://github.com/a/b/pull/90") is None
    assert len(gh.urls) == 2
