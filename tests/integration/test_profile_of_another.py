"""El perfil personal que un aparato del hogar (la tele) tiene enlazado a una persona es de ella: un
admin no se lo queda ni se lo pasa a otro, tampoco borrándolo para enlazarlo después (el aparato lo
vuelve a declarar sin enlazar). Solo un dueño o la máquina. Enlazar uno libre sigue siendo de un
admin. Datos y llaves ficticios."""

import json

from sqlmodel import Session

from fogar_gateway.db.models import ClientRecord, DeviceProfileRecord
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.tools import store as tools_store
from tests.integration.test_auth import _add_user

ADMIN = ["conversations:read", "conversations:write", "home:read", "home:control", "home:admin"]


def _device(db_engine, cid, scopes, user_id=None):
    with Session(db_engine) as s:
        s.add(ClientRecord(id=cid, name=cid, key_hash=hash_key(f"llave-falsa-{cid}"),
                           user_id=user_id, scopes=json.dumps(scopes)))
        s.commit()
    return {"authorization": f"Bearer llave-falsa-{cid}"}


def _profile(db_engine, profile_id, user_id):
    with Session(db_engine) as s:
        s.add(DeviceProfileRecord(client_id="tele", profile_id=profile_id, label="x", user_id=user_id))
        s.commit()


def test_an_admin_does_not_take_the_profile_of_another_person(client, db_engine, admin_headers):
    pablo = _add_user(db_engine, "pablo", "admin")
    ana = _add_user(db_engine, "ana", "member")
    dueno = _add_user(db_engine, "dueno", "owner")
    h_pablo = _device(db_engine, "movil-pablo", ADMIN, pablo)
    h_dueno = _device(db_engine, "movil-dueno", ADMIN, dueno)
    _device(db_engine, "tele", ["conversations:read", "tools:provide"])
    _profile(db_engine, "netflix:ana", ana)
    _profile(db_engine, "netflix:libre", None)
    url = "/home/devices/tele/profiles/netflix:ana"

    for r in (client.put(url, json={"user_id": pablo}, headers=h_pablo),
              client.put(url, json={"user_id": None}, headers=h_pablo),
              client.delete(url, headers=h_pablo)):
        assert (r.status_code, r.json()["detail"]) == (403, "owner_only"), r.text
    assert tools_store.profile_for("tele", ana) == "netflix:ana"
    assert tools_store.profile_for("tele", pablo) is None
    # Tampoco retirando la tele: al volver a emparejarla declararía el perfil de Ana libre.
    r = client.delete("/home/devices/tele", headers=h_pablo)
    assert (r.status_code, r.json()["detail"]) == (403, "owner_only"), r.text
    assert tools_store.profile_for("tele", ana) == "netflix:ana"
    # Ni quedándose con su llave: con ella le llegarían las herramientas de las conversaciones de Ana.
    r = client.post("/home/devices/tele/rotate-key", headers=h_pablo)
    assert (r.status_code, r.json()["detail"]) == (403, "owner_only"), r.text

    # Un perfil libre lo enlaza un admin a quien sea, también a sí mismo; y el suyo lo puede soltar.
    assert client.put("/home/devices/tele/profiles/netflix:libre", json={"user_id": pablo},
                      headers=h_pablo).status_code == 204
    assert client.put("/home/devices/tele/profiles/netflix:libre", json={"user_id": None},
                      headers=h_pablo).status_code == 204
    # Un dueño y la máquina sí cambian el de Ana, y un dueño rota la llave de la tele que lo tiene.
    assert client.post("/home/devices/tele/rotate-key", headers=h_dueno).status_code == 200
    assert client.put(url, json={"user_id": None}, headers=h_dueno).status_code == 204
    assert client.put(url, json={"user_id": ana}, headers=admin_headers).status_code == 204
    assert client.delete(url, headers=admin_headers).status_code == 204
