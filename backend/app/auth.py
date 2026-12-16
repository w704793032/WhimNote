import hmac
from typing import Optional

from fastapi import Header, HTTPException, Request

from .config import get_settings


def _extract_token(request: Request, authorization: Optional[str]) -> str:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return (request.query_params.get("access_token") or "").strip()


async def require_token(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> None:
    expected = get_settings().access_token
    provided = _extract_token(request, authorization)
    if not expected or not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="访问口令不正确或未提供")