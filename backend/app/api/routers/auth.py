"""Authentication and profile routes.

Everything here except ``GET /auth/me`` is reachable with a cookie session only: API tokens can never
manage credentials, sessions or tokens.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from app.api.deps import (
    SESSION_COOKIE,
    ClientAddress,
    Context,
    CurrentPrincipal,
    SignedInPrincipal,
    authenticate_request,
    enforce_csrf,
    enforce_origin,
    rate_limit_ip,
    rate_limit_user,
    signed_in_with_scope,
)
from app.api.state import AppContext
from app.core.errors import AppError
from app.identity.schemas import (
    AccountDeletion,
    AuthState,
    LoginRequest,
    PasswordChange,
    ProfileUpdate,
    RegisterRequest,
    RevokedSessions,
    SessionOut,
    TokenCreate,
    TokenCreated,
    TokenOut,
    UserOut,
)
from app.identity.service import Principal, SessionGrant

router = APIRouter(prefix="/auth", tags=["auth"])

_auth_limits = [Depends(rate_limit_ip("auth")), Depends(enforce_origin)]


def _set_session_cookie(response: Response, ctx: AppContext, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=ctx.settings.session_absolute_ttl_hours * 3600,
        path="/",
        httponly=True,
        secure=ctx.settings.cookies_secure,
        samesite="lax",
    )


def _clear_session_cookie(response: Response, ctx: AppContext) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, secure=ctx.settings.cookies_secure, samesite="lax")


def _signed_in(grant: SessionGrant) -> AuthState:
    return AuthState(
        user=UserOut.model_validate(grant.user),
        auth="session",
        csrf_token=grant.session.csrf_token,
        scopes=[],
    )


@router.post("/register", response_model=AuthState, status_code=status.HTTP_201_CREATED, dependencies=_auth_limits)
async def register(
    body: RegisterRequest, request: Request, response: Response, ctx: Context, ip: ClientAddress
) -> AuthState:
    """Create an account (subject to the registration mode) and sign in."""
    grant = await ctx.identity.register(body, ip=ip, user_agent=request.headers.get("user-agent", ""))
    _set_session_cookie(response, ctx, grant.token)
    return _signed_in(grant)


@router.post("/login", response_model=AuthState, dependencies=_auth_limits)
async def login(body: LoginRequest, request: Request, response: Response, ctx: Context, ip: ClientAddress) -> AuthState:
    """Start a session. The session cookie is set on the response."""
    grant = await ctx.identity.login(
        body.username, body.password, ip=ip, user_agent=request.headers.get("user-agent", "")
    )
    _set_session_cookie(response, ctx, grant.token)
    return _signed_in(grant)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(enforce_origin)])
async def logout(request: Request, response: Response, ctx: Context) -> None:
    """End the current session. Succeeds (and clears the cookie) even when the session already expired."""
    try:
        principal = await authenticate_request(request, ctx)
    except AppError:
        principal = None
    if principal is not None and principal.session_id is not None:
        enforce_csrf(request, ctx, principal)
        await ctx.identity.logout(principal.user.id, principal.session_id)
    _clear_session_cookie(response, ctx)


@router.get("/me", response_model=AuthState)
async def get_me(principal: Annotated[Principal, signed_in_with_scope("read")]) -> AuthState:
    """The signed-in user, their preferences and the CSRF token of the session."""
    return AuthState(
        user=UserOut.model_validate(principal.user),
        auth=principal.method,
        csrf_token=principal.csrf_token,
        scopes=sorted(principal.scopes) if principal.method == "token" else [],
    )


@router.patch("/me", response_model=UserOut, dependencies=[Depends(rate_limit_user("write"))])
async def update_me(body: ProfileUpdate, principal: CurrentPrincipal, ctx: Context) -> UserOut:
    """Change profile fields and preferences. Preference keys are merged; ``null`` removes a key."""
    return UserOut.model_validate(await ctx.identity.update_profile(principal.user.id, body))


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(rate_limit_ip("auth"))])
async def delete_me(body: AccountDeletion, principal: CurrentPrincipal, response: Response, ctx: Context) -> None:
    """Delete the account and everything it owns. The current password is required."""
    await ctx.identity.delete_account(principal.user.id, body.password)
    ctx.jobs.interrupt_user_jobs(principal.user.id)
    _clear_session_cookie(response, ctx)


@router.post("/password", response_model=RevokedSessions, dependencies=[Depends(rate_limit_ip("auth"))])
async def change_password(body: PasswordChange, principal: SignedInPrincipal, ctx: Context) -> RevokedSessions:
    """Change the password. Every other session of the user is revoked. After a password reset this is the only
    way on: the new password must differ from the temporary one."""
    revoked = await ctx.identity.change_password(
        principal.user.id, body.current_password, body.new_password, keep_session_id=principal.session_id
    )
    return RevokedSessions(revoked=revoked)


@router.get("/sessions", response_model=list[SessionOut])
async def list_sessions(principal: CurrentPrincipal, ctx: Context) -> list[SessionOut]:
    """The user's live sessions, most recently used first."""
    rows = await ctx.identity.list_sessions(principal.user.id)
    return [
        SessionOut(
            id=row.id,
            created_at=row.created_at,
            last_seen_at=row.last_seen_at,
            expires_at=row.expires_at,
            ip=row.ip,
            user_agent=row.user_agent,
            current=row.id == principal.session_id,
        )
        for row in rows
    ]


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_session(session_id: int, principal: CurrentPrincipal, response: Response, ctx: Context) -> None:
    """Revoke one of the user's sessions (revoking the current one signs out)."""
    await ctx.identity.revoke_session(principal.user.id, session_id)
    if session_id == principal.session_id:
        _clear_session_cookie(response, ctx)


@router.get("/tokens", response_model=list[TokenOut])
async def list_tokens(principal: CurrentPrincipal, ctx: Context) -> list[TokenOut]:
    """The user's personal API tokens (never their secrets)."""
    return [TokenOut.model_validate(row) for row in await ctx.identity.list_tokens(principal.user.id)]


@router.post(
    "/tokens",
    response_model=TokenCreated,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def create_token(body: TokenCreate, principal: CurrentPrincipal, ctx: Context) -> TokenCreated:
    """Create a personal API token. The secret is part of this response only."""
    row, secret = await ctx.identity.create_token(principal.user.id, body.name, body.scopes, body.expires_in_days)
    return TokenCreated(**TokenOut.model_validate(row).model_dump(), token=secret)


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_token(token_id: int, principal: CurrentPrincipal, ctx: Context) -> None:
    """Revoke a personal API token."""
    await ctx.identity.revoke_token(principal.user.id, token_id)
