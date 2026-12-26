"""Authentication: the master key (admin) or a virtual key (sk-gw-...)."""

import hmac
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request


@dataclass
class Caller:
    is_admin: bool
    key_id: int | None = None
    key_name: str | None = None
    allowed_models: list[str] | None = None
    rpm: int | None = None
    rpd: int | None = None
    default_model: str | None = None  # what "auto" means for this key

    def can_use(self, model: str) -> bool:
        return self.allowed_models is None or model in self.allowed_models


def _token(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-api-key")


def get_caller(request: Request) -> Caller:
    gw = request.app.state.gw
    token = _token(request)
    if not token:
        raise HTTPException(401, "Missing API key. Send 'Authorization: Bearer <key>'.")
    if hmac.compare_digest(token, gw.settings.master_key):
        return Caller(is_admin=True, key_name="master")

    key = gw.db.find_key(token)
    if not key or key["revoked"]:
        raise HTTPException(401, "Invalid or revoked API key.")
    if key["max_budget"] is not None and key["spend"] >= key["max_budget"]:
        raise HTTPException(
            402, f"Budget exceeded for key '{key['name']}': spent ${key['spend']:.4f} of ${key['max_budget']:.4f}."
        )
    return Caller(is_admin=False, key_id=key["id"], key_name=key["name"], allowed_models=key["models"],
                  rpm=key["rpm"], rpd=key["rpd"], default_model=key["default_model"])


def require_admin(caller: Caller = Depends(get_caller)) -> Caller:
    if not caller.is_admin:
        raise HTTPException(403, "This endpoint needs the master key.")
    return caller
