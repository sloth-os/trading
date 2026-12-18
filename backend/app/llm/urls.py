"""Base URL handling for user-supplied LLM endpoints.

The two SDKs build request URLs differently (verified against the installed versions):

* ``openai`` appends ``/chat/completions`` to the base URL and adds no implicit ``/v1``;
* ``anthropic`` appends ``/v1/messages`` itself, so a base URL ending in ``/v1`` would double the prefix.

:func:`normalize_base_url` turns whatever a user pastes into the one form each SDK needs and refuses
anything that could smuggle credentials or a different destination into a request.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable
from dataclasses import dataclass

import httpx2

from app.llm.types import PROTOCOL_ANTHROPIC, PROTOCOL_DEMO, PROTOCOL_OPENAI, PROTOCOLS, LLMError, LLMErrorKind

__all__ = [
    "OFFICIAL_ANTHROPIC_HOST",
    "OFFICIAL_OPENAI_HOST",
    "PRESETS",
    "BaseUrlError",
    "ProviderPreset",
    "effective_request_url",
    "host_of",
    "host_port_of",
    "is_official_anthropic",
    "is_official_openai",
    "normalize_base_url",
    "preset_for",
]

OFFICIAL_ANTHROPIC_HOST = "api.anthropic.com"
OFFICIAL_OPENAI_HOST = "api.openai.com"
_MAX_URL_LENGTH = 2048
_DEFAULT_PORTS = {"https": 443, "http": 80}

#: ``(host, port) -> bool``: may this destination be reached over plain http?
HttpAllowed = Callable[[str, int], bool]


class BaseUrlError(LLMError):
    """A base URL that cannot be used. ``code`` is stable and suitable for field-level API errors:
    ``empty``, ``too_long``, ``invalid``, ``scheme``, ``insecure_http``, ``userinfo``, ``query``,
    ``fragment``, ``host``, ``port``, ``protocol``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(LLMErrorKind.CONFIG, message)
        self.code = code


@dataclass(frozen=True, slots=True)
class ProviderPreset:
    """A well-known endpoint offered in the settings page. Preset URLs are used exactly as written."""

    id: str
    name: str
    openai_base_url: str = ""
    anthropic_base_url: str = ""
    #: A private address: usable only when the operator has allowlisted the host.
    operator_allowlisted: bool = False
    #: The URL contains a placeholder the user must replace.
    template: bool = False

    def base_url(self, protocol: str) -> str:
        if protocol == PROTOCOL_OPENAI:
            return self.openai_base_url
        if protocol == PROTOCOL_ANTHROPIC:
            return self.anthropic_base_url
        return ""


PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset("openai", "OpenAI", openai_base_url="https://api.openai.com/v1"),
    ProviderPreset("anthropic", "Anthropic", anthropic_base_url="https://api.anthropic.com"),
    ProviderPreset("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "https://openrouter.ai/api"),
    ProviderPreset("deepseek", "DeepSeek", "https://api.deepseek.com", "https://api.deepseek.com/anthropic"),
    ProviderPreset("gemini", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai"),
    ProviderPreset("xai", "xAI", "https://api.x.ai/v1"),
    ProviderPreset("groq", "Groq", "https://api.groq.com/openai/v1"),
    ProviderPreset("mistral", "Mistral", "https://api.mistral.ai/v1"),
    ProviderPreset("together", "Together AI", "https://api.together.ai/v1"),
    ProviderPreset("fireworks", "Fireworks AI", "https://api.fireworks.ai/inference/v1"),
    ProviderPreset("moonshot", "Moonshot Kimi", "https://api.moonshot.ai/v1", "https://api.moonshot.ai/anthropic"),
    ProviderPreset("zai", "Zhipu / Z.ai", "https://api.z.ai/api/paas/v4", "https://api.z.ai/api/anthropic"),
    ProviderPreset("minimax", "MiniMax", "https://api.minimax.io/v1", "https://api.minimax.io/anthropic"),
    ProviderPreset(
        "qwen",
        "Alibaba Qwen",
        "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "https://dashscope-intl.aliyuncs.com/apps/anthropic",
    ),
    ProviderPreset("siliconflow", "SiliconFlow", "https://api.siliconflow.com/v1"),
    ProviderPreset("volcengine", "Volcengine Ark", "https://ark.cn-beijing.volces.com/api/v3"),
    ProviderPreset("azure", "Azure OpenAI", "https://<resource>.openai.azure.com/openai/v1", template=True),
    ProviderPreset(
        "ollama", "Ollama", "http://localhost:11434/v1", "http://localhost:11434", operator_allowlisted=True
    ),
    ProviderPreset(
        "lmstudio", "LM Studio", "http://localhost:1234/v1", "http://localhost:1234", operator_allowlisted=True
    ),
    ProviderPreset(
        "litellm", "LiteLLM proxy", "http://<host>:4000", "http://<host>:4000", operator_allowlisted=True, template=True
    ),
)

_AS_IS = {
    protocol: frozenset(p.base_url(protocol) for p in PRESETS if p.base_url(protocol) and not p.template)
    for protocol in (PROTOCOL_OPENAI, PROTOCOL_ANTHROPIC)
}


def preset_for(protocol: str, base_url: str) -> ProviderPreset | None:
    """The preset whose URL for ``protocol`` has the same host as ``base_url``."""
    host = host_of(base_url)
    if not host:
        return None
    for preset in PRESETS:
        candidate = preset.base_url(protocol)
        if candidate and not (preset.operator_allowlisted or preset.template) and host_of(candidate) == host:
            return preset
    return None


def _parse(url: str) -> httpx2.URL | None:
    try:
        return httpx2.URL(url)
    except (httpx2.InvalidURL, ValueError, TypeError):
        return None


def host_of(base_url: str) -> str:
    """Lower-case host of a URL (IDNA-encoded), or ``""`` when it cannot be parsed."""
    parsed = _parse(base_url.strip())
    return parsed.raw_host.decode("ascii", "replace").lower().rstrip(".") if parsed is not None else ""


def host_port_of(base_url: str) -> tuple[str, int]:
    """``(host, port)`` with the scheme's default port filled in; ``("", 0)`` when unparseable."""
    parsed = _parse(base_url.strip())
    if parsed is None or not parsed.raw_host:
        return "", 0
    host = parsed.raw_host.decode("ascii", "replace").lower().rstrip(".")
    return host, parsed.port or _DEFAULT_PORTS.get(parsed.scheme, 0)


def is_official_anthropic(base_url: str) -> bool:
    """True only for ``https://api.anthropic.com`` on the default port."""
    parsed = _parse(base_url.strip())
    return parsed is not None and parsed.scheme == "https" and host_port_of(base_url) == (OFFICIAL_ANTHROPIC_HOST, 443)


def is_official_openai(base_url: str) -> bool:
    """True only for ``https://api.openai.com`` on the default port."""
    parsed = _parse(base_url.strip())
    return parsed is not None and parsed.scheme == "https" and host_port_of(base_url) == (OFFICIAL_OPENAI_HOST, 443)


def _strip_suffix(path: str, suffix: str) -> tuple[str, bool]:
    if path.lower().endswith(suffix):
        return path[: -len(suffix)], True
    return path, False


def _format_host(host: str) -> str:
    try:
        return f"[{host}]" if isinstance(ipaddress.ip_address(host), ipaddress.IPv6Address) else host
    except ValueError:
        return host


def normalize_base_url(protocol: str, url: str, *, allow_http: HttpAllowed | None = None) -> str:
    """Normalize a user-supplied base URL for ``protocol``.

    * whitespace trimmed, host lower-cased, trailing slashes removed;
    * ``https`` required; ``http`` only when ``allow_http(host, port)`` says so (the egress policy);
    * credentials, query strings and fragments are rejected;
    * ``openai``: one trailing ``/chat/completions`` is removed and an empty path becomes ``/v1``;
      every other path (``/api/v3``, ``/v1beta/openai`` ...) is preserved;
    * ``anthropic``: one trailing ``/v1/messages``, else one trailing ``/v1``, is removed;
    * a preset URL is returned exactly as written (DeepSeek documents a bare host);
    * ``demo`` has no URL: the result is ``""``.

    Raises :class:`BaseUrlError`.
    """
    if protocol not in PROTOCOLS:
        raise BaseUrlError("protocol", f"Unknown protocol {protocol!r}.")
    if protocol == PROTOCOL_DEMO:
        return ""
    text = url.strip()
    if not text:
        raise BaseUrlError("empty", "Enter the base URL of the endpoint.")
    if len(text) > _MAX_URL_LENGTH:
        raise BaseUrlError("too_long", "The base URL is too long.")
    if any(char.isspace() or ord(char) < 0x20 for char in text):
        raise BaseUrlError("invalid", "The base URL must not contain spaces or control characters.")
    parsed = _parse(text)
    if parsed is None:
        raise BaseUrlError("invalid", "The base URL is not a valid URL.")
    if parsed.scheme not in _DEFAULT_PORTS:
        raise BaseUrlError("scheme", "The base URL must start with https://.")
    if parsed.userinfo:
        raise BaseUrlError("userinfo", "The base URL must not contain a user name or password.")
    if parsed.query:
        raise BaseUrlError("query", "The base URL must not contain a query string.")
    if parsed.fragment:
        raise BaseUrlError("fragment", "The base URL must not contain a fragment.")
    host = parsed.raw_host.decode("ascii", "replace").lower().rstrip(".")
    if not host:
        raise BaseUrlError("host", "The base URL has no host name.")
    explicit_port = parsed.port
    if explicit_port is not None and not 1 <= explicit_port <= 65535:
        raise BaseUrlError("port", "The port of the base URL is out of range.")
    port = explicit_port or _DEFAULT_PORTS[parsed.scheme]
    if parsed.scheme == "http" and not (allow_http is not None and allow_http(host, port)):
        raise BaseUrlError(
            "insecure_http",
            "Plain http is only allowed for endpoints the operator has allowlisted; use https://.",
        )

    path = parsed.path.rstrip("/")
    origin = f"{parsed.scheme}://{_format_host(host)}" + (f":{explicit_port}" if explicit_port is not None else "")
    if origin + path in _AS_IS[protocol]:
        return origin + path
    if protocol == PROTOCOL_OPENAI:
        path, _ = _strip_suffix(path, "/chat/completions")
        path = path.rstrip("/") or "/v1"
    else:
        path, stripped = _strip_suffix(path, "/v1/messages")
        if not stripped:
            path, _ = _strip_suffix(path, "/v1")
        path = path.rstrip("/")
    return origin + path


def effective_request_url(protocol: str, base_url: str) -> str:
    """Where requests for a normalized ``base_url`` actually go (shown in the settings page)."""
    base = base_url.rstrip("/")
    if protocol == PROTOCOL_OPENAI:
        return f"{base}/chat/completions"
    if protocol == PROTOCOL_ANTHROPIC:
        return f"{base}/v1/messages"
    return ""
