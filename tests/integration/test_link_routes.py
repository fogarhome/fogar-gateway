"""`GET /links/preview`: permisos y respuestas, con un GitHub falso."""

import httpx
import pytest

from fogar_gateway.services.link_preview import LinkPreviews
from tests.integration.test_plugin_routes import _device
from tests.unit.test_link_preview import FakeGitHub

PR = "https://github.com/fogarhome/fogar-gateway/pull/516"


@pytest.fixture
def gh(client):
    fake = FakeGitHub(body={"title": "UI", "state": "closed", "pull_request": {"merged_at": "x"}})
    client.app.state.link_previews = LinkPreviews(transport=httpx.MockTransport(fake.handler))
    return fake


@pytest.fixture
def reader(db_engine):
    return _device(db_engine, "lector", ["conversations:read"], None)


def test_without_credentials_is_401(client, gh):
    assert client.get("/links/preview", params={"url": PR}).status_code == 401
    assert gh.urls == []


def test_without_conversations_read_is_403(client, gh, db_engine):
    headers = _device(db_engine, "sin-chat", ["home:read"], None)
    assert client.get("/links/preview", params={"url": PR}, headers=headers).status_code == 403
    assert gh.urls == []


def test_github_pr(client, gh, reader):
    r = client.get("/links/preview", params={"url": PR}, headers=reader)
    assert r.status_code == 200
    assert r.json() == {
        "kind": "pr", "repo": "fogarhome/fogar-gateway", "number": 516, "title": "UI", "state": "merged",
    }


@pytest.mark.parametrize(
    "url", ["https://example.com/x", "http://169.254.169.254/latest", "https://github.com/a/b"]
)
def test_outside_the_list_is_204_without_network(client, gh, reader, url):
    r = client.get("/links/preview", params={"url": url}, headers=reader)
    assert r.status_code == 204 and r.content == b""
    assert gh.urls == []


def test_github_failure_is_204(client, gh, reader):
    gh.status = 404  # repo privado
    assert client.get("/links/preview", params={"url": PR}, headers=reader).status_code == 204


def test_bad_query_is_422(client, gh, reader):
    assert client.get("/links/preview", headers=reader).status_code == 422
    long = PR + "?" + "x" * 3000
    assert client.get("/links/preview", params={"url": long}, headers=reader).status_code == 422
