"""gateway_identity.py
~~~~~~~~~~~~~~~~~~~~~
El identificador fijo del gateway (#472). `instance_id` cambia en cada arranque («este
proceso»); `gateway_id` es siempre el mismo («este gateway»): un UUID que crea la migración
50a0e1f00007 y vive en la BD (`gateway_identity`). Home Assistant lo usa de `unique_id`, así que
tras reiniciar no vuelve a ofrecer el gateway, conserva el «Ignorar» y, si cambia la IP, corrige
la URL de la entrada que ya tenía. No es un secreto.
"""

from __future__ import annotations

from sqlalchemy.engine import Engine
from sqlmodel import Session

from fogar_gateway.db.models import GatewayIdentityRecord


def load_gateway_id(engine: Engine) -> str:
    """El `gateway_id` de esta BD; si falta la fila (una BD creada con `create_all`), la crea."""
    with Session(engine) as session:
        row = session.get(GatewayIdentityRecord, 1)
        if row is None:
            row = GatewayIdentityRecord()
            session.add(row)
            session.commit()
            session.refresh(row)
        return row.gateway_id
