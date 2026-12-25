// Model providers on both wire protocols: a user connects an OpenAI-compatible and a Claude-compatible
// endpoint (mock servers on loopback) through the settings page and uses them. Every step checks what the
// person sees and what the endpoint received.

import { readFileSync } from 'node:fs'
import { DatabaseSync } from 'node:sqlite'
import { join } from 'node:path'

import { check, checkEqual, until } from '../harness.mjs'
import { ClaudeMock } from '../mock-llm/claude.mjs'
import { OpenAIMock } from '../mock-llm/openai.mjs'
import { ANSWER } from '../mock-llm/replies.mjs'

const OPENAI_KEY = 'sk-mock-openai-5b1f0c7d9e2a4f68'
const CLAUDE_KEY = 'sk-mock-claude-90c3d5e7f1a2b4c6'
const WRONG_KEY = 'sk-mock-wrong-0000111122223333'
const OPENAI_MODEL = 'mock-large'
const CLAUDE_MODEL = 'mock-claude-large'
/** A word the user types and that must not turn up in the usage ledger or the server log. */
const PRIVATE_WORD = 'zebrafish'

/** What the mocks answer where the builder's schema leaves the strategy open. */
const SPEC = {
  schema_version: 1,
  name: 'Mock average cross',
  description: 'Hold while the fast average is above the slow one.',
  mode: 'signals',
  timeframe: '1d',
  universe: ['SYN-ALFA'],
  params: { fast: { type: 'int', value: 10, min: 5, max: 30, step: 5 }, slow: { type: 'int', value: 40, min: 20, max: 100, step: 10 } },
  indicators: { fast_ma: 'sma(close, fast)', slow_ma: 'sma(close, slow)' },
  signals: { long_entry: 'crossover(fast_ma, slow_ma)', long_exit: 'crossunder(fast_ma, slow_ma)' },
  sizing: { method: 'percent_equity', value: 0.2, max_positions: 1 },
  risk: {},
}

let openai = null
let claude = null
/** Another host the user may move a provider to. It must never see a key that was entered for the first one. */
let elsewhere = null

export async function env() {
  openai = await new OpenAIMock({ keys: [OPENAI_KEY], models: [OPENAI_MODEL, 'mock-small'], known: { spec: SPEC } }).listen()
  claude = await new ClaudeMock({ keys: [CLAUDE_KEY], models: [CLAUDE_MODEL], known: { spec: SPEC } }).listen()
  elsewhere = await new OpenAIMock({ keys: ['unused'], models: [OPENAI_MODEL] }).listen()
  return { SQ_LLM_ALLOWED_PRIVATE_HOSTS: `127.0.0.1:${openai.port},127.0.0.1:${claude.port},localhost:${elsewhere.port}` }
}

export async function run(h) {
  const user = await h.actor('pia')
  const page = user.page
  const secrets = [OPENAI_KEY, CLAUDE_KEY, WRONG_KEY]
  /** Texts of every API answer the browser received. */
  const answers = []
  page.on('response', (response) => {
    if (!response.url().includes('/api/v1/') || response.url().endsWith('/api/v1/stream')) return
    response.text().then((text) => answers.push(text), () => {})
  })

  const dialog = page.getByRole('dialog')
  const table = page.getByRole('table', { name: 'Model providers' })
  const row = (name) => table.getByRole('row').filter({ hasText: name })
  const messages = page.getByRole('log', { name: 'Messages' })
  const provider = async (name) => (await user.get('/llm/providers')).find((item) => item.name === name)
  const settings = async () => {
    await user.goto('/settings/providers')
    await table.waitFor()
  }
  const rowAction = async (name, action) => {
    await row(name).getByRole('button', { name: 'Row actions' }).click()
    await page.getByRole('menuitem', { name: action, exact: true }).click()
  }
  /** Click a button that asks the endpoint something and wait for the server's answer. */
  const answered = async (urlPart, action) => {
    const response = page.waitForResponse((item) => item.url().includes(urlPart) && item.request().method() === 'POST')
    await action()
    return (await response).json()
  }
  const checkNoSecretOnPage = async () => {
    const html = await page.content()
    const typed = await page.locator('input').evaluateAll((inputs) => inputs.filter((input) => input.type !== 'password').map((input) => input.value))
    for (const secret of secrets) check(!html.includes(secret) && !typed.includes(secret), 'an API key is readable on the page')
  }

  /** Start a conversation that a named provider answers. */
  const newConversation = async (providerName) => {
    await user.goto('/ai/copilot')
    await page.getByRole('button', { name: 'Conversation settings' }).click()
    await dialog.getByLabel('Model provider').selectOption({ label: providerName })
    await dialog.getByRole('button', { name: 'Save' }).click()
    await dialog.waitFor({ state: 'hidden' })
    await page.getByText(`Answers come from ${providerName}`).waitFor()
  }
  const send = async (text) => {
    await page.getByLabel('Message to the copilot').fill(text)
    await page.getByRole('button', { name: 'Send' }).click()
  }
  /** Send a message and wait until the answer is over and the history shows it; returns the stored thread. */
  const ask = async (text) => {
    const answer = page.waitForResponse((response) => /\/chat\/threads\/\d+\/messages$/.test(response.url()))
    await send(text)
    await answer
    await page.waitForURL(/\/ai\/copilot\/\d+$/)
    await page.getByTestId('live-turn').waitFor({ state: 'hidden' })
    return thread()
  }
  const thread = () => user.get(`/chat/threads/${/\/ai\/copilot\/(\d+)/.exec(page.url())[1]}`)

  const analyze = async () => {
    await user.goto('/ai/analyst?symbol=SYN-ALFA')
    await page.getByRole('button', { name: 'Analyze' }).click()
    await page.getByText('Signal for SYN-ALFA').waitFor()
  }

  const addProvider = async ({ name, protocol, baseUrl, key, model, temperature, mock }) => {
    await settings()
    await page.getByRole('button', { name: 'Add provider' }).first().click()
    await dialog.getByLabel('Preset').selectOption({ label: 'Custom endpoint' })
    await dialog.getByLabel('Name').fill(name)
    await dialog.getByLabel('Protocol').selectOption(protocol)
    await dialog.getByLabel('Base URL').fill(baseUrl)
    checkEqual(await dialog.getByLabel('API key').getAttribute('type'), 'password', 'type of the key field')
    await dialog.getByLabel('API key').fill(WRONG_KEY)
    await dialog.getByLabel('Model', { exact: true }).fill(model)

    await dialog.getByRole('button', { name: 'Test connection' }).click()
    await dialog.getByText('The key was rejected').waitFor()
    await dialog.getByText('Check the API key: the endpoint rejected it.', { exact: false }).waitFor()
    await user.shot(`${protocol}-wrong-key`)
    check(!(await dialog.innerText()).includes(WRONG_KEY), 'the refused key is repeated in the report')

    await dialog.getByLabel('API key').fill(key)
    await dialog.getByRole('button', { name: 'Discover models' }).click()
    await dialog.getByText(new RegExp(`${mock.models.length} models? found`)).waitFor()
    checkEqual((await dialog.locator('datalist option').evaluateAll((options) => options.map((option) => option.value))).join(), mock.models.join(), 'suggested models')
    await dialog.getByText('Request defaults (optional)').click()
    await dialog.getByLabel('Temperature').fill(temperature)
    await dialog.getByRole('button', { name: 'Test connection' }).click()
    await dialog.getByText(`Connected to ${model}`).waitFor()
    await user.shot(`${protocol}-connected`)
    const saved = await answered('/llm/providers', () => dialog.getByRole('button', { name: 'Save provider' }).click())
    await dialog.waitFor({ state: 'hidden' })
    await row(name).getByText('Connected').waitFor()
    await row(name).getByText(`Key …${key.slice(-4)}`).waitFor()
    await checkNoSecretOnPage()
    checkEqual(saved.api_key_hint, `…${key.slice(-4)}`, 'hint of the stored key')
    checkEqual(saved.has_key, true, 'has_key')
    check(!('api_key' in saved), 'the API returns a key field')
  }

  await h.step('an OpenAI-compatible endpoint is connected through the settings page', async () => {
    await user.register({ username: 'pia', displayName: 'Pia Provider' })
    await addProvider({ name: 'Open mock', protocol: 'openai', baseUrl: `http://127.0.0.1:${openai.port}/v1`, key: OPENAI_KEY, model: OPENAI_MODEL, temperature: '0.3', mock: openai })
    const calls = openai.calls()
    checkEqual(calls[0].status, 401, 'answer to the wrong key')
    const { headers, body, path } = calls.at(-1)
    checkEqual(path, '/v1/chat/completions', 'path')
    checkEqual(headers.authorization, `Bearer ${OPENAI_KEY}`, 'authorization header')
    check(!('x-api-key' in headers), 'the OpenAI protocol got an x-api-key header')
    checkEqual(body.model, OPENAI_MODEL, 'model')
    checkEqual(body.stream, true, 'stream')
    checkEqual(body.max_tokens, 64, 'output limit of the connection test')
    checkEqual(body.temperature, 0.3, 'temperature from the request defaults')
  })

  await h.step('a Claude-compatible endpoint is connected through the settings page', async () => {
    await addProvider({ name: 'Claude mock', protocol: 'anthropic', baseUrl: `http://127.0.0.1:${claude.port}/v1/messages`, key: CLAUDE_KEY, model: CLAUDE_MODEL, temperature: '0.3', mock: claude })
    const { headers, body, path } = claude.calls().at(-1)
    checkEqual(path, '/v1/messages', 'path of a base URL that was pasted with its path')
    // A host that is not Anthropic's own gets the key both ways and no beta header.
    checkEqual(headers['x-api-key'], CLAUDE_KEY, 'x-api-key header')
    checkEqual(headers.authorization, `Bearer ${CLAUDE_KEY}`, 'authorization header')
    check(/^\d{4}-\d{2}-\d{2}$/.test(headers['anthropic-version'] ?? ''), `anthropic-version header: ${headers['anthropic-version']}`)
    check(!('anthropic-beta' in headers), 'a third-party host got an anthropic-beta header')
    checkEqual(body.model, CLAUDE_MODEL, 'model')
    checkEqual(claude.calls().filter((call) => call.status === 400).length, 0, 'refused requests')
    await user.shot('providers')
    await user.checkLayout('model providers')
  })

  await h.step('the capability check finds out what each endpoint supports', async () => {
    for (const [name, mock, supported] of [['Open mock', openai, ['Token usage in streams', 'Tool calling', 'Parallel tool calls', 'Structured output (JSON schema)', 'JSON mode']], ['Claude mock', claude, ['Tool calling', 'Parallel tool calls', 'Structured output (JSON schema)']]]) {
      const from = mock.calls().length
      await rowAction(name, 'Check capabilities')
      await dialog.getByText('test requests were sent').waitFor({ timeout: 30_000 })
      for (const label of supported) await dialog.getByRole('listitem').filter({ hasText: label }).first().getByText('Supported', { exact: true }).waitFor()
      await user.shot(`capabilities-${name}`)
      await dialog.getByRole('button', { name: 'Close' }).last().click()
      checkEqual(mock.calls(from).filter((call) => call.status !== 200).length, 0, `failed probes of ${name}`)
      checkEqual((await provider(name)).effective_capabilities.json_schema, true, `${name} accepts a JSON schema`)
    }
  })

  await h.step('copilot over the OpenAI protocol: parallel tool calls, one tool message per call', async () => {
    await newConversation('Open mock')
    const from = openai.calls().length
    const stored = await ask(`Use get_quotes and get_price_history for SYN-ALFA, ${PRIVATE_WORD}.`)
    await messages.getByText(`${ANSWER}: get_quotes and get_price_history returned data`, { exact: false }).waitFor()
    checkEqual(await messages.locator('details[data-tool]').count(), 2, 'visible tool calls')
    checkEqual(await messages.getByText('Done', { exact: true }).count(), 2, 'finished tool calls')
    checkEqual(await page.getByText('Demo output').count(), 0, 'demo labels on a real endpoint')
    checkEqual(await page.getByText('Demo AI', { exact: true }).count(), 0, 'the demo label of the header with an own default provider')
    await page.getByText('AI-generated').waitFor()
    await user.shot('copilot-openai')

    const [first, second, ...more] = openai.calls(from).map((call) => call.body)
    checkEqual(more.length, 0, 'further requests')
    checkEqual(first.messages.map((message) => message.role).join(), 'system,user', 'roles of the first request')
    const tool = first.tools.find((item) => item.function.name === 'get_quotes')
    checkEqual(tool.type, 'function', 'tool type')
    checkEqual(tool.function.parameters.type, 'object', 'root of the tool schema')
    check(tool.function.description.length > 0, 'the tool has no description')
    check(!('tool_choice' in first), 'tool_choice was sent to an endpoint that is not known to take it')
    checkEqual(second.messages.map((message) => message.role).join(), 'system,user,assistant,tool,tool', 'roles of the second request')
    const calls = second.messages[2].tool_calls
    checkEqual(second.messages.slice(3).map((message) => message.tool_call_id).join(), calls.map((call) => call.id).join(), 'tool messages answer the calls in order')
    check(second.messages.slice(3).every((message) => message.content.includes('SYN-ALFA')), 'the tool messages carry no platform data')
    checkEqual(JSON.stringify(second.tools), JSON.stringify(first.tools), 'tool list of the second request')
    checkEqual(stored.messages.map((message) => message.role).join(), 'user,assistant,tool,assistant', 'stored turn')
  })

  await h.step('copilot over the Claude protocol: one user turn with every tool result, thinking replayed', async () => {
    await newConversation('Claude mock')
    const from = claude.calls().length
    await ask(`Use get_quotes and get_price_history for SYN-ALFA, ${PRIVATE_WORD}.`)
    await messages.getByText(`${ANSWER}: get_quotes and get_price_history returned data`, { exact: false }).waitFor()
    checkEqual(await messages.locator('details[data-tool]').count(), 2, 'visible tool calls')
    checkEqual(await messages.getByText('decide between an answer', { exact: false }).count(), 0, 'thinking shown as an answer')
    await user.shot('copilot-claude')
    await ask('And now without tools.')

    const [first, second, third, ...more] = claude.calls(from).map((call) => call.body)
    checkEqual(more.length, 0, 'further requests')
    checkEqual(typeof first.system, 'string', 'the system prompt travels outside the messages')
    const tool = first.tools.find((item) => item.name === 'get_quotes')
    checkEqual(tool.input_schema.type, 'object', 'root of the tool schema')
    checkEqual(second.messages.map((message) => message.role).join(), 'user,assistant,user', 'roles of the second request')
    const [, assistant, results] = second.messages
    checkEqual(assistant.content.map((block) => block.type).join(), 'thinking,text,tool_use,tool_use', 'the assistant turn as it was received')
    checkEqual(results.content.map((block) => block.type).join(), 'tool_result,tool_result', 'one user turn with all results')
    checkEqual(results.content.map((block) => block.tool_use_id).join(), assistant.content.slice(2).map((block) => block.id).join(), 'results answer the calls in order')
    // The next user turn extends the same history: nothing that was sent before changes.
    checkEqual(JSON.stringify(third.messages.slice(0, 3)), JSON.stringify(second.messages), 'the replayed history')
    checkEqual(third.messages.map((message) => message.role).join(), 'user,assistant,user,assistant,user', 'roles of the next turn')
    for (const body of claude.calls().map((call) => call.body)) {
      for (const name of ['temperature', 'top_p', 'top_k', 'tool_choice', 'fallbacks']) check(!(name in body), `${name} was sent on the Claude protocol`)
    }
  })

  await h.step('the strategy builder works on both protocols', async () => {
    for (const [name, mock] of [['Open mock', openai], ['Claude mock', claude]]) {
      await settings()
      // The first provider a user adds is the default already.
      if (!(await provider(name)).is_default) await rowAction(name, 'Make default')
      await row(name).getByText('Default', { exact: true }).waitFor()
      const from = mock.calls().length
      await user.goto('/strategies/new')
      await page.getByRole('tab', { name: 'AI builder' }).click()
      await page.getByLabel('Idea').fill(`Hold SYN-ALFA while its fast average is above the slow one, ${PRIVATE_WORD}.`)
      await page.getByRole('button', { name: 'Generate draft' }).click()
      await page.getByRole('button', { name: 'Accept into editor' }).waitFor()
      await page.getByText(SPEC.name).first().waitFor()
      const draft = page.getByRole('region', { name: 'Draft' })
      await draft.getByText('AI-generated', { exact: true }).waitFor()
      checkEqual(await draft.getByText('Demo output').count(), 0, 'demo labels on a real endpoint')
      await user.shot(`builder-${name}`)
      await page.getByRole('button', { name: 'Accept into editor' }).click()
      await page.getByRole('heading', { name: SPEC.name }).waitFor()
      const calls = mock.calls(from)
      checkEqual(calls.length, 1, `requests of the builder to ${name}`)
      const { body } = calls[0]
      // The spec is a free-form object, which no strict schema can express: it must not arrive as a closed one.
      if (mock === openai) {
        checkEqual(body.response_format?.type, 'json_schema', 'structured output over the OpenAI protocol')
        check(!body.response_format.json_schema.strict, 'a schema with a free-form object was sent as strict')
        checkEqual(body.response_format.json_schema.schema.properties.spec.additionalProperties, true, 'the spec stays open')
      } else {
        check(!('output_config' in body) && body.system.includes('JSON Schema:'), 'the schema does not travel in the prompt on the Claude protocol')
      }
      check(!('tools' in body), 'the builder sent tools')
      checkEqual(body.model, mock.models[0], 'model')
    }
  })

  await h.step('an analysis uses the native structured output of the Claude protocol', async () => {
    const from = claude.calls().length
    await analyze()
    await user.shot('analysis-claude')
    const calls = claude.calls(from)
    checkEqual(calls.length, 1, 'requests of the analysis')
    checkEqual(calls[0].body.output_config?.format?.type, 'json_schema', 'output_config.format')
    checkEqual(calls[0].body.output_config.format.schema.additionalProperties, false, 'closed schema')
  })

  await h.step('a 429 is retried after the time the endpoint asked for', async () => {
    for (const [name, mock] of [['Open mock', openai], ['Claude mock', claude]]) {
      await newConversation(name)
      const from = mock.calls().length
      mock.misbehave('rate-limit', { retryAfter: 2 })
      await ask('Are you busy?')
      await messages.getByText(`${ANSWER}: you wrote “Are you busy?”`, { exact: false }).waitFor()
      const [refused, repeated, ...more] = mock.calls(from)
      checkEqual([refused.status, repeated.status, more.length].join(), '429,200,0', `requests to ${name}`)
      check(repeated.at - refused.at >= 1_990, `${name} was asked again after ${repeated.at - refused.at} ms`)
      checkEqual(JSON.stringify(repeated.body), JSON.stringify(refused.body), 'the repeated request')
    }
  })

  await h.step('a parameter the endpoint rejects is replaced', async () => {
    await newConversation('Open mock')
    let from = openai.calls().length
    openai.rejected.add('max_tokens')
    await ask('First question.')
    await messages.getByText(`${ANSWER}: you wrote “First question.”`, { exact: false }).waitFor()
    const [refused, repeated, ...more] = openai.calls(from)
    checkEqual([refused.status, repeated.status, more.length].join(), '400,200,0', 'requests of the turn')
    check('max_tokens' in refused.body && !('max_completion_tokens' in refused.body), 'the first request did not use max_tokens')
    checkEqual(repeated.body.max_completion_tokens, refused.body.max_tokens, 'the limit under its new name')
    check(!('max_tokens' in repeated.body), 'the rejected parameter was sent again')

    // The Claude protocol: native structured output is given up. The request that is repeated without the
    // parameter never showed the schema to the model, so the analysis asks once more with it in the prompt.
    from = claude.calls().length
    claude.rejected.add('output_config')
    await analyze()
    checkEqual(claude.calls(from).map((call) => call.status).join(), '400,200,200', 'requests of the analysis')
    check(claude.calls().at(-1).body.system.includes('JSON Schema:'), 'the schema is not in the prompt')
  })

  await h.step('what was learned about an endpoint is kept: the parameter is never sent again, not even after a restart', async () => {
    // The restart also refills the budget of model calls per minute, which this journey nearly uses up.
    await h.restartServer()
    checkEqual((await provider('Open mock')).effective_capabilities.max_tokens_param, 'max_completion_tokens', 'flag of the OpenAI endpoint')
    checkEqual((await provider('Claude mock')).effective_capabilities.json_schema, false, 'flag of the Claude endpoint')
    await newConversation('Open mock')
    let from = openai.calls().length
    await ask('Second question.')
    checkEqual(openai.calls(from).map((call) => call.status).join(), '200', 'requests of the turn')
    from = claude.calls().length
    await analyze()
    checkEqual(claude.calls(from).map((call) => call.status).join(), '200', 'requests of the analysis')
  })

  await h.step('a refusal is shown as a refusal, not as an error', async () => {
    for (const [name, mock] of [['Open mock', openai], ['Claude mock', claude]]) {
      await newConversation(name)
      const from = mock.calls().length
      mock.misbehave('refusal')
      const stored = await ask('Something the model declines.')
      await messages.getByText('The model declined to answer this request.').waitFor()
      checkEqual(await messages.getByRole('alert').count(), 0, 'error messages')
      checkEqual(stored.messages.at(-1).stop_reason, 'refusal', 'stored stop reason')
      checkEqual(mock.calls(from).length, 1, `requests to ${name}: a refusal is not retried`)
      await user.shot(`refusal-${name}`)
      await ask('Something harmless.')
      await messages.getByText(`${ANSWER}: you wrote “Something harmless.”`, { exact: false }).waitFor()
    }
  })

  await h.step('a stream that breaks off is an error that keeps the partial text', async () => {
    for (const [name, mock] of [['Open mock', openai], ['Claude mock', claude]]) {
      await newConversation(name)
      const from = mock.calls().length
      mock.misbehave('cut-stream')
      const question = 'Tell me a story that is long enough to break in the middle.'
      const stored = await ask(question)
      const last = stored.messages.at(-1)
      checkEqual(last.stop_reason, 'error', 'stored stop reason')
      check(last.text.startsWith(ANSWER) && !last.text.includes('in the middle'), `partial text: ${last.text}`)
      checkEqual(mock.calls(from).length, 1, `requests to ${name}: no retry after text was shown`)
      for (const round of ['live', 'reloaded']) {
        await messages.getByText(last.text, { exact: false }).waitFor()
        checkEqual(await messages.getByText('The model endpoint failed', { exact: false }).count(), 1, `error messages (${round})`)
        if (round === 'live') {
          await user.shot(`cut-stream-${name}`)
          await page.reload()
        }
      }
      await ask('Go on.')
      await messages.getByText(`${ANSWER}: you wrote “Go on.”`, { exact: false }).waitFor()
    }
  })

  await h.step('Stop cancels the request at the endpoint; the conversation goes on', async () => {
    for (const [name, mock] of [['Open mock', openai], ['Claude mock', claude]]) {
      await newConversation(name)
      const from = mock.calls().length
      mock.eventDelayMs = 300
      await send('A slow answer, please.')
      await messages.getByText('Scripted test', { exact: false }).waitFor()
      await page.getByLabel('Message to the copilot').fill('Half of my next question')
      await page.getByRole('button', { name: 'Stop' }).click()
      await messages.getByText('Stopped. Completed tool calls are kept.').waitFor()
      checkEqual(await page.getByLabel('Message to the copilot').inputValue(), 'Half of my next question', 'the message that was being typed when Stop was pressed')
      await until(() => mock.calls(from)[0].closedEarly, 'the endpoint to see the closed connection')
      mock.eventDelayMs = 0
      const stored = await ask('Never mind.')
      checkEqual(stored.messages.map((message) => message.stop_reason ?? '').join(), ',canceled,,end_turn', 'stop reasons of the thread')
      await messages.getByText(stored.messages[1].text, { exact: true }).waitFor()
      check(stored.messages[1].text.startsWith('Scripted test'), `text of the stopped answer: ${stored.messages[1].text}`)
      checkEqual(mock.calls(from).length, 2, `requests to ${name}`)

      // Nothing arrives for a while: the wait can be stopped as well.
      mock.misbehave('slow-first-byte', { delayMs: 5_000 })
      await send('Are you there?')
      await until(() => mock.calls(from).length === 3, 'the third request')
      await page.getByRole('button', { name: 'Stop' }).click()
      await until(() => mock.calls(from)[2].closedEarly, 'the endpoint to see the closed connection')
      await page.getByRole('button', { name: 'Send' }).waitFor()
      await page.reload()
      await until(async () => (await messages.getByText('Stopped. Completed tool calls are kept.').count()) === 2, 'both stop notices')
      await user.shot(`stopped-${name}`)
    }
  })

  await h.step('a wrong key later on is reported with its reason', async () => {
    await newConversation('Open mock')
    openai.misbehave('unauthorized')
    await ask('Do you still know me?')
    await messages.getByRole('alert').or(messages.getByText('The model endpoint failed', { exact: false })).first().waitFor()
    await user.shot('key-rejected-in-chat')
  })

  await h.step('the provider that a conversation names gets the text, and no other one: switched off, made the default, without a default', async () => {
    const switchOff = async (name) => {
      await settings()
      await rowAction(name, 'Edit')
      await dialog.getByRole('switch', { name: 'Enabled' }).click()
      await dialog.getByRole('button', { name: 'Save changes' }).click()
      await dialog.waitFor({ state: 'hidden' })
      await row(name).getByText('Disabled', { exact: true }).waitFor()
      // Saving tests the connection: that request belongs to no conversation.
      await page.getByText(`Connection test: ${name}`).waitFor()
    }
    /** How many requests a question brings to the OpenAI and to the Claude endpoint. */
    const receivers = async (question) => {
      const from = [openai.calls().length, claude.calls().length]
      await ask(question)
      return [openai.calls(from[0]).length, claude.calls(from[1]).length].join()
    }
    await newConversation('Claude mock')
    checkEqual(await receivers('Who are you?'), '0,1', 'requests to the provider the conversation names')
    const conversation = new URL(page.url()).pathname

    checkEqual((await provider('Claude mock')).is_default, true, 'the Claude endpoint is the default')
    await switchOff('Claude mock')
    await user.goto(conversation)
    await page.getByText('“Claude mock” is disabled: the demo model answers instead.', { exact: false }).waitFor()
    await user.shot('named-provider-disabled')
    checkEqual(await receivers('And now?'), '0,0', 'requests while the page names the demo model')

    await settings()
    await rowAction('Open mock', 'Make default')
    await row('Open mock').getByText('Default', { exact: true }).waitFor()
    await user.goto(conversation)
    await page.getByText('“Claude mock” is disabled: Open mock answers instead.', { exact: false }).waitFor()
    checkEqual(await receivers('And with another default?'), '1,0', 'requests while the page names the new default')

    // An own provider that is not the default answers only where it is chosen.
    await settings()
    await rowAction('Open mock', 'Stop using as default')
    await row('Open mock').getByText('Default', { exact: true }).waitFor({ state: 'hidden' })
    await user.goto('/ai/copilot')
    await page.getByText('Demo output', { exact: true }).waitFor()
    checkEqual(await receivers('And without a default?'), '0,0', 'requests while the page names the demo model')
    await user.shot('no-default')
  })

  await h.step('moving a provider to another host clears its key', async () => {
    await settings()
    await rowAction('Open mock', 'Edit')
    checkEqual(await dialog.getByLabel('API key').inputValue(), '', 'content of the key field')
    await dialog.getByLabel('Base URL').fill(`http://localhost:${elsewhere.port}/v1`)
    await dialog.getByText('The stored key belongs to the previous host and is deleted when you save', { exact: false }).waitFor()
    // Before saving: testing the new address does not send the stored key either.
    await dialog.getByRole('button', { name: 'Test connection' }).click()
    await dialog.getByText('The key was rejected').waitFor()
    await user.shot('other-host')
    await dialog.getByRole('button', { name: 'Save changes' }).click()
    await dialog.waitFor({ state: 'hidden' })
    await row('Open mock').getByText('No key').waitFor()
    await row('Open mock').getByText('Test failed').waitFor()
    check(elsewhere.requests.length > 0, 'the new host was never asked')
    for (const request of elsewhere.requests) check(!JSON.stringify([request.headers, request.body]).includes(OPENAI_KEY), 'the old key reached the new host')
    checkEqual((await provider('Open mock')).has_key, false, 'has_key')
  })

  await h.step('private addresses that are not allow-listed are refused', async () => {
    const other = await h.actor('vera')
    await other.register({ username: 'vera', displayName: 'Vera' })
    await other.goto('/settings/providers')
    const form = other.page.getByRole('dialog')
    await other.page.getByRole('table', { name: 'Model providers' }).waitFor()
    checkEqual(await other.page.getByText('Claude mock').count(), 0, 'providers of somebody else')
    await other.page.getByRole('button', { name: 'Add provider' }).first().click()
    await form.getByLabel('Name').fill('Internal service')
    await form.getByLabel('Model', { exact: true }).fill('any')
    // Plain http is for allow-listed addresses only: refused before anything is sent.
    await other.expectingStatus(422, '/llm/', async () => {
      await form.getByLabel('Base URL').fill('http://10.0.0.5:11434/v1')
      await form.getByRole('button', { name: 'Test connection' }).click()
      await form.getByText(/https/i).first().waitFor()
    })
    await other.shot('plain-http-refused')
    for (const url of ['https://10.0.0.5/v1', 'https://169.254.169.254/v1', `https://127.0.0.1:${h.server.port}/v1`]) {
      await form.getByLabel('Base URL').fill(url)
      await form.getByRole('button', { name: 'Test connection' }).click()
      await form.getByText('Blocked by the server’s egress policy').waitFor()
      await form.getByText('is not a public address', { exact: false }).waitFor()
    }
    await other.shot('egress-refused')
    await form.getByRole('button', { name: 'Cancel' }).click()
  })

  await h.step('usage is recorded per request, without prompts or answers', async () => {
    await settings()
    await page.getByRole('heading', { name: 'By model' }).waitFor()
    for (const model of [OPENAI_MODEL, CLAUDE_MODEL]) await page.getByText(model, { exact: true }).last().waitFor()
    await user.shot('usage')
    const { buckets, totals } = await user.get('/llm/usage')
    for (const feature of ['chat', 'strategy', 'analysis', 'test']) check(buckets.some((bucket) => bucket.feature === feature), `no usage of ${feature}`)
    check(totals.errors > 0, 'no failed request is counted')

    const database = new DatabaseSync(join(h.server.dataDir, 'slothquant.db'), { readOnly: true })
    try {
      const rows = database.prepare('select * from llm_usage').all()
      const { id } = (await user.get('/auth/me')).user
      checkEqual(rows.filter((item) => item.user_id === id).length, totals.requests, 'usage rows of the user')
      for (const status of ['ok', 'error', 'refusal', 'canceled']) check(rows.some((item) => item.status === status), `no usage row with the status ${status}`)
      check(rows.filter((item) => item.status === 'ok').every((item) => item.input_tokens > 0 && item.output_tokens > 0), 'a successful call without token counts')
      const text = JSON.stringify(rows)
      check(!text.includes(PRIVATE_WORD) && !text.includes(ANSWER), 'the usage ledger stores prompts or answers')
      const providers = JSON.stringify(database.prepare('select * from llm_providers').all())
      for (const secret of secrets) check(!providers.includes(secret), 'a key is stored in clear text')
    } finally {
      database.close()
    }
  })

  await h.step('no key in any answer or log line, no user data in any request', async () => {
    check(answers.length > 50, `only ${answers.length} API answers were seen`)
    const log = readFileSync(h.server.logPath, 'utf8')
    for (const secret of secrets) {
      check(!answers.some((text) => text.includes(secret)), 'an API answer contains a key')
      check(!log.includes(secret), 'the server log contains a key')
    }
    check(!log.includes(PRIVATE_WORD) && !log.includes(ANSWER), 'the server log contains prompts or answers')
    for (const request of [...openai.requests, ...claude.requests]) {
      const sent = JSON.stringify([request.headers, request.body])
      check(!/\bpia\b|Pia Provider/i.test(sent), 'a request to a model endpoint names the user')
      check(!('user' in (request.body ?? {})) && !('metadata' in (request.body ?? {})), 'a request carries a user id')
    }
    for (const mock of [openai, claude, elsewhere]) await mock.close()
  })
}
