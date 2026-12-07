"""
link_routes.py
~~~~~~~~~~~~~~
`GET /links/preview?url=…` (pieza 1 de la UI del chat): la tarjeta de un enlace del chat. Hoy solo
PR e issues de repos públicos de GitHub (`services/link_preview.py`); la misma ruta servirá a Fogar
Desktop.

- Permiso: `conversations:read` (quien lee el chat) y la acción `links.preview` (`read`).
- 200 `{kind: "pr"|"issue", repo, number, title, state: "open"|"draft"|"merged"|"closed"}`.
- 204: sin vista previa. Dominio o forma fuera de la lista (sin salir a la red), repo privado o que
  no existe, límite de GitHub, error o plazo; el cliente pinta el enlace normal sin distinguir.
- 422: falta `url` o pasa de `URL_MAX` caracteres.
"""

from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response

from fogar_gateway.api.deps import Principal, gate, require_scope
from fogar_gateway.services.link_preview import URL_MAX
from fogar_gateway.services.scopes import CONVERSATIONS_READ

router = APIRouter(prefix="/links", tags=["links"])


@router.get("/preview", dependencies=[gate("links.preview")], response_model=None)
async def get_link_preview(
    request: Request,
    url: str = Query(max_length=URL_MAX),
    _: Principal = Depends(require_scope(CONVERSATIONS_READ)),
) -> dict[str, Any] | Response:
    preview = await request.app.state.link_previews.preview(url)
    return Response(status_code=204) if preview is None else preview
