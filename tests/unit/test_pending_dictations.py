"""The dictations waiting for their message (G2 redesigned): `services/pending_dictations.py` —
matching (C-G14..C-G16), expiry and one use (C-G17), bounds and D-V19."""

import pytest

from fogar_gateway.models.schemas import Client
from fogar_gateway.services import pending_dictations as pd
from fogar_gateway.services.scopes import DEFAULT_SCOPES

HOME = "home"


def device(device_id="movil-ana", user="ana", home=HOME) -> Client:
    return Client(
        id=device_id, key_hash="k", is_active=True, scopes=DEFAULT_SCOPES, user_id=user, home_id=home
    )


@pytest.fixture()
def clock():
    now = [1000.0]

    def read() -> float:
        return now[0]

    read.now = now  # type: ignore[attr-defined]
    return read


@pytest.fixture()
def store(clock):
    return pd.PendingDictations(clock)


def test_a_final_waits_for_its_device_and_is_taken_once(store):
    phone = device()
    dictation_id = store.note(phone, "haz un rebase sobre Mine", ["r1"])
    assert dictation_id and len(store) == 1
    got = store.take(phone)
    assert (got.text, got.applied, got.user_id, got.device_id) == (
        "haz un rebase sobre Mine", ("r1",), "ana", "movil-ana",
    )
    assert store.take(phone) is None and store.take(phone, dictation_id) is None  # one use
    assert len(store) == 0 and not store._by_device


def test_without_an_id_only_the_same_device_matches(store):
    store.note(device("movil-ana"), "hola")
    assert store.take(device("portatil-ana")) is None  # another device of the same person
    assert store.take(device("movil-bea", user="bea")) is None
    assert store.take(device("movil-ana")) is not None


def test_a_device_that_changed_hands_does_not_match_the_new_person(store):
    store.note(device("shared", user="ana"), "hola")
    assert store.take(device("shared", user="bea")) is None
    # …and a new final from the new person starts its own dictation, not Ana's joined.
    other = store.note(device("shared", user="bea"), "adios")
    assert store.take(device("shared", user="bea"), other).text == "adios"


def test_an_id_must_be_the_persons_and_unexpired_and_nothing_else_is_tried(store, clock):
    phone, laptop = device("movil-ana"), device("portatil-ana")
    first = store.note(phone, "uno")
    assert store.take(device("movil-bea", user="bea"), first) is None  # another person's id
    assert store.take(device("x", user="ana", home="elsewhere"), first) is None  # another home
    assert store.take(laptop, "nope") is None  # unknown: no fallback to the device's latest
    store.note(laptop, "dos")
    assert store.take(laptop, "nope") is None
    assert store.take(laptop, first).text == "uno"  # the person's other device, with the id
    expired = store.note(phone, "tres")
    clock.now[0] += pd.TTL_S + 1
    assert store.take(phone, expired) is None and store.take(phone) is None and len(store) == 0


def test_the_window_is_ten_minutes_from_the_first_final_joining_never_extends_it(store, clock):
    phone = device()
    store.note(phone, "uno")
    clock.now[0] += pd.TTL_S
    assert store.take(phone) is not None  # the edge still counts
    first = store.note(phone, "uno")
    clock.now[0] += pd.TTL_S - 1
    assert store.note(phone, "dos") == first  # joined just before the TTL ran out
    clock.now[0] += 2  # 10 minutes and 1 second after the first, 2 s after the last
    assert store.take(phone) is None and store.take(phone, first) is None and len(store) == 0
    # A final after the TTL starts a new dictation with only its own text.
    store.note(phone, "viejo")
    clock.now[0] += pd.TTL_S + 1
    second = store.note(phone, "nuevo")
    assert store.take(phone, second).text == "nuevo"


def test_consecutive_finals_of_a_device_are_joined_until_sent_and_keep_their_id(store, clock):
    phone = device()
    first = store.note(phone, "  primera frase ", ["r1", "r2"])
    clock.now[0] += 60
    second = store.note(phone, "segunda frase", ["r2", "r3"])
    assert second == first and len(store) == 1
    clock.now[0] += 60
    got = store.take(phone, first)
    assert got.text == "primera frase segunda frase" and got.applied == ("r1", "r2", "r3")
    assert store.note(phone, "tercera") != first  # a new dictation after the message


def test_a_household_device_or_an_empty_final_leaves_nothing(store):
    assert store.note(device(user=None), "hola") is None
    assert store.note(device(), "   ") is None
    assert len(store) == 0


def test_a_take_over_the_limit_starts_over_with_the_newest_final(store):
    phone = device()
    first = store.note(phone, "ñ" * 1024, ["r1"])  # 2048 bytes: the limit itself fits
    assert store._by_id[first].too_long is False
    assert store.note(phone, "x", ["r2"]) == first  # one more byte: the old text goes
    got = store.take(phone)
    assert (got.text, got.too_long, got.applied) == ("x", False, ("r2",))
    store.note(phone, "y")
    assert store.note(phone, "z") and store.take(phone).text == "y z"  # and joins again


def test_a_single_final_over_the_limit_is_kept_only_as_too_long_until_one_fits(store):
    phone = device()
    first = store.note(phone, "ñ" * 1025, ["r1"])
    assert store._by_id[first].too_long is True and store._by_id[first].text == ""  # gone
    assert store.note(phone, "ñ" * 1025) == first  # still too long
    assert store.note(phone, "corto", ["r2"]) == first  # a later one that fits is not swallowed
    got = store.take(phone)
    assert (got.text, got.too_long, got.applied) == ("corto", False, ("r2",))
    store.note(phone, "ñ" * 1025)
    assert store.take(phone).too_long is True


def test_the_store_is_bounded_and_forgets_the_oldest(store, clock):
    ids = []
    for i in range(pd.MAX_PENDING + 5):
        clock.now[0] += 0.001
        ids.append(store.note(device(f"d{i}", user=f"u{i}"), "x"))
    assert len(store) == pd.MAX_PENDING and len(store._by_device) == pd.MAX_PENDING
    assert store.take(device("d0", user="u0"), ids[0]) is None  # the oldest went first
    assert store.take(device("d4", user="u4"), ids[4]) is None
    assert store.take(device("d5", user="u5"), ids[5]) is not None


def test_ids_are_opaque_random_and_short(store):
    ids = {store.note(device(f"d{i}", user=f"u{i}"), "x") for i in range(50)}
    assert len(ids) == 50 and all(len(i) <= pd.DICTATION_ID_MAX for i in ids)
    assert all(i.replace("-", "").replace("_", "").isalnum() for i in ids)


def test_forget_drops_the_dictations_of_a_device_or_a_person_and_only_those(store):
    store.note(device("movil-ana"), "uno")
    store.note(device("portatil-ana"), "dos")
    store.note(device("movil-bea", user="bea"), "tres")
    store.note(device("tablet-bea", user="bea"), "cuatro")
    store.forget()  # no device and no person: nothing
    assert len(store) == 4
    store.forget(device_id="movil-ana")
    assert store.take(device("movil-ana")) is None and len(store) == 3
    store.forget(user_id="bea")  # all of Bea's, whatever the device
    assert len(store) == 1 and not {d for d in store._by_device if d != "portatil-ana"}
    assert store.take(device("portatil-ana")).text == "dos"


def test_reset_forgets_everything(store):
    store.note(device(), "hola")
    store.reset()
    assert len(store) == 0 and store.take(device()) is None
