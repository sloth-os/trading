"""The egress guard: address policy, resolution checks, pinned dialling, redirects and response limits."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpcore2
import httpx2
import pytest

from app.core.config import Settings
from app.llm.guard import (
    EgressBlocked,
    EgressPolicy,
    GuardedBackend,
    ResponseRejected,
    ResponseTooLarge,
    build_guarded_client,
    is_public_address,
    pinned_transport,
)
from app.llm.types import LLMError, LLMErrorKind, LLMRequest, Message

from .helpers import Upstream, make_factory, openai_endpoint, text_stream

PUBLIC = "93.184.216.34"


def resolver_for(table: dict[str, Sequence[str]]) -> Any:
    calls: list[tuple[str, int]] = []

    async def resolve(host: str, port: int) -> Sequence[str]:
        calls.append((host, port))
        if host not in table:
            raise OSError(f"unknown host {host}")
        return table[host]

    resolve.calls = calls  # type: ignore[attr-defined]
    return resolve


@pytest.mark.parametrize("address", ["8.8.8.8", "2606:4700:4700::1111", "::ffff:8.8.8.8", PUBLIC])
def test_public_addresses_are_allowed(address: str) -> None:
    assert is_public_address(address)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",  # loopback
        "10.1.2.3",
        "172.16.0.9",
        "192.168.1.1",  # private
        "169.254.169.254",  # link-local (cloud metadata)
        "100.64.0.1",
        "100.100.100.200",  # carrier-grade NAT
        "0.0.0.0",  # unspecified
        "224.0.0.1",  # multicast
        "198.18.0.1",
        "240.0.0.1",
        "255.255.255.255",
        "::1",
        "::",
        "fe80::1%eth0",
        "fc00::1",
        "fd00:ec2::254",
        "::127.0.0.1",  # IPv4-compatible
        "::ffff:0:10.0.0.1",  # IPv4-translated
        "192.88.99.1",  # 6to4 relay
        "fec0::1",  # site-local
        "5f00::1",  # segment routing
        "168.63.129.16",  # cloud host agent
        "ff02::1",
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
        "::ffff:10.0.0.1",
        "64:ff9b::7f00:1",  # NAT64 form of 127.0.0.1
        "2002:7f00:1::",  # 6to4
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",  # Teredo
        "2001:db8::1",
        "not-an-address",
    ],
)
def test_non_public_addresses_are_refused(address: str) -> None:
    assert not is_public_address(address)


@pytest.mark.settings(llm_allowed_private_hosts=["localhost:11434", "Ollama.Internal", "[::1]:8080", "bad:port:x", ""])
def test_policy_from_settings_and_url_checks(settings: Settings) -> None:
    policy = EgressPolicy.from_settings(settings)
    assert policy.is_allowlisted("localhost", 11434) and not policy.is_allowlisted("localhost", 11435)
    assert policy.is_allowlisted("ollama.internal", 80) and policy.is_allowlisted("OLLAMA.internal.", 9999)
    assert policy.is_allowlisted("::1", 8080) and not policy.is_allowlisted("::1", 8081)
    assert policy.http_allowed("localhost", 11434) and not policy.http_allowed("example.test", 80)

    assert policy.check_url(httpx2.URL("https://API.Example.test/v1")) == ("api.example.test", 443)
    assert policy.check_url(httpx2.URL("http://localhost:11434/v1")) == ("localhost", 11434)
    for url in (
        "http://example.test/v1",
        "http://localhost:1234/v1",
        "https://user:pw@example.test/",
        "ftp://example.test/",
    ):
        with pytest.raises(EgressBlocked):
            policy.check_url(httpx2.URL(url))
    assert policy.check_url(httpx2.URL("https://example.test:8443/v1")) == ("example.test", 8443)
    with pytest.raises(EgressBlocked, match="Port 25"):  # no cross-protocol requests to privileged ports
        policy.check_url(httpx2.URL("https://example.test:25/v1"))
    insecure = EgressPolicy(allow_insecure_http=True)
    assert insecure.check_url(httpx2.URL("http://example.test/v1")) == ("example.test", 80)
    with pytest.raises(EgressBlocked):  # http being allowed does not make a private address public
        insecure.check_addresses("example.test", 80, ["10.0.0.5"])


async def test_backend_resolves_once_checks_every_address_and_dials_the_checked_one() -> None:
    dialled: list[tuple[str, int]] = []

    class RecordingBackend(httpcore2.AsyncNetworkBackend):
        async def connect_tcp(self, host: str, port: int, **options: Any) -> httpcore2.AsyncNetworkStream:
            dialled.append((host, port))
            if host == "203.0.113.200":  # documentation range, used here as "first record is down"
                raise httpcore2.ConnectError("refused")
            return httpcore2.AsyncMockStream([])

    resolve = resolver_for(
        {
            "good.example.test": [PUBLIC],
            "mixed.example.test": [PUBLIC, "10.0.0.7"],
            "rebind.example.test": ["127.0.0.1"],
            "2130706433": ["127.0.0.1"],
            "intranet": ["192.168.1.10"],
        }
    )
    policy = EgressPolicy(allowed_hosts=frozenset({("intranet", 8443)}))
    backend = GuardedBackend(policy, resolve, RecordingBackend())

    await backend.connect_tcp("good.example.test", 443)
    assert dialled == [(PUBLIC, 443)]  # the validated literal, not the name
    assert resolve.calls == [("good.example.test", 443)]  # exactly one resolution

    for host in ("mixed.example.test", "rebind.example.test", "2130706433"):
        with pytest.raises(EgressBlocked) as caught:
            await backend.connect_tcp(host, 443)
        assert caught.value.kind is LLMErrorKind.EGRESS_BLOCKED
    assert dialled == [(PUBLIC, 443)]  # nothing was dialled for refused destinations

    await backend.connect_tcp("intranet", 8443)  # allowlisted host:port skips the address policy
    assert dialled[-1] == ("192.168.1.10", 8443)
    with pytest.raises(EgressBlocked):
        await backend.connect_tcp("intranet", 9000)  # same host, other port

    with pytest.raises(httpcore2.ConnectError, match="could not be resolved"):
        await backend.connect_tcp("unknown.example.test", 443)
    with pytest.raises(EgressBlocked):
        await backend.connect_unix_socket("/var/run/docker.sock")


def test_the_pinned_transport_uses_the_guarded_backend() -> None:
    """Pins the one private httpx2 attribute the guard relies on (re-check on every httpx2 upgrade)."""
    transport = pinned_transport(EgressPolicy())
    pool = transport._pool
    assert isinstance(pool, httpcore2.AsyncConnectionPool)
    assert isinstance(pool._network_backend, GuardedBackend)
    client = build_guarded_client(EgressPolicy())
    assert client.follow_redirects is False and client.trust_env is False


async def test_requests_are_checked_before_they_leave(settings: Settings) -> None:
    upstream = Upstream(text_stream("ok"))
    resolve = resolver_for(
        {"llm.example.test": [PUBLIC], "mixed.example.test": [PUBLIC, "169.254.169.254"], "internal.test": ["10.0.0.5"]}
    )
    factory = make_factory(settings, upstream, resolver=resolve)
    request = LLMRequest(messages=[Message.user("hi")])

    result = await factory.client_for(openai_endpoint()).complete(request)
    assert result.text == "ok" and len(upstream.requests) == 1
    assert upstream.headers["accept-encoding"] == "identity"

    for base_url in (
        "https://mixed.example.test/v1",  # one private record among public ones
        "https://internal.test/v1",
        "https://127.0.0.1/v1",
        "https://[::ffff:10.0.0.1]/v1",
        "http://llm.example.test/v1",  # plain http to a public host
    ):
        client = factory.client_for(openai_endpoint(base_url=base_url))
        with pytest.raises(LLMError) as caught:
            await client.complete(request)
        assert caught.value.kind is LLMErrorKind.EGRESS_BLOCKED and not caught.value.retryable
        with pytest.raises(LLMError) as listed:
            await client.list_models()
        assert listed.value.kind is LLMErrorKind.EGRESS_BLOCKED
    assert len(upstream.requests) == 1  # nothing else left the process, and nothing was retried

    with pytest.raises(LLMError) as unresolved:
        await factory.client_for(openai_endpoint(base_url="https://nowhere.example.test/v1")).list_models()
    assert unresolved.value.kind is LLMErrorKind.CONNECTION
    await factory.aclose()


@pytest.mark.settings(llm_allowed_private_hosts=["localhost:11434"])
async def test_allowlisted_private_endpoint_over_http(settings: Settings) -> None:
    upstream = Upstream(text_stream("local"))
    factory = make_factory(settings, upstream, resolver=resolver_for({"localhost": ["127.0.0.1", "::1"]}))
    assert factory.normalize_base_url("openai", "http://localhost:11434") == "http://localhost:11434/v1"
    endpoint = openai_endpoint(base_url="http://localhost:11434/v1", api_key="")
    result = await factory.client_for(endpoint).complete(LLMRequest(messages=[Message.user("hi")]))
    assert result.text == "local"
    assert upstream.headers["authorization"] == "Bearer not-needed"  # keyless local server
    other_port = factory.client_for(openai_endpoint(base_url="http://localhost:11435/v1"))
    with pytest.raises(LLMError) as caught:
        await other_port.complete(LLMRequest(messages=[Message.user("hi")]))
    assert caught.value.kind is LLMErrorKind.EGRESS_BLOCKED
    await factory.aclose()


async def test_redirects_are_not_followed(settings: Settings) -> None:
    redirect = httpx2.Response(307, headers={"location": "http://169.254.169.254/latest/meta-data/"})
    upstream = Upstream(redirect)
    factory = make_factory(settings, upstream, resolver=resolver_for({"llm.example.test": [PUBLIC]}))
    with pytest.raises(LLMError) as caught:
        await factory.client_for(openai_endpoint()).complete(LLMRequest(messages=[Message.user("hi")]))
    assert caught.value.kind is LLMErrorKind.CONFIG and "redirect" in caught.value.message
    assert [request.url.host for request in upstream.requests] == ["llm.example.test"]
    await factory.aclose()


class _Endless(httpx2.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            yield b'data: {"choices": [{"index": 0, "delta": {"content": "' + b"x" * 1024 + b'"}}]}\n\n'


async def test_response_size_cap_and_compressed_responses() -> None:
    policy = EgressPolicy(max_response_bytes=64 * 1024)

    def endless(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=_Endless())

    client = build_guarded_client(policy, transport=httpx2.MockTransport(endless))
    received = 0
    with pytest.raises(ResponseTooLarge) as caught:
        async with client.stream("POST", "https://llm.example.test/v1/chat/completions") as response:
            async for piece in response.aiter_raw():
                received += len(piece)
    assert caught.value.kind is LLMErrorKind.PROTOCOL
    assert received <= policy.max_response_bytes
    await client.aclose()

    big = build_guarded_client(
        policy, transport=httpx2.MockTransport(lambda r: httpx2.Response(200, content=b"x" * 70_000))
    )
    with pytest.raises(ResponseTooLarge):
        await big.get("https://llm.example.test/v1/models")
    await big.aclose()

    gzip = httpx2.MockTransport(
        lambda r: httpx2.Response(200, headers={"content-encoding": "gzip"}, content=b"\x1f\x8b")
    )
    compressed = build_guarded_client(policy, transport=gzip)
    with pytest.raises(ResponseRejected):
        await compressed.get("https://llm.example.test/v1/models")
    await compressed.aclose()


async def test_proxy_deployments_check_the_destination_before_using_the_proxy() -> None:
    resolve = resolver_for({"internal.test": ["10.0.0.5"], "mixed.example.test": [PUBLIC, "192.168.0.2"]})
    client = build_guarded_client(EgressPolicy(), proxy="http://egress-proxy.internal:3128", resolver=resolve)
    for url in (
        "https://internal.test/v1/models",
        "https://mixed.example.test/v1/models",
        "https://127.0.0.1/v1/models",
    ):
        with pytest.raises(EgressBlocked):
            await client.get(url)
    assert resolve.calls == [("internal.test", 443), ("mixed.example.test", 443)]
    await client.aclose()


async def test_an_allowlisted_model_server_is_reached_directly_beside_a_proxy() -> None:
    seen: list[bytes] = []

    def answering(name: bytes) -> Any:
        async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            seen.append(name + b" " + (await reader.readuntil(b"\r\n\r\n")).split(b"\r\n", 1)[0])
            writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\nconnection: close\r\n\r\nok")
            await writer.drain()
            writer.close()

        return serve

    model = await asyncio.start_server(answering(b"model"), "127.0.0.1", 0)
    proxy = await asyncio.start_server(answering(b"proxy"), "127.0.0.1", 0)
    model_port, proxy_port = (server.sockets[0].getsockname()[1] for server in (model, proxy))
    policy = EgressPolicy(allowed_hosts=frozenset({("127.0.0.1", model_port)}), allow_insecure_http=True)
    client = build_guarded_client(
        policy, proxy=f"http://127.0.0.1:{proxy_port}", resolver=resolver_for({"llm.example.test": [PUBLIC]})
    )
    async with model, proxy:
        assert (await client.get(f"http://127.0.0.1:{model_port}/v1/models")).status_code == 200
        assert (await client.get("http://llm.example.test/v1/models")).status_code == 200
        await client.aclose()
    assert seen == [b"model GET /v1/models HTTP/1.1", b"proxy GET http://llm.example.test/v1/models HTTP/1.1"]
