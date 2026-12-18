"""HttpFetcher: failure classification, redirects, size cap, headers and pacing on a mock transport."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import httpx2
import pytest

from app.core.config import Settings
from app.marketdata.http import HttpFetcher, looks_like_challenge, parse_retry_after
from app.marketdata.pacing import (
    REASON_BLOCKED,
    REASON_RATE_LIMITED,
    STATE_CLOSED,
    STATE_OPEN,
    CircuitOpenError,
    GroupLimits,
    Pacer,
)
from app.marketdata.providers.base import (
    PRIORITY_BACKFILL,
    BlockedError,
    Fetcher,
    NoDataError,
    RateLimitedError,
    SchemaChangedError,
    UnavailableError,
)
from tests.unit.marketdata.fakes import VirtualTime

GROUP = "api.example.test"
URL = "https://api.example.test/v1/quote"
NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)

Handler = Callable[[httpx2.Request], httpx2.Response]


def make_fetcher(
    handler: Handler, *, max_bytes: int = 1_000_000, **settings: object
) -> tuple[HttpFetcher, VirtualTime]:
    vt = VirtualTime()
    pacer = Pacer({GROUP: GroupLimits(rate=100.0, burst=50)}, monotonic=vt.monotonic, sleep=vt.sleep, clock=lambda: NOW)
    fetcher = HttpFetcher(
        Settings(_env_file=None, **settings),  # type: ignore[arg-type]
        pacer,
        transport=httpx2.MockTransport(handler),
        max_bytes=max_bytes,
        clock=lambda: NOW,
        sleep=vt.sleep,
        retry_delay=(2.0, 2.0),
    )
    return fetcher, vt


async def test_json_and_text_with_headers_and_params() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path.endswith("/text"):
            return httpx2.Response(200, content="价格".encode("gbk"), headers={"content-type": "text/plain"})
        return httpx2.Response(200, json={"ok": True}, headers={"set-cookie": "sid=abc; Path=/"})

    fetcher, _ = make_fetcher(handler, http_user_agent="GenericAgent/1.0")
    assert isinstance(fetcher, Fetcher)
    assert await fetcher.get_json(URL, group=GROUP, params={"symbol": "AAPL", "n": 5}) == {"ok": True}
    assert await fetcher.get_text(URL + "/text", group=GROUP, headers={"User-Agent": "Adapter/2"}, encoding="gbk") == (
        "价格"
    )
    first, second = seen
    assert first.url.params["symbol"] == "AAPL" and first.url.params["n"] == "5"
    assert first.headers["user-agent"] == "GenericAgent/1.0"
    assert second.headers["user-agent"] == "Adapter/2"
    assert "cookie" not in second.headers  # nothing is carried over from earlier responses
    snapshot = fetcher.pacer.snapshot()[0]
    assert (snapshot.group, snapshot.ok_count, snapshot.error_count) == (GROUP, 2, 0)
    await fetcher.aclose()


async def test_rate_limit_opens_the_circuit_with_retry_after() -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(429, headers={"Retry-After": "120"}) if calls == 1 else httpx2.Response(200, json=[1])

    fetcher, vt = make_fetcher(handler)
    with pytest.raises(RateLimitedError) as limited:
        await fetcher.get_json(URL, group=GROUP)
    assert limited.value.retry_after == 120.0
    snapshot = fetcher.pacer.snapshot()[0]
    assert (snapshot.state, snapshot.reason) == (STATE_OPEN, REASON_RATE_LIMITED)

    with pytest.raises(CircuitOpenError) as refused:
        await fetcher.get_json(URL, group=GROUP)
    assert refused.value.retry_after == pytest.approx(120.0)
    assert calls == 1  # nothing was sent while the circuit is open

    vt.advance(121.0)
    assert await fetcher.get_json(URL, group=GROUP) == [1]
    assert fetcher.pacer.snapshot()[0].state == STATE_CLOSED
    await fetcher.aclose()


@pytest.mark.parametrize(
    ("status", "headers", "body"),
    [
        (403, {}, "Forbidden"),
        (451, {}, ""),
        (503, {"content-type": "text/html"}, "<!DOCTYPE html><html><title>Just a moment...</title></html>"),
        (200, {"content-type": "text/html"}, "<html><body><div id='px-captcha'></div></body></html>"),
        (200, {"cf-mitigated": "challenge"}, "{}"),
    ],
)
async def test_blocks_and_challenge_pages(status: int, headers: dict[str, str], body: str) -> None:
    fetcher, _ = make_fetcher(lambda request: httpx2.Response(status, headers=headers, content=body.encode()))
    with pytest.raises(BlockedError):
        await fetcher.get_text(URL, group=GROUP)
    snapshot = fetcher.pacer.snapshot()[0]
    assert (snapshot.state, snapshot.reason) == (STATE_OPEN, REASON_BLOCKED)
    await fetcher.aclose()


async def test_server_errors_timeouts_and_connection_errors_are_unavailable() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/timeout"):
            raise httpx2.ReadTimeout("slow", request=request)
        if request.url.path.endswith("/reset"):
            raise httpx2.ConnectError("reset", request=request)
        return httpx2.Response(502)

    fetcher, _ = make_fetcher(handler)
    for suffix in ("", "/timeout", "/reset"):
        with pytest.raises(UnavailableError) as failure:
            await fetcher.get_text(URL + suffix, group=GROUP, params={"apikey": "sk-very-secret-value-123456"})
        assert "sk-very-secret" not in str(failure.value)
        assert "api.example.test/v1/quote" in str(failure.value)
    snapshot = fetcher.pacer.snapshot()[0]
    assert (snapshot.error_count, snapshot.consecutive_failures) == (3, 3)
    await fetcher.aclose()


async def test_background_requests_retry_once_after_a_pause() -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(500) if calls == 1 else httpx2.Response(200, text="ok")

    fetcher, vt = make_fetcher(handler)
    assert await fetcher.get_text(URL, group=GROUP, priority=PRIORITY_BACKFILL) == "ok"
    assert calls == 2
    assert vt.now == pytest.approx(2.0)
    await fetcher.aclose()


async def test_missing_resources_do_not_penalize_the_host() -> None:
    fetcher, _ = make_fetcher(lambda request: httpx2.Response(404, text="no such symbol"))
    with pytest.raises(NoDataError):
        await fetcher.get_json(URL, group=GROUP)
    snapshot = fetcher.pacer.snapshot()[0]
    assert (snapshot.ok_count, snapshot.error_count, snapshot.state) == (1, 0, STATE_CLOSED)
    await fetcher.aclose()


async def test_non_json_body_is_a_schema_change() -> None:
    fetcher, _ = make_fetcher(lambda request: httpx2.Response(200, text="<html><body>maintenance</body></html>"))
    with pytest.raises(SchemaChangedError):
        await fetcher.get_json(URL, group=GROUP)
    assert fetcher.pacer.snapshot()[0].error_count == 1
    await fetcher.aclose()


async def test_redirects_stay_on_the_host_and_are_limited() -> None:
    hops: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        hops.append(str(request.url))
        path = request.url.path
        if path == "/a":
            return httpx2.Response(302, headers={"location": "/b"})
        if path == "/b":
            return httpx2.Response(301, headers={"location": "https://api.example.test/c"})
        if path == "/c":
            return httpx2.Response(200, text="done")
        if path == "/away":
            return httpx2.Response(302, headers={"location": "https://other.example.test/c"})
        return httpx2.Response(302, headers={"location": path + "x"})

    fetcher, _ = make_fetcher(handler)
    assert await fetcher.get_text("https://api.example.test/a", group=GROUP) == "done"
    assert len(hops) == 3

    with pytest.raises(UnavailableError, match="another host"):
        await fetcher.get_text("https://api.example.test/away", group=GROUP)
    assert not any("other.example.test" in hop for hop in hops)

    hops.clear()
    with pytest.raises(UnavailableError, match="too many redirects"):
        await fetcher.get_text("https://api.example.test/loop", group=GROUP)
    assert len(hops) == 3
    await fetcher.aclose()


async def test_response_size_cap() -> None:
    fetcher, _ = make_fetcher(lambda request: httpx2.Response(200, content=b"x" * 5000), max_bytes=1000)
    with pytest.raises(UnavailableError, match="larger than"):
        await fetcher.get_text(URL, group=GROUP)
    await fetcher.aclose()


async def test_fetcher_is_usable_again_after_close() -> None:
    fetcher, _ = make_fetcher(lambda request: httpx2.Response(200, text="ok"))
    assert await fetcher.get_text(URL, group=GROUP) == "ok"
    await fetcher.aclose()
    await fetcher.aclose()
    assert await fetcher.get_text(URL, group=GROUP) == "ok"
    await fetcher.aclose()


def test_retry_after_parsing() -> None:
    assert parse_retry_after("30", NOW) == 30.0
    assert parse_retry_after("Fri, 18 Dec 2026 15:02:00 GMT", NOW) == 120.0
    assert parse_retry_after("Fri, 18 Dec 2026 14:00:00 GMT", NOW) == 0.0
    assert parse_retry_after("soon", NOW) is None
    assert parse_retry_after(None, NOW) is None


def test_challenge_detection_ignores_ordinary_content() -> None:
    assert not looks_like_challenge({}, '{"data": "just a moment..."}')
    assert not looks_like_challenge({"content-type": "text/html"}, "<html><body>Quotes</body></html>")
    assert looks_like_challenge({}, "\n <html><script src='/cdn-cgi/challenge-platform/x.js'></script></html>")
