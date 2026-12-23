"""Authentication and profile routes.

Everything here except ``GET /auth/me`` is reachable with a cookie session only: API tokens can never
manage credentials, sessions or tokens.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from app.api.cookies import browser_cookie, clear_session_cookie, session_cookie, set_sign_in_cookies
from app.api.deps import (
    ClientAddress,
    Context,
    CurrentPrincipal,
    SignedInPrincipal,
    authenticate_request,
    enforce_csrf,
    enforce_origin,
    limit_failures_by_address,
    limit_registrations_by_address,
    rate_limit_ip,
    rate_limit_user,
    signed_in_with_scope,
)
from app.api.routers.leaderboard import Board
from app.api.state import AppContext
from app.core.errors import AppError
from app.identity.schemas import (
    AccountDeletion,
    AuthState,
    LoginRequest,
    PasswordChange,
    PasswordChangedOut,
    ProfileUpdate,
    RegisterRequest,
    SessionOut,
    SignInState,
    TokenCreate,
    TokenCreated,
    TokenOut,
    UserOut,
)
from app.identity.service import PasswordProof, Principal, SessionGrant
from app.sim.service import Simulator

router = APIRouter(prefix="/auth", tags=["auth"])

#: For every request that checks a password.
_password_limits = [Depends(rate_limit_ip("auth")), Depends(limit_failures_by_address)]


async def _confirmed(ctx: AppContext, principal: Principal, password: str, ip: str) -> PasswordProof:
    return await ctx.identity.confirm_password(principal.user.id, password, session_id=principal.session_id, ip=ip)


def _presented(request: Request, ctx: AppContext) -> dict[str, str]:
    """What the browser says about itself when somebody signs in."""
    return {
        "user_agent": request.headers.get("user-agent", ""),
        "browser_token": request.cookies.get(browser_cookie(ctx.settings), ""),
        "session_token": request.cookies.get(session_cookie(ctx.settings), ""),
    }


def _signed_in(grant: SessionGrant) -> AuthState:
    return AuthState(
        user=UserOut.model_validate(grant.user),
        auth="session",
        csrf_token=grant.session.csrf_token,
        scopes=[],
    )


@router.post(
    "/register",
    response_model=AuthState,
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(rate_limit_ip("auth")),
        Depends(limit_registrations_by_address),
        Depends(enforce_origin),
    ],
)
async def register(
    body: RegisterRequest, request: Request, response: Response, ctx: Context, ip: ClientAddress
) -> AuthState:
    """Create an account (subject to the registration mode) and sign in."""
    grant = await ctx.identity.register(body, ip=ip, **_presented(request, ctx))
    set_sign_in_cookies(response, ctx.settings, grant)
    return _signed_in(grant)


@router.post("/login", response_model=SignInState, dependencies=[*_password_limits, Depends(enforce_origin)])
async def login(
    body: LoginRequest, request: Request, response: Response, ctx: Context, ip: ClientAddress
) -> SignInState:
    """Start a session. The session cookie is set on the response; a session the browser still had ends.

    A wrong password, an unknown name and an account that is locked after failed attempts answer the same
    `401 invalid_credentials`. Only a browser in which the user has signed in before is told about its lock
    (`403 account_locked` with `Retry-After`)."""
    grant = await ctx.identity.login(body.username, body.password, ip=ip, **_presented(request, ctx))
    set_sign_in_cookies(response, ctx.settings, grant)
    return SignInState(**_signed_in(grant).model_dump(), failed_sign_ins=grant.failed_sign_ins)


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
    clear_session_cookie(response, ctx.settings)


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
async def update_me(body: ProfileUpdate, principal: CurrentPrincipal, ctx: Context, ip: ClientAddress) -> UserOut:
    """Change profile fields and preferences. Preference keys are merged; ``null`` removes a key. Another e-mail
    address needs `current_password`."""
    proof = None
    if body.current_password is not None and "email" in body.model_fields_set:
        proof = await _confirmed(ctx, principal, body.current_password, ip)
    return UserOut.model_validate(await ctx.identity.update_profile(principal.user.id, body, proof))


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT, dependencies=_password_limits)
async def delete_me(
    body: AccountDeletion,
    principal: CurrentPrincipal,
    response: Response,
    ctx: Context,
    ip: ClientAddress,
    board: Board,
) -> None:
    """Delete the account and everything it owns. The current password is required."""
    await ctx.identity.delete_account(principal.user.id, body.password, session_id=principal.session_id, ip=ip)
    board.invalidate()
    if isinstance(ctx.simulator, Simulator):
        ctx.simulator.competitions.invalidate()
    await ctx.end_user_work(principal.user.id)
    clear_session_cookie(response, ctx.settings)


@router.post("/password", response_model=PasswordChangedOut, dependencies=_password_limits)
async def change_password(
    body: PasswordChange, principal: SignedInPrincipal, ctx: Context, ip: ClientAddress
) -> PasswordChangedOut:
    """Change the password. Every other session of the user is revoked, and every API token unless `revoke_tokens`
    is false. After a password reset this is the only way on: the new password must differ from the temporary one."""
    changed = await ctx.identity.change_password(
        principal.user.id,
        body.current_password,
        body.new_password,
        keep_session_id=principal.session_id,
        revoke_tokens=body.revoke_tokens,
        ip=ip,
    )
    return PasswordChangedOut.model_validate(changed)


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
        clear_session_cookie(response, ctx.settings)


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
async def create_token(body: TokenCreate, principal: CurrentPrincipal, ctx: Context, ip: ClientAddress) -> TokenCreated:
    """Create a personal API token. The secret is part of this response only. The token ends after 90 days unless
    `expires_in_days` says otherwise; `null` means never."""
    proof = await _confirmed(ctx, principal, body.current_password, ip)
    row, secret = await ctx.identity.create_token(
        principal.user.id, body.name, body.scopes, body.expires_in_days, proof
    )
    return TokenCreated(**TokenOut.model_validate(row).model_dump(), token=secret)


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_token(token_id: int, principal: CurrentPrincipal, ctx: Context) -> None:
    """Revoke a personal API token."""
    await ctx.identity.revoke_token(principal.user.id, token_id)
