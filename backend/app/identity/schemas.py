"""Request and response models of the identity routes."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field, StringConstraints, field_validator

from app.api.schemas.common import ApiModel, RequestModel, UtcDateTime
from app.core.clock import utcnow
from app.core.security import PASSWORD_MAX_BYTES

Role = Literal["admin", "user"]
UserStatus = Literal["active", "disabled"]
RegistrationMode = Literal["open", "invite", "closed"]
TokenScope = Literal["read", "trade", "quant", "ai"]

#: Every scope a personal API token can carry. ``read`` is always included.
TOKEN_SCOPES: tuple[str, ...] = ("read", "trade", "quant", "ai")

_USERNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9_.-]{1,30})[a-z0-9]$")
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s.]+(?:\.[^@\s.]+)+$")
_PREFERENCES_MAX_BYTES = 16_384
#: End of a new API token when the request does not name one.
DEFAULT_TOKEN_DAYS = 90


def normalize_username(value: str) -> str:
    """User names are case-insensitive: the canonical form is lower case."""
    return value.strip().lower()


def _check_username(value: str) -> str:
    value = normalize_username(value)
    if not _USERNAME_RE.fullmatch(value):
        raise ValueError(
            "The user name must be 3 to 32 characters: letters, digits, dot, dash or underscore, starting and ending "
            "with a letter or digit."
        )
    return value


def _check_password_bytes(value: str) -> str:
    if len(value.encode("utf-8", "ignore")) > PASSWORD_MAX_BYTES:
        raise ValueError(f"The password must be at most {PASSWORD_MAX_BYTES} bytes long.")
    return value


def _check_email(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip().lower()
    if not value:
        return None
    if len(value) > 254 or not _EMAIL_RE.fullmatch(value):
        raise ValueError("This is not a valid e-mail address.")
    return value


Username = Annotated[str, AfterValidator(_check_username)]
#: A password as typed at sign-in (no minimum length: old passwords must stay usable).
PasswordInput = Annotated[str, StringConstraints(min_length=1), AfterValidator(_check_password_bytes)]
#: A new password. The configured minimum length is enforced by the service.
NewPassword = Annotated[str, StringConstraints(min_length=1), AfterValidator(_check_password_bytes)]
Email = Annotated[str | None, AfterValidator(_check_email)]
DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)]
Locale = Annotated[str, StringConstraints(pattern=r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$")]


# --- requests ---------------------------------------------------------------------------------------


class RegisterRequest(RequestModel):
    username: Username
    password: NewPassword
    display_name: DisplayName = ""
    email: Email = None
    invite_code: Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)] | None = None


class LoginRequest(RequestModel):
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    password: PasswordInput


class ProfileUpdate(RequestModel):
    display_name: DisplayName | None = None
    email: Email = None
    locale: Locale | None = None
    #: Client preferences (theme, layout, defaults). Keys are merged; a ``null`` value removes a key.
    settings: dict[str, Any] | None = None
    current_password: PasswordInput | None = Field(
        default=None, repr=False, description="Needed when `email` changes; ignored otherwise."
    )

    @field_validator("settings")
    @classmethod
    def _bounded(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return value
        try:
            # Strict JSON in valid UTF-8: anything else could be stored but never be sent back.
            document = json.dumps(value, allow_nan=False, ensure_ascii=False).encode("utf-8")
        except (ValueError, RecursionError) as exc:
            raise ValueError("must be plain JSON: finite numbers and valid Unicode text") from exc
        if len(document) > _PREFERENCES_MAX_BYTES:
            raise ValueError("preferences are too large")
        return value


class PasswordChange(RequestModel):
    current_password: PasswordInput
    new_password: NewPassword
    revoke_tokens: bool = Field(default=True, description="End all API tokens of the user as well.")


class PasswordConfirmation(RequestModel):
    """The password of the acting user again, before something that outlasts their session."""

    current_password: PasswordInput = Field(repr=False)


class AccountDeletion(RequestModel):
    password: PasswordInput


class TokenCreate(RequestModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    scopes: list[TokenScope] = Field(default=["read"], max_length=4)
    expires_in_days: Annotated[int, Field(ge=1, le=3650)] | None = Field(
        default=DEFAULT_TOKEN_DAYS,
        description="Days until the token ends. Left out: 90 days. An explicit `null`: it never ends.",
    )
    current_password: PasswordInput = Field(repr=False)


class NotificationsRead(RequestModel):
    #: Notifications to mark as read; omit to mark all of them.
    ids: list[int] | None = Field(default=None, max_length=500)


class AdminUserUpdate(RequestModel):
    role: Role | None = None
    status: UserStatus | None = None
    llm_daily_token_limit: Annotated[int, Field(ge=0, le=1_000_000_000)] | None = Field(
        default=None,
        description="Daily token allowance on shared model providers: `0` means no use at all, `null` the server's "
        "default. Left out: unchanged.",
    )
    current_password: PasswordInput | None = Field(
        default=None, repr=False, description="The administrator's own; needed to give somebody the administrator role."
    )


class InviteCreate(RequestModel):
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""
    expires_in_hours: Annotated[int, Field(ge=1, le=24 * 365)] = 24 * 7
    max_uses: Annotated[int, Field(ge=1, le=500, description="For how many accounts the code is good.")] = 1


class RuntimeSettingsUpdate(RequestModel):
    """Administrator-editable settings. Omitted fields keep their value; ``null``, and the value from the
    server configuration, let the setting follow the server configuration again."""

    registration_mode: RegistrationMode | None = None
    max_accounts_per_user: Annotated[int, Field(ge=1, le=1000)] | None = None
    max_worlds_per_user: Annotated[int, Field(ge=0, le=1000)] | None = None
    max_agents_per_user: Annotated[int, Field(ge=0, le=1000)] | None = None
    max_deployments_per_user: Annotated[int, Field(ge=0, le=1000)] | None = None
    max_strategies_per_user: Annotated[int, Field(ge=1, le=100_000)] | None = None
    max_concurrent_jobs_per_user: Annotated[int, Field(ge=1, le=64)] | None = None
    max_open_orders_per_account: Annotated[int, Field(ge=1, le=10_000)] | None = None
    default_starting_cash: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,12}(?:\.[0-9]{1,2})?$")] | None = None
    #: ``0`` = no limit.
    llm_default_daily_token_limit: Annotated[int, Field(ge=0, le=1_000_000_000)] | None = None
    llm_max_concurrency_per_user: Annotated[int, Field(ge=1, le=32)] | None = None
    demo_llm_enabled: bool | None = None


# --- responses --------------------------------------------------------------------------------------


class UserOut(ApiModel):
    id: int
    username: str
    display_name: str
    email: str | None
    role: Role
    locale: str
    settings: dict[str, Any]
    created_at: UtcDateTime
    last_login_at: UtcDateTime | None
    #: The password is a temporary one: until it is changed every other operation answers
    #: ``403 password_change_required``.
    must_change_password: bool


class AuthState(ApiModel):
    """Who is signed in and how. ``csrf_token`` is present for cookie sessions only."""

    user: UserOut
    auth: Literal["session", "token"]
    csrf_token: str | None
    scopes: list[str]


class SignInState(AuthState):
    failed_sign_ins: int = Field(
        description="Failed attempts to sign in to this account since the last successful one. Told only here."
    )


class SessionOut(ApiModel):
    id: int
    created_at: UtcDateTime
    last_seen_at: UtcDateTime
    expires_at: UtcDateTime
    ip: str
    user_agent: str
    current: bool


class TokenOut(ApiModel):
    id: int
    name: str
    prefix: str
    scopes: list[str]
    created_at: UtcDateTime
    last_used_at: UtcDateTime | None
    expires_at: UtcDateTime | None


class TokenCreated(TokenOut):
    #: The secret. It is shown exactly once and cannot be retrieved later.
    token: str


class NotificationOut(ApiModel):
    id: int
    kind: str
    title: str
    body: str
    ref_type: str
    ref_id: str
    created_at: UtcDateTime
    read_at: UtcDateTime | None


class NotificationsReadResult(ApiModel):
    updated: int
    unread: int


class AdminUserOut(ApiModel):
    id: int
    username: str
    display_name: str
    email: str | None
    role: Role
    status: UserStatus
    #: ``None``: the server's default. ``0``: no use of shared model providers at all.
    llm_daily_token_limit: int | None
    locked_until: UtcDateTime | None
    created_at: UtcDateTime
    last_login_at: UtcDateTime | None
    #: The password was reset and the user has not chosen a new one yet.
    must_change_password: bool
    temporary_password_expires_at: UtcDateTime | None


class PasswordResetOut(ApiModel):
    """A temporary password and what the reset ended."""

    #: The temporary password. It is shown exactly once and cannot be retrieved later.
    temporary_password: str = Field(repr=False)
    expires_at: UtcDateTime
    revoked_sessions: int
    revoked_tokens: int
    closed_streams: int


class InviteOut(ApiModel):
    id: int
    note: str
    #: For how many accounts it is good, and how many were made with it, those deleted since included.
    max_uses: int
    uses: int
    created_at: UtcDateTime
    expires_at: UtcDateTime | None
    revoked_at: UtcDateTime | None
    #: ``active``, ``used``, ``expired`` or ``revoked``.
    state: str


class InviteUseOut(ApiModel):
    """An account that was made with an invitation."""

    user_id: int
    username: str
    display_name: str
    created_at: UtcDateTime


class InviteCreated(InviteOut):
    #: The invitation code. It is shown exactly once.
    code: str


class RuntimeSettingsValues(ApiModel):
    registration_mode: RegistrationMode
    max_accounts_per_user: int
    max_worlds_per_user: int
    max_agents_per_user: int
    max_deployments_per_user: int
    max_strategies_per_user: int
    max_concurrent_jobs_per_user: int
    max_open_orders_per_account: int
    default_starting_cash: str
    llm_default_daily_token_limit: int
    llm_max_concurrency_per_user: int
    demo_llm_enabled: bool


class RuntimeSettingsOut(RuntimeSettingsValues):
    #: Names of the settings an administrator changed from the server configuration.
    overridden: list[str]
    #: What the server configuration says.
    configured: RuntimeSettingsValues


class AuditEntryOut(ApiModel):
    id: int
    ts: UtcDateTime
    #: ``None``: nobody who was signed in, or a user deleted since.
    user_id: int | None
    username: str | None
    action: str
    target_type: str
    target_id: str
    #: The user name when the target is a user, also a deleted one.
    target_name: str | None
    ip: str
    meta: dict[str, Any]


class RevokedSessions(ApiModel):
    revoked: int


class PasswordChangedOut(ApiModel):
    revoked_sessions: int
    revoked_tokens: int


def invite_state(*, uses: int, max_uses: int, expires_at: datetime | None, revoked_at: datetime | None) -> str:
    if revoked_at is not None:
        return "revoked"
    if uses >= max_uses:
        return "used"
    if expires_at is not None and expires_at <= utcnow():
        return "expired"
    return "active"
