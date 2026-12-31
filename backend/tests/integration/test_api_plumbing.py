"""Error envelopes, security headers, limits, client address resolution, static files, OpenAPI."""

from __future__ import annotations

import importlib.util
import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest
from fastapi import FastAPI
from starlette.requests import Request

from app.api.deps import client_address, decode_cursor, encode_cursor
from app.api.middleware import DEFAULT_MAX_BODY_BYTES
from app.core.config import Settings
from app.core.errors import AppError, Conflict
from app.main import create_app
from tests.conftest import API, BASE_URL, ApiClient


async def test_error_envelopes(app: FastAPI, client: ApiClient, caplog: pytest.LogCaptureFixture) -> None:
    async def conflict() -> None:
        raise Conflict("The world is busy.", code="world_busy", details={"world_id": 3})

    async def boom() -> None:
        raise RuntimeError("database password is hunter2")

    app.add_api_route(f"{API}/_conflict", conflict, methods=["GET"])
    app.add_api_route(f"{API}/_boom", boom, methods=["GET"])

    domain = await client.get(f"{API}/_conflict")
    assert domain.status_code == 409
    assert domain.json() == {
        "error": {"code": "world_busy", "message": "The world is busy.", "details": {"world_id": 3}}
    }

    missing = await client.get(f"{API}/no/such/route")
    assert missing.status_code == 404
    assert missing.json() == {"error": {"code": "not_found", "message": "Not found."}}
    wrong_method = await client.put(f"{API}/health")
    assert wrong_method.status_code == 405 and wrong_method.json()["error"]["code"] == "method_not_allowed"

    invalid = await client.post(
        f"{API}/auth/register", json={"username": "x", "password": "p4ssw0rd-secret", "role": "admin"}
    )
    assert invalid.status_code == 422
    error = invalid.json()["error"]
    assert error["code"] == "validation_failed"
    fields = {item["field"]: item for item in error["details"]["fields"]}
    assert set(fields) == {"body.username", "body.role"}
    assert fields["body.role"]["type"] == "extra_forbidden"
    assert set(fields["body.username"]) == {"field", "message", "type"}
    assert "p4ssw0rd-secret" not in invalid.text  # rejected input is never echoed
    malformed = await client.post(
        f"{API}/auth/login", content=b"{not json", headers={"Content-Type": "application/json"}
    )
    assert malformed.status_code == 422 and malformed.json()["error"]["code"] == "validation_failed"

    with caplog.at_level("ERROR", logger="app.api.request"):
        crashed = await client.get(f"{API}/_boom", headers={"X-Request-ID": "trace-1234-abcd"})
    assert crashed.status_code == 500
    assert crashed.json() == {
        "error": {
            "code": "internal_error",
            "message": "Something went wrong on the server.",
            "details": {"request_id": "trace-1234-abcd"},
        }
    }
    assert "hunter2" not in crashed.text and "RuntimeError" not in crashed.text
    assert crashed.headers["x-request-id"] == "trace-1234-abcd"
    assert crashed.headers["x-content-type-options"] == "nosniff"
    assert any("trace-1234-abcd" in record.getMessage() for record in caplog.records)


async def test_security_headers_and_request_ids(client: ApiClient) -> None:
    response = await client.get(f"{API}/meta", headers={"X-Request-ID": "bad id\twith spaces"})

    headers = response.headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["cache-control"] == "no-store"
    assert "strict-transport-security" not in headers  # only when served over TLS
    policy = dict(part.strip().split(" ", 1) for part in headers["content-security-policy"].split(";"))
    assert policy["default-src"] == "'self'"
    assert policy["script-src"] == "'self'"  # no inline or third-party scripts
    assert policy["frame-ancestors"] == "'none'" and policy["object-src"] == "'none'"
    assert policy["connect-src"] == "'self'"
    assert policy["base-uri"] == "'none'"  # injected markup cannot redirect the relative addresses of the page
    assert headers["cross-origin-resource-policy"] == "same-origin"
    request_id = headers["x-request-id"]
    assert request_id != "bad id\twith spaces" and len(request_id) == 16
    assert (await client.get(f"{API}/meta")).headers["x-request-id"] != request_id


async def test_meta_and_health_are_public(client: ApiClient) -> None:
    health = await client.get(f"{API}/health")
    meta = await client.get(f"{API}/meta")

    assert health.status_code == 200
    assert health.json()["status"] == "ok" and health.json()["database"] == "ok" and health.json()["time"].endswith("Z")
    body = meta.json()
    assert body["name"] == "SlothQuant" and body["registration_mode"] == "open"
    assert body["data_mode"] == "synthetic"
    assert body["features"]["demo_llm"] is True
    assert body["token_scopes"] == ["read", "trade", "quant", "ai"]
    assert any("simulated money" in text for text in body["disclaimers"])


async def test_oversized_bodies_are_rejected(client: ApiClient) -> None:
    padding = "x" * (DEFAULT_MAX_BODY_BYTES + 1)

    declared = await client.post(f"{API}/auth/login", json={"username": "a", "password": padding})

    async def chunks() -> AsyncIterator[bytes]:
        yield b'{"username": "a", "password": "'
        for _ in range(DEFAULT_MAX_BODY_BYTES // 65536 + 1):
            yield b"x" * 65536
        yield b'"}'

    streamed = await client.post(f"{API}/auth/login", content=chunks(), headers={"Content-Type": "application/json"})

    for response in (declared, streamed):
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "payload_too_large"


def _request(peer: str, forwarded: str | None = None) -> Request:
    headers = [] if forwarded is None else [(b"x-forwarded-for", forwarded.encode())]
    return Request({"type": "http", "method": "GET", "path": "/", "headers": headers, "client": (peer, 5000)})


def test_forwarded_addresses_are_honoured_only_from_trusted_proxies() -> None:
    direct = Settings(_env_file=None, env="test")
    proxied = Settings(_env_file=None, env="test", trusted_proxies=["10.0.0.0/8", "192.168.1.5"])

    assert client_address(_request("198.51.100.7", "1.2.3.4"), direct) == "198.51.100.7"
    assert client_address(_request("198.51.100.7", "1.2.3.4"), proxied) == "198.51.100.7"  # untrusted peer
    assert client_address(_request("10.1.2.3", "203.0.113.9"), proxied) == "203.0.113.9"
    # The client-supplied left part is ignored: the first untrusted hop from the right wins.
    assert client_address(_request("192.168.1.5", "6.6.6.6, 203.0.113.9, 10.0.0.2"), proxied) == "203.0.113.9"
    assert client_address(_request("10.1.2.3", "garbage"), proxied) == "10.1.2.3"
    assert client_address(_request("10.1.2.3"), proxied) == "10.1.2.3"

    # A proxy that appends its hop as a second header line: the client's own line must not win.
    lines = [(b"x-forwarded-for", b"6.6.6.6"), (b"x-forwarded-for", b"203.0.113.9")]
    spoofed = Request({"type": "http", "method": "GET", "path": "/", "headers": lines, "client": ("10.1.2.3", 5000)})
    assert client_address(spoofed, proxied) == "203.0.113.9"
    # On a dual-stack socket an IPv4 proxy has an IPv4-mapped address.
    assert client_address(_request("::ffff:10.1.2.3", "203.0.113.9"), proxied) == "203.0.113.9"
    for entry in ("::ffff:10.1.2.3", "::ffff:10.0.0.0/104"):  # and may be configured in that form
        mapped = Settings(_env_file=None, env="test", trusted_proxies=[entry])
        assert client_address(_request("::ffff:10.1.2.3", "203.0.113.9"), mapped) == "203.0.113.9"
        assert client_address(_request("10.1.2.3", "203.0.113.9"), mapped) == "203.0.113.9"


async def test_one_ipv6_network_shares_the_sign_in_limit(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    """A subscriber can take a new address of its /64 for every request."""
    # The clock stands still: on a busy machine the limit would refill during the test.
    monkeypatch.setattr("app.core.ratelimit.time", SimpleNamespace(monotonic=lambda: 0.0))
    statuses = []
    for n in range(40):
        transport = httpx2.ASGITransport(app=app, client=(f"2001:db8:1:2::{n:x}", 5000))
        async with httpx2.AsyncClient(transport=transport, base_url=BASE_URL) as http:
            answer = await http.post(f"{API}/auth/login", json={"username": "nobody", "password": "guess"})
            statuses.append(answer.status_code)
    assert statuses.count(429) == 10
    transport = httpx2.ASGITransport(app=app, client=("2001:db8:1:3::1", 5000))
    async with httpx2.AsyncClient(transport=transport, base_url=BASE_URL) as http:
        other_network = await http.post(f"{API}/auth/login", json={"username": "nobody", "password": "guess"})
    assert other_network.status_code == 401


def test_cursors_are_opaque_and_validated() -> None:
    cursor = encode_cursor({"id": 41, "ts": "2026-01-02T00:00:00Z"})

    assert "41" not in cursor and "=" not in cursor
    assert decode_cursor(cursor) == {"id": 41, "ts": "2026-01-02T00:00:00Z"}
    assert decode_cursor(encode_cursor(7)) == 7
    for bad in ("%%%", "not-base64-json", ""):
        with pytest.raises(AppError) as invalid:
            decode_cursor(bad)
        assert invalid.value.code == "invalid_cursor" and invalid.value.status_code == 400


async def test_static_client_is_served_with_fallback_but_never_for_api_paths(
    settings: Settings, tmp_path: Path
) -> None:
    static = tmp_path / "web"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><title>SlothQuant</title>", encoding="utf-8")
    (static / "assets" / "app-abc123.js").write_text("console.log('app')", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside the static directory", encoding="utf-8")
    application = create_app(settings.model_copy(update={"static_dir": str(static)}))

    async with (
        application.router.lifespan_context(application),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=application), base_url=BASE_URL) as http,
    ):
        index = await http.get("/")
        deep_link = await http.get("/portfolio/accounts/3")
        asset = await http.get("/assets/app-abc123.js")
        as_page = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
        symbol_page = await http.get("/markets/BRK.B", headers=as_page)
        missing = [
            await http.get("/assets/gone.js"),
            await http.get("/assets/gone.js", headers=as_page),
            await http.get("/assets/gone"),
            await http.get("/favicon.ico", headers={"Accept": "image/avif,image/webp,*/*;q=0.8"}),
            await http.get("/robots.txt"),
        ]
        traversal = await http.get("/..%2Fsecret.txt")
        api_unknown = await http.get("/api/v1/unknown")
        api_root = await http.get("/api")
        health = await http.get(f"{API}/health")

    assert index.status_code == deep_link.status_code == 200
    assert "SlothQuant" in index.text and deep_link.text == index.text
    assert symbol_page.status_code == 200 and symbol_page.text == index.text
    assert index.headers["content-type"].startswith("text/html")
    assert index.headers["cache-control"] == "no-cache"
    assert "script-src 'self'" in index.headers["content-security-policy"]
    assert asset.status_code == 200 and "immutable" in asset.headers["cache-control"]
    assert [answer.status_code for answer in missing] == [404] * len(missing)
    assert traversal.status_code == 404 and "outside" not in traversal.text
    for response in (api_unknown, api_root):
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"
    assert health.status_code == 200


async def test_openapi_document_is_stable_and_docs_can_be_switched_off(settings: Settings) -> None:
    application = create_app(settings.model_copy(update={"docs_enabled": False}))
    document = application.openapi()

    operations = [
        operation
        for path in document["paths"].values()
        for method, operation in path.items()
        if method in {"get", "post", "put", "patch", "delete"}
    ]
    ids = [operation["operationId"] for operation in operations]
    assert len(ids) == len(set(ids))
    assert {"register", "login", "get_me", "list_jobs", "event_stream", "get_stats"} <= set(ids)
    assert all(path.startswith("/api/v1/") for path in document["paths"])
    assert all("4XX" in operation["responses"] for operation in operations)
    assert "ErrorEnvelope" in document["components"]["schemas"]

    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=application), base_url=BASE_URL) as http:
        assert (await http.get(f"{API}/docs")).status_code == 404
        assert (await http.get(f"{API}/openapi.json")).status_code == 200
    with_docs = create_app(settings)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=with_docs), base_url=BASE_URL) as http:
        docs = await http.get(f"{API}/docs")
    assert docs.status_code == 200 and "cdn.jsdelivr.net" in docs.headers["content-security-policy"]


def test_export_script_renders_the_document_without_starting_the_app() -> None:
    script = Path(__file__).resolve().parents[2] / "scripts" / "export_openapi.py"
    spec = importlib.util.spec_from_file_location("export_openapi", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    first, second = module.render(), module.render()

    assert first == second and first.endswith("\n")
    assert "/api/v1/auth/login" in json.loads(first)["paths"]
