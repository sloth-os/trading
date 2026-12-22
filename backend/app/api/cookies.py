"""The two cookies: the session, and the browser in which a user has signed in before.

Over TLS their names begin with ``__Host-``. A browser accepts such a cookie only from this very host, with
``Secure`` and for the whole site, so that a neighbouring subdomain cannot plant one. The plain names are used where
there is no TLS, which the prefix requires. A cookie under the plain name that arrives at a server with TLS is
cleared (:func:`outdated_cookies`) and never accepted.
"""

from __future__ import annotations

from typing import Final

from starlette.responses import Response

from app.core.config import Settings
from app.identity.attempts import KNOWN_BROWSER_TTL
from app.identity.service import SessionGrant

__all__ = ["browser_cookie", "clear_session_cookie", "outdated_cookies", "session_cookie", "set_sign_in_cookies"]

_SESSION: Final = "sq_session"
_BROWSER: Final = "sq_browser"
_HOST_PREFIX: Final = "__Host-"


def session_cookie(settings: Settings) -> str:
    return _name(_SESSION, settings)


def browser_cookie(settings: Settings) -> str:
    return _name(_BROWSER, settings)


def outdated_cookies(settings: Settings) -> tuple[str, ...]:
    """Names the application used before it was served over TLS."""
    return (_SESSION, _BROWSER) if settings.cookies_secure else ()


def set_sign_in_cookies(response: Response, settings: Settings, grant: SessionGrant) -> None:
    for name, value, seconds in (
        (session_cookie(settings), grant.token, settings.session_absolute_ttl_hours * 3600),
        (browser_cookie(settings), grant.browser_token, int(KNOWN_BROWSER_TTL.total_seconds())),
    ):
        response.set_cookie(
            name, value, max_age=seconds, path="/", httponly=True, secure=settings.cookies_secure, samesite="lax"
        )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    """After signing out. The browser stays known."""
    response.delete_cookie(
        session_cookie(settings), path="/", httponly=True, secure=settings.cookies_secure, samesite="lax"
    )


def _name(base: str, settings: Settings) -> str:
    return f"{_HOST_PREFIX}{base}" if settings.cookies_secure else base
