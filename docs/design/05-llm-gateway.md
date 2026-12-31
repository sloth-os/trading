# LLM Gateway

Every AI feature talks to a model through one provider-neutral layer. Users bring their own endpoint — any
**OpenAI-compatible Chat Completions** API or any **Claude-compatible Anthropic Messages** API — as
`protocol + base URL + API key + model`. A built-in **demo** provider needs no key and no network. The evidence
behind the rules below is in `docs/research/04-llm-api-compatibility.md` (SDK behaviour verified against the
installed SDKs on 2026-12-10; no authenticated vendor call was made, see §9).

## 1. Layering

```text
features (app.ai: strategy builder, analyst, copilot, agents)
   │  EndpointConfig + LLMRequest → LLMResult / StreamEvent            (app/llm/types.py)
app.ai.providers   endpoint rows, key encryption, resolution order, quotas, usage ledger   (database)
app.llm            wire layer: no database, no user concept
   ├─ openai_chat.py        official `openai` SDK      POST {base}/chat/completions
   ├─ anthropic_messages.py official `anthropic` SDK   POST {base}/v1/messages
   ├─ demo.py               deterministic scripted provider
   ├─ structured.py · toolloop.py · conntest.py        flows built on the clients
   └─ guard.py · urls.py · capabilities.py · accumulators.py · parsing.py · schema.py · errors.py · retry.py
```

Feature code never imports an SDK. The SDKs are used strictly as wire clients with every hidden default
overridden: `max_retries=0`, explicit timeouts, explicit `api_key` and `base_url`, a shared guarded HTTP client,
no environment configuration (`OPENAI_*` / `ANTHROPIC_*` variables are removed from the process at start-up so
that operator-side settings can never leak into requests to user-chosen hosts).

## 2. Provider resolution

1. the provider named by the feature call (thread, agent or request), if the user may use it and it is enabled;
2. the user's own provider that is marked as the default (`is_default`; the first one a user adds is);
3. a **shared system provider** configured by an administrator: the default one, else the oldest (usable, never readable, by
   every user and metered against a daily token allowance: every answer counts at once, and turns of one user that run at the same time
   draw on the same rest, so that at most the requests under way go beyond it);
4. the demo provider, when enabled (`SQ_DEMO_LLM_ENABLED`);
5. otherwise `409 no_llm_provider`.

What a person writes goes to no endpoint that the page did not name:

* There is one rule for both sides. `ProviderService.resolve` applies it on the server and `features/providers/answering.ts` in the web
  client, which names the provider before anything is sent. Both are tested with the same table of cases, `answering.cases.json`.
* An own provider that is not the default answers only where it is named.
* A stored choice (of a thread or an agent) whose provider is disabled or gone counts as not made, and the page says who answers
  instead. A trial begins with the provider that would answer a run of its agent and stays with it. A provider that a request itself
  names is never replaced: `404 provider_not_found`.
* `POST /chat/threads/{id}/messages`, `/agents/{id}/run` and `/agents/{id}/trials` take `expected_provider_id`, the provider the page named.
  When another one would answer by then, they send nothing and answer `409 provider_changed`; a run that has begun checks it again before
  its first request. An analysis keeps the provider it was requested with and fails when that one is gone.

A provider row stores the protocol, the normalized base URL, the encrypted key, a default model, optional
per-provider parameters (output limit, effort, temperature) and capability flags.

## 3. Neutral model

* **Messages** are `user`, `assistant` and `tool` turns made of parts: text, reasoning (display only), tool call,
  tool result. The system prompt travels separately.
* **Two representations per assistant turn.** Normalized parts drive the application and the UI. The
  provider-native payload is stored next to them and replayed **verbatim** to the endpoint and model that
  produced it; for any other endpoint the turn is rebuilt from text and tool calls. This satisfies Claude's
  preserved thinking blocks, "pass the reasoning back or get a 400" servers and thought signatures without the
  application understanding any of them.
* **Append-only histories with a frozen prefix.** The system prompt and tool list of a conversation never
  change; volatile context (portfolio snapshot, simulated time, market data) goes into user turns and tool
  results. This keeps thinking signatures valid, keeps prompt caches warm and removes a class of injection bugs.
* **Tool results**: exactly one per call; all results of a step travel together (one `tool` message per call on
  the OpenAI protocol, **one** user message with all `tool_result` blocks on the Anthropic protocol).
* **Events**: `text`, `reasoning`, `tool_start`, `tool_delta`, `tool_end`, `usage`, `stop` — identical for both
  protocols; exactly one `stop`, always last. The backend always streams upstream, even when the caller wants a
  single result.
* **Stop reasons**: `end`, `tool_use`, `max_tokens`, `refusal`, `pause`, `error`. Declining is a normal outcome,
  not an exception. A turn that stopped with `max_tokens` never has its tool calls executed.
* **Usage**: uncached input, cache read, cache write, output (including reasoning), with an `estimated` flag when
  the server reports nothing. The two protocols count cached input differently; normalization happens at the
  adapter boundary only.

## 4. Compatibility strategy

"Compatible" reliably means only: bearer key, `model`, `messages`, text back. Everything else varies by vendor,
model and server version, so the layer treats nearly every parameter as optional.

1. **Lowest-common-denominator request** to an unknown endpoint: model, one system message, alternating turns,
   a token limit, `stream`. Optional parameters (`tools`, `tool_choice`, `response_format` / `output_config`,
   `reasoning_effort`, `temperature`, `stream_options`, strict tool schemas …) are sent only when a capability
   flag says so.
2. **Capability flags** per endpoint and model with provenance `preset < probed < learned < user`: host presets for
   well-known providers, an optional capability probe, flags learned from errors, user overrides. A provider has many
   models: what a probe or an error has shown is kept for the model it was shown with, so that a choice of one user
   does not change the calls of others who share the provider. Only the user's overrides hold for all of them. A new
   probe counts more than what was learned before it; a new base URL starts afresh.
3. **Graceful degradation**: on a 400/404/422 that names a parameter we sent, retry once without (or with a rewritten
   form of) exactly that parameter, remember it, at most two such retries per call. There is nothing to retry without
   tools: the call fails with a sentence that says so, and the next one asks again, because the endpoint may have
   learned it.
4. **Tolerant parsing** of what comes back: errors inside HTTP 200, `content` as string / list / null, reasoning
   in `reasoning_content`, `reasoning` or leading `<think>` tags, tool arguments as string or object, missing
   ids, missing or odd finish reasons, usage in any of four places, non-SSE bodies, truncated streams.
5. **URL normalization** per protocol (strip a pasted `/chat/completions` or `/v1/messages`, keep vendor
   prefixes), presets for common providers, and the effective request URL shown in the settings page.
6. **Connection test** on save and on demand through the production code path, with a human hint per failure
   class (key rejected, wrong URL or model, unreachable, blocked by the egress policy).

### Claude-specific rules

* Current Claude models reject sampling parameters, assistant prefill and forced `tool_choice`: the adapter
  sends none of them; structured output uses `output_config.format`, effort uses `output_config.effort`, both
  only on endpoints flagged for them. Thinking is left to the endpoint's default.
* The official host gets the SDK's default authentication. Third-party Claude-compatible hosts receive the key
  in both `Authorization: Bearer` and `x-api-key` (older gateways read only the latter), never any
  `anthropic-beta` header and never Anthropic-only body keys.
* **Server-side refusal fallbacks** (`fallbacks: "default"` with its beta header) are sent only to
  `api.anthropic.com`, on by default there for models that support it, and switchable off per provider. When a
  fallback model served the turn, the result names the serving model and the UI shows it — a silent substitution
  would corrupt model comparisons.
* A refusal that stands is shown as a neutral notice; automations treat it as "no decision" and pause after
  three consecutive refusals.

### Structured output

A ladder — native JSON Schema where flagged, then JSON mode, then prompt plus extraction — with application-side
validation after every rung (Pydantic model), one truncation retry with a doubled limit and one repair turn that
feeds the validation errors back. Schemas are authored in a portable subset (object root, every property
required, optional values nullable, `additionalProperties: false`, no `oneOf` / `allOf` / recursion) so both
strict modes can be derived mechanically. A schema with a free-form object (the strategy builder's `spec`) has no
strict form: it travels as a non-strict JSON Schema on the OpenAI protocol and in the prompt on the Anthropic
protocol. "Force a tool call" is deliberately not a strategy: it is impossible
on current Claude models and the least portable parameter elsewhere.

### Tool loop

A manual, provider-neutral loop (hosted agent runtimes are vendor-specific and therefore out of scope):
validate arguments first (errors go back to the model as error results), cap calls per step and steps per turn,
run read tools concurrently and write tools sequentially in emitted order, time out each call separately, cap
result sizes with an explicit marker, share one deadline and one token budget per turn, and suspend cleanly
when a write tool needs the user's confirmation.

## 5. Errors and retries

One exception type, `LLMError(kind, message, …)`; messages are redacted and safe to show.

| Kind | Typical cause | Retried |
|---|---|---|
| `auth`, `not_found`, `invalid_request`, `context_length`, `tools_unsupported`, `quota` | key, URL, model or request problems; provider-side billing | no (only parameter degradation) |
| `rate_limit`, `overloaded`, `server`, `connection`, `timeout` | transient upstream conditions | yes: up to 3 attempts interactively, exponential back-off with jitter, `Retry-After` honoured up to 30 s, never after output was already forwarded |
| `protocol` | malformed, empty or truncated response | once, if nothing was emitted |
| `egress_blocked` | destination refused by the egress guard | never |
| `structured_output`, `output_truncated`, `step_limit`, `budget`, `canceled` | flow conditions | no |

## 6. Limits and accounting

| Limit | Default |
|---|---|
| Concurrent model calls per user | 2 (`SQ_LLM_MAX_CONCURRENCY_PER_USER`) |
| Per-call deadline / idle timeout | 180 s (`SQ_LLM_REQUEST_TIMEOUT_SECONDS`) / 120 s |
| Steps per turn, tool calls per step | 8 / 8 |
| Response size | 8 MB raw per HTTP response |
| Daily tokens on shared system providers | 300,000 per user (`SQ_LLM_DEFAULT_DAILY_TOKEN_LIMIT`) |

Every model request writes one usage row (user, provider, model, feature, token counts, duration, status) — the
basis of the usage page and of quotas. Prompts and completions are never written to the usage ledger or to logs.

## 7. Security (details in `09-security.md`)

* **Egress guard** for user-supplied URLs: https only (plain http and private addresses only for
  operator-allowlisted `host:port` pairs such as a local Ollama), one DNS resolution with every address checked
  and the checked address dialled (no rebinding window), no redirects, no ambient proxy configuration, size caps.
  With `SQ_OUTBOUND_PROXY` public endpoints are called through the proxy, allowlisted private ones directly.
* **Keys**: encrypted at rest and bound to their user, provider row and host; write-only over the API (reads
  return a short hint); changing the host of a provider clears the key; decrypted only for the duration of a
  call; exact-match and pattern redaction of provider-originated text before it is logged or displayed.
* No user identifiers are sent to providers.

## 8. Demo provider

`protocol = "demo"` is a normal provider row. It streams deterministic, scripted answers with the real event
shapes, calls the platform's read tools the way a model would, fills any requested schema, and labels everything
it says as demo output. It powers the zero-configuration first run, CI and the end-to-end browser tests — the
demo exercises the true control flow (tools, proposals, confirmations), not a mock UI.

## 9. What is verified and what is not

Verified in this repository: both adapters against the real SDKs through a mock transport (requests asserted,
recorded-style streams including third-party deviations), the guard with an injected resolver, the ladder and
the tool loop on scripted clients. **Not verified**: a live call to any vendor — the project has no API key.
The connection test and capability probe exist precisely so that each user validates their own endpoint.
Not in v1: the OpenAI Responses API, Bedrock / Vertex / Foundry clients (reachable through an
OpenAI- or Claude-compatible gateway).
