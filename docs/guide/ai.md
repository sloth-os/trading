# AI features

Four features use a language model: the **copilot**, the **analyst**, the **strategy builder** and **trading agents**.
They work with any model you can reach through an OpenAI-compatible or a Claude-compatible endpoint, and with a built-in demo model until
you connect one.

- [Connect a model](#connect-a-model) · [Copilot](#copilot) · [Analyst](#analyst) · [Strategy builder](#strategy-builder) · [Agents](#agents)
- [What keeps a model in bounds](#what-keeps-a-model-in-bounds) · [What is sent to the endpoint](#what-is-sent-to-the-endpoint) · [Troubleshooting](#troubleshooting)

## Connect a model

**Settings → Model providers → Add provider.** Choose a preset or *Custom endpoint*, fill in the base URL, the key and a model id, and press
**Test connection**. The form shows the exact URL that will be called.

| | OpenAI-compatible | Claude-compatible |
|---|---|---|
| Request | `POST {base URL}/chat/completions` | `POST {base URL}/v1/messages` |
| Base URL, official host | `https://api.openai.com/v1` | `https://api.anthropic.com` |
| Base URL, gateway | `https://openrouter.ai/api/v1` | `https://openrouter.ai/api` |
| Base URL, local Ollama | `http://localhost:11434/v1` | `http://localhost:11434` |
| Base URL, LiteLLM proxy | `http://<host>:4000` | `http://<host>:4000` |
| Model | the id the endpoint uses; *Discover models* lists them where the endpoint supports it | the same |

A pasted full URL that ends in `/chat/completions` or `/v1/messages` is shortened for you. After saving, *Check capabilities* in the menu of the provider sends a few small requests
and remembers what the endpoint supports. Presets exist for OpenAI, Anthropic,
OpenRouter, DeepSeek, Google Gemini, xAI, Groq, Mistral, Together AI, Fireworks AI, Moonshot, Z.ai, MiniMax, Alibaba Qwen,
SiliconFlow, Volcengine Ark, Azure OpenAI, Ollama, LM Studio and LiteLLM. A preset fills in an address; it is not a promise that every model of that vendor works well.

**Choose a model that supports tool calling.** The copilot and the agents depend on it. The analyst and the strategy builder need reliable JSON output.

### What differs with a Claude-compatible endpoint

- **No sampling parameters.** Temperature is not sent to current Claude models, which do not accept it. Use *effort* instead where the model supports it.
- **Refusals.** The model may decline a request. That is shown as a refusal, is not retried with other words, and in an agent run
  means that nothing more is done.
- **Server-side refusal fallbacks.** On the official host `api.anthropic.com` the platform asks the service to let another
  Claude model answer when the chosen one declines. This is on by default there, except for Haiku models, and can be switched off per provider with *Server-side refusal fallbacks*. It is never sent to
  another host. The answer names the model that wrote it.

The tool loop is the platform's own and the same for both protocols. It uses no vendor agent service, so a feature behaves the same whichever
endpoint you connect.

### Local and self-hosted models

The server refuses private addresses, because otherwise any user could make it call machines in its network. The operator
allows a model server explicitly:

```bash
SQ_LLM_ALLOWED_PRIVATE_HOSTS=localhost:11434
```

"localhost" means the machine the SlothQuant server runs on; inside Docker that is the container, so use the address of
the host or the service name of the model container. Plain `http://` works for allowed private hosts; for public hosts it is refused.
Allowed private hosts are called directly, also when `SQ_OUTBOUND_PROXY` is set.

To try the setup without a model, start the mock endpoint from the test suite, allow `127.0.0.1:8931`, and add
`http://127.0.0.1:8931/v1` with the key `mock-key` and the model `mock-openai`:

```bash
node e2e/mock-llm/serve.mjs openai 8931
```

### Keys and shared providers

Keys are encrypted in the database and never returned; you see the last characters only. Changing the host of a provider deletes its
key, so that a stored key cannot be sent somewhere else. An administrator can add a **shared provider** that everyone may use. It is
metered with a daily token allowance per user (300,000 by default), which an administrator can change for a single user, also to none at all;
your own providers are not limited by it.
Administrators see how many requests and tokens each user spends on the shared providers, but no text, and nothing about your own
providers.

### Who answers

A conversation, an analysis or an agent can name its model provider. Where none is named, and always in the strategy builder, this one answers:

1. your provider that is marked as **Default**;
2. without one, a shared provider: the one your administrator made the default, else the oldest;
3. without that, the demo model.

Any other provider of your own answers only where you choose it. The first one you add becomes your default; *Make default* in the menu of a provider
changes that. A chosen provider that is disabled or deleted counts as not chosen: a conversation then says who answers instead, and an agent goes on with that
provider and says so on its page, in the list of agents and before a trial.

The page names the provider before anything is sent to it. If another one would answer by the time you press the button, nothing is sent, and the page says so.

## Copilot

A chat that can use the platform. It reads quotes, history, indicators, screens, news, fundamentals, your accounts and
strategies, and can run a quick backtest (up to ten symbols and five years; the result is not stored). It can validate strategies
and save them to your library. Every tool call is shown with its arguments and result.

With **Allow trade proposals** switched on (the default in the web client; see the settings of the conversation), it can prepare
orders. A proposal shows the order, the account and the model's reason. **Only you can approve it.** It expires after 24 hours, or when the clock of its replay world
moves. Proposals must respect the default limits [below](#limits-of-an-agent), such as 10% of equity per order.

The panel at the side of each page knows which symbol, strategy or account you are looking at. A long conversation is summarized when it grows
large; older messages stay visible to you and are no longer sent in full. What you have typed and not sent stays with its conversation until you
reload the page.

## Analyst

![Report of the analyst with rating, evidence and key levels](../images/analysis.png)

Writes a report about one symbol: rating, confidence, thesis, points for and against, key levels, risks and, optionally, a plan with
entry, stop, target and size. The numbers it works from are calculated by the server and shown beside the report as *Data used*. Levels far
away from the price or on the wrong side are removed and noted. A link opens the order ticket for the symbol in the world of the report; you enter the
order yourself, and an analysis never places one.

The confidence is the model's own statement and not a measured probability. The model is told that 50% means a coin toss.

### Scorecard

Do the ratings mean anything? The platform follows every finished analysis and notes what the price and the benchmark did after 5, 21 and 63
trading sessions, from the open of the next session on and with dividends. The page of an analysis shows it under *What happened afterwards*;
**AI → Analyst → Scorecard** has the summary, which you can narrow down by horizon, model and world. Existing analyses are followed as well, if their prices are available.

- **By rating**: how many, the median return, and how many did better than the benchmark. After *sell*, a low return is the good result.
- **Always saying the same**: most prices rise most of the time. Somebody who always says "up" is often right without reading anything. Ratings are
  worth something only if they do better than that.
- **Confidence**: of the cases with 70% confidence, about 70% should have been right. Models usually claim more than they deliver.

Read it with care. Below 20 cases the page shows counts and no shares, because a share of so few is chance. Several analyses of the same symbol
within the same weeks look at the same price movement and are not independent; the number of distinct symbols says more. In a replay of real
history the model may know from its training what came next, so the live market is the true test. There a verdict takes months.

A price that never came, for example of a company no longer traded, is listed under *Not measured*. An analysis that you delete disappears from the scorecard too.
Analyses from before the model was told what its confidence should mean are counted with the others. In a replay world the clock of that world decides: nothing is measured or shown before you have stepped past the day.

## Strategy builder

Describe an idea, and the model writes a [strategy](strategies.md) in the same format as the editor. The server validates it and
runs it on sample data; errors go back to the model for up to two repairs. You receive a draft with its assumptions and caveats.
Saving it creates a new version marked as written by AI. Follow-up requests such as "tighten the stop" edit the current draft.

## Agents

An agent is a model with written instructions, a paper account and a schedule. At each run it receives the state of the account and the
market, uses tools, trades within its limits, keeps a journal and ends with a summary.

| Setting | Choices | Default |
|---|---|---|
| Autonomy | *propose* (you approve each order) or *execute* (orders are placed at once) | propose |
| Universe | a list of up to 30 symbols, or any symbol of its world | list |
| Schedule, live world | after the close (25 minutes later, with the day's final prices), around the open, before the close, every N minutes (at least 5), daily at a UTC time | after the close |
| Schedule, replay world | every N bars | every bar |
| Budget per run | model rounds, tokens, seconds | 12, 200,000, 180 |

Try an agent in a **replay world** first: press play and it lives through months in minutes. Choose *execute* for
that. A proposal expires as soon as the clock of its world moves, so an agent that only proposes can
trade there only if you step the world by hand and approve before the next step. Be careful with the result. A model may
remember what happened in a historical period, so its record there is too good, and telling it to forget does not
help. A synthetic world does not have that problem, nor does a period that begins after the model was trained.

**One run through a period is one sample.** Studies that repeated the same model with the same prompt on the same data got very different trades and
returns. Before you believe a result, use *Repeat and compare* (below) and look at the spread. An agent that does not beat simply holding the index has only cost
tokens. The [research report](../research/02-prior-art.md#4-language-models-that-analyse-or-trade) lists the evidence.

### Repeat and compare

**Repeat and compare** on the page of an agent repeats it 2 to 10 times over the same market, as it is at that moment, and shows how far the results lie
apart. Your accounts, the journal of the agent and its schedule are not touched.

1. Choose the market: history between two dates, at the latest up to the last session whose closing prices are settled (twenty minutes after the bell), or a **generated market** that no model can know. Choose how often the agent decides (every N
   sessions) and, if you like, one of your strategies as a comparison.
2. Read what it will take before you start: the model and its provider, the number of runs, the tokens, and what is left of today's allowance when the model is shared. The tokens
   are an average once this agent has finished runs with the same model; until then they are an upper bound. A trial has at most 300 runs and 260 sessions
   unless the operator changed that, and you can have one at a time.
3. Start. You can leave the page. Canceling keeps the repetitions that are finished.

An agent that normally proposes places its orders itself in a trial, because nobody could approve them there. The same risk limits apply.

The result is a **median and a range** (lowest to highest) of return, largest decline, trades and costs, and a count: in how many repetitions the
agent earned more than holding the benchmark, than holding its own symbols in equal parts, and than your strategy. Open a repetition to read its reports
and orders.

![Five repetitions of an agent against its alternatives, here with the demo model](../images/agent-runs.png)

**What it does not show.** A few repetitions over one period say how much of the result was chance in the answers of the model. They do not say how
the agent would do in another period, and a difference between two medians whose ranges overlap may turn around when you repeat it. The demo model
always answers the same, so its range is zero.

**When the model does not answer.** A run that fails or is refused decides nothing, and the agent keeps what it holds. The page counts such runs above the
figures and names them in the table of the repetitions. After three of them in a row, also across two repetitions, the trial ends early and keeps what is finished.

**Two models, or two wordings.** Open a trial, choose an agent under *Lay another trial over this one* and press *Go on*: it is repeated over the same market,
days, rhythm and cash, and both are shown together. To compare two wordings, change the instructions of the agent first; a finished trial keeps the old ones.
The page says when something else differs too: the symbols, the limits or the trading rules of the account. Then a difference in the results need not come from the model.

**Training date.** Enter the month in which the training data of your model ends under *Training data until* in the form of the provider; its maker states it,
no endpoint reports it. Agents in replay worlds, their runs and trials then say whether the period is known to the model. The date belongs to the
default model of the provider: an agent that names another model is marked as not known.

### Limits of an agent

These are checked by the server before every order. The model is told about them and cannot change them.

| Limit | Default |
|---|---|
| One order | 10% of equity |
| One position | 25% of equity |
| Total exposure | 100% of equity |
| Orders | 5 per run, 20 per day |
| Loss in one day | 5%; after that only orders that reduce risk |
| Decline from the agent's peak | 25%; then the agent is paused |
| Short selling | not allowed |

Orders that reduce a position are exempt from the size and loss limits. An agent stops with an error after three failed or refused
runs in a row. A run that is due while another one is active is skipped.

**Pause** lets a run in progress finish and leaves open orders and positions as they are. **Stop**, or deleting the agent, cancels a run in progress and
the agent's open orders, protective stops included; the positions stay.

## What keeps a model in bounds

- **It can only call the tools of its feature.** No tool opens a web address, reads a file or runs code. The analyst and the builder have no tools at all.
- **It acts as you and on your data only.** Every id a model sends is checked like a request of yours.
- **News and other outside text are marked as untrusted** before a model reads them. That reduces the risk that a headline gives it orders; it
  does not remove it. The limits above hold whatever a model was talked into.
- **Trades need your approval** unless you set an agent to *execute*. All of them are simulated in any case.
- Model output is shown as text. Images and HTML in it are not rendered.

## What is sent to the endpoint

Everything a feature puts into a prompt goes to the endpoint you configured, under the terms of its operator:

| Feature | Sent |
|---|---|
| Copilot | your messages, the page context, and the results of the tools it uses: balances, positions, orders, strategies, market data, news |
| Analyst | the symbol, its statistics, fundamentals and headlines, and the horizon you chose |
| Strategy builder | your description, the current strategy and, if included, its backtest figures |
| Agents | your instructions, a snapshot of the account, the journal, and tool results |

Your username, e-mail address, password and API tokens are not part of a prompt. What you write yourself is sent as you wrote it. A shared provider belongs
to the operator of your server, and its requests go to the endpoint they chose. The demo model runs inside the server and sends nothing.

Usage is recorded with token counts, duration and status, without the text. Conversations, reports and agent runs are stored in your account
until you delete them.

## Troubleshooting

| Message or symptom | Cause |
|---|---|
| The address is not allowed | a private address that the operator has not listed in `SQ_LLM_ALLOWED_PRIVATE_HOSTS`, or `http://` to a public host |
| 401 or 403 from the endpoint | wrong key, or a key without access to the model |
| 404 from the endpoint | wrong base URL or model id; compare the request URL shown in the form |
| Answers in text but never uses tools | the model or the server does not support tool calling; choose **Check capabilities** in the menu of the provider, which tries it with the model of the provider. When that calls none, the copilot and the agents say so from then on, until you choose another model: an answer without a look at your account and the market would be a guess |
| The demo model answers | no provider of yours is marked as the default and there is no shared one, or the demo model is chosen in the settings of the conversation |
| The agent never trades | it may be on *propose* (look at **AI → Trade proposals**), out of schedule, or it decided so: the run shows its reasons |
