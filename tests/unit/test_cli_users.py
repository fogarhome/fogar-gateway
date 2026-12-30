"""`fogar-gw users` (M20): las personas del hogar por /home/users."""

import pytest
from click.testing import CliRunner

from fogar_gateway.cli import users
from fogar_gateway.cli.app import cli
from tests.fakes.cli_api import FakeApi

SITO = {"id": "u-sito", "username": "sito", "display_name": "Sito", "role": "owner",
        "is_active": True, "effective_agent": "main", "agent_shared": True}
ANA = {**SITO, "id": "u-ana", "username": "ana", "display_name": "Ana", "role": "member"}
LIST = {("GET", "/home/users"): [SITO, ANA]}


def run(*args, input=None):
    return CliRunner().invoke(cli, list(args), input=input)


@pytest.fixture()
def no_tty(monkeypatch):
    monkeypatch.setattr(users, "_stdin_isatty", lambda: False)


def test_list_shows_roles_and_the_shared_agent_warning(use_api):
    use_api(FakeApi(LIST))
    r = run("users", "list")
    assert r.exit_code == 0, r.output
    assert "dueño" in r.output and "miembro" in r.output and "main *" in r.output
    assert "memoria es común" in r.output


def test_add_reads_the_password_from_stdin_never_from_an_argument(use_api, no_tty):
    fake = use_api(FakeApi({("POST", "/home/users"): {**ANA, "role": "admin"}}))
    r = run("users", "add", "Ana", "--role", "admin", "--agent", "ana", "--allow-agent", "ana",
            "--allow-agent", "casa", input="contraseña larga\n")
    assert r.exit_code == 0, r.output
    assert fake.calls == [("POST", "/home/users", {
        "username": "Ana", "display_name": "Ana", "role": "admin", "password": "contraseña larga",
        "agent": "ana", "allowed_agents": ["ana", "casa"]})]
    assert "contraseña larga" not in r.output


def test_add_without_a_password_is_an_error(use_api, no_tty):
    use_api(FakeApi({}))
    assert run("users", "add", "ana", input="").exit_code == 2


def test_add_makes_you_choose_the_agents(use_api, no_tty):
    fake = use_api(FakeApi({("POST", "/home/users"): ANA}))
    r = run("users", "add", "ana", input="contraseña larga\n")
    assert r.exit_code == 2 and "--all-agents" in r.output and fake.calls == []
    both = run("users", "add", "ana", "--all-agents", "--allow-agent", "a", input="contraseña larga\n")
    assert run("users", "add", "ana", "--own-agent", "--all-agents").exit_code == 2
    assert both.exit_code == 2 and fake.calls == []
    for extra in (["--all-agents"], ["--role", "owner"]):  # un dueño los tiene todos
        assert run("users", "add", "ana", *extra, input="contraseña larga\n").exit_code == 0
        assert fake.calls[-1][2]["allowed_agents"] is None


def test_add_with_an_agent_of_their_own(use_api, no_tty):
    fake = use_api(FakeApi({("POST", "/home/users"): ANA}))
    for extra, own in (([], {}), (["--agent", "casa-ana"], {"id": "casa-ana"})):
        assert run("users", "add", "ana", "--own-agent", *extra, input="contraseña larga\n").exit_code == 0
        body = fake.calls[-1][2]
        assert body["own_agent"] == own and not {"agent", "allowed_agents"} & set(body)


def test_edit_the_agents(use_api):
    fake = use_api(FakeApi({**LIST, ("PATCH", "/home/users/u-ana"): ANA}))
    assert run("users", "edit", "ana", "--agent", "a", "--allow-agent", "a").exit_code == 0
    assert ("PATCH", "/home/users/u-ana", {"agent": "a", "allowed_agents": ["a"]}) in fake.calls
    assert run("users", "edit", "ana", "--all-agents").exit_code == 0
    assert ("PATCH", "/home/users/u-ana", {"allowed_agents": None}) in fake.calls


def test_reset_password_finds_by_username(use_api, no_tty):
    fake = use_api(FakeApi({**LIST, ("PUT", "/home/users/u-sito/password"): None}))
    r = run("users", "reset-password", "SITO", input="nueva contraseña\n")
    assert r.exit_code == 0, r.output
    assert ("PUT", "/home/users/u-sito/password", {"password": "nueva contraseña"}) in fake.calls


def test_edit_common_agent_sends_null(use_api):
    fake = use_api(FakeApi({**LIST, ("PATCH", "/home/users/u-ana"): ANA}))
    r = run("users", "edit", "ana", "--common-agent")
    assert r.exit_code == 0, r.output
    assert ("PATCH", "/home/users/u-ana", {"agent": None}) in fake.calls
    assert run("users", "edit", "ana").exit_code == 2  # nada que cambiar


def test_remove_asks_first_and_unknown_user_fails(use_api):
    fake = use_api(FakeApi({**LIST, ("DELETE", "/home/users/u-ana"): None}))
    r = run("--yes", "users", "remove", "ana")
    assert r.exit_code == 0, r.output
    assert ("DELETE", "/home/users/u-ana", None) in fake.calls
    assert run("users", "remove", "nadie").exit_code == 1


def test_someone_leaving_is_listed_with_their_date_and_comes_back(use_api):
    gone = {**ANA, "is_active": False, "purge_at": "2027-01-29T10:00:00Z"}
    fake = use_api(FakeApi({("GET", "/home/users"): [SITO, gone], ("POST", "/home/users/u-ana/recover"): ANA}))
    assert "2027-01-29" in run("users", "list").output.replace("\n", "")
    assert run("users", "recover", "ana").exit_code == 0
    assert ("POST", "/home/users/u-ana/recover", None) in fake.calls


def test_stable_codes_are_explained(use_api):
    from fogar_gateway.cli import api

    assert "último dueño" in api.CODES["last_owner"]
