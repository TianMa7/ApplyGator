"""Optional cookie-backed API token authentication endpoints and helpers."""

from __future__ import annotations

import hashlib
import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel

from applygator.api.deps import get_settings
from applygator.core.config import AppSettings, unwrap_secret

SESSION_COOKIE_NAME = "applygator_session"
_SESSION_HMAC_MESSAGE = b"applygator-session-v1"

router = APIRouter(prefix="/auth", tags=["auth"])


class AuthStatusResponse(BaseModel):
    """Current authentication requirement and session status."""

    auth_required: bool
    authenticated: bool


class AuthSessionRequest(BaseModel):
    """Request payload for establishing a cookie-backed API session."""

    token: str


def _derive_session_cookie(token: str) -> str:
    """Derive an HMAC-SHA256 session cookie value so the raw token is never stored in cookies."""
    return hmac.new(token.encode("utf-8"), _SESSION_HMAC_MESSAGE, hashlib.sha256).hexdigest()


def is_request_authenticated(request: Request, configured_token: str | None) -> bool:
    """Return True if auth is disabled or request has a valid Bearer token or session cookie."""
    if not configured_token:
        return True

    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        candidate = auth_header[7:].strip()
        if candidate and hmac.compare_digest(candidate, configured_token):
            return True

    session_cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if session_cookie:
        expected_cookie = _derive_session_cookie(configured_token)
        if hmac.compare_digest(session_cookie, expected_cookie):
            return True

    return False


@router.get("/status", response_model=AuthStatusResponse, operation_id="getAuthStatus")
async def get_auth_status(
    request: Request,
    settings: Annotated[AppSettings, Depends(get_settings)],
) -> AuthStatusResponse:
    """Report whether API token auth is enabled and whether this request is authenticated."""
    configured_token = unwrap_secret(settings.api_token)
    auth_required = bool(configured_token)
    authenticated = is_request_authenticated(request, configured_token)
    return AuthStatusResponse(auth_required=auth_required, authenticated=authenticated)


@router.post("/session", response_model=AuthStatusResponse, operation_id="createAuthSession")
async def create_auth_session(
    payload: AuthSessionRequest,
    request: Request,
    response: Response,
    settings: Annotated[AppSettings, Depends(get_settings)],
) -> AuthStatusResponse:
    """Validate the API token and set an HttpOnly SameSite=Strict session cookie."""
    configured_token = unwrap_secret(settings.api_token)
    if not configured_token:
        return AuthStatusResponse(auth_required=False, authenticated=True)

    if not hmac.compare_digest(payload.token, configured_token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API token",
        )

    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=_derive_session_cookie(configured_token),
        httponly=True,
        samesite="strict",
        path="/api/v1",
        secure=request.url.scheme == "https",
    )
    return AuthStatusResponse(auth_required=True, authenticated=True)


@router.delete("/session", response_model=AuthStatusResponse, operation_id="deleteAuthSession")
async def delete_auth_session(
    request: Request,
    response: Response,
    settings: Annotated[AppSettings, Depends(get_settings)],
) -> AuthStatusResponse:
    """Clear the session cookie and return updated authentication status."""
    configured_token = unwrap_secret(settings.api_token)
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/api/v1",
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
    )
    auth_required = bool(configured_token)
    return AuthStatusResponse(auth_required=auth_required, authenticated=not auth_required)
