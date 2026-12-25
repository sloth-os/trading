// The AI features on the built-in demo model, without any key: copilot, trade proposals, analyst, strategy
// builder, trading agents in a replay world, and trials that repeat an agent.

import { DatabaseSync } from 'node:sqlite'

import { check, checkEqual, until } from '../harness.mjs'

const SYMBOL = 'SYN-ALFA'
const OTHER_SYMBOL = 'SYN-BYTE'
/** Wide enough that something in it rises, which is what the demo agent buys. */
const UNIVERSE = [SYMBOL, OTHER_SYMBOL, 'SYN-CHIP', 'SYN-BANK', 'SYN-FOOD', 'SYN-OILX']
const START = '2024-03-01'
const CASH = '100000'
const DEMO_MODEL = 'Demo model (not an LLM)'

export async function run(h) {
  const user = await h.actor('aria')
  const page = user.page
  const dialog = page.getByRole('dialog')
  const messages = page.getByRole('log', { name: 'Messages' })
  const proposalCard = (id) => page.getByRole('article', { name: `Trade proposal ${id}`, exact: true })
  let world = null
  let replayAccount = null
  let secondAccount = null
  let liveAccount = null
  let proposing = null
  let executing = null

  const select = async (kind, name) => {
    await page.getByRole('button', { name: new RegExp(`^${kind}: `) }).click()
    await page.getByRole('menuitemradio', { name }).or(page.getByRole('menuitem', { name })).first().click()
    await page.getByRole('button', { name: `${kind}: ${name}` }).waitFor()
  }
  const orders = (account) => user.list(`/accounts/${account.id}/orders`)
  const thread = () => user.get(`/chat/threads/${/\/ai\/copilot\/(\d+)/.exec(page.url())[1]}`)
  const send = async (text) => {
    await page.getByLabel('Message to the copilot').fill(text)
    await page.getByRole('button', { name: 'Send' }).click()
  }
  /** Send a message, wait until the history shows the finished turn and return the stored thread. */
  const ask = async (text) => {
    const answer = page.waitForResponse((response) => /\/chat\/threads\/\d+\/messages$/.test(response.url()))
    await send(text)
    await answer
    await page.waitForURL(/\/ai\/copilot\/\d+$/)
    await page.getByTestId('live-turn').waitFor({ state: 'hidden' })
    return thread()
  }
  /** The rows of a thread the way a model gets them back: turns alternate and every tool call has its result. */
  const checkWellFormed = (stored) => {
    const open = new Set()
    let previous = null
    for (const message of stored.messages) {
      if (message.role === 'user') check(open.size === 0 && (previous === null || previous.role === 'assistant'), 'a user message follows an unfinished turn')
      for (const part of message.parts) {
        if (part.type === 'tool_call') open.add(part.id)
        if (part.type === 'tool_result') check(open.delete(part.tool_call_id), `the result of an unknown call ${part.tool_call_id}`)
      }
      previous = message
    }
    check(open.size === 0, `${open.size} tool calls without a result`)
    checkEqual(previous.role, 'assistant', 'role of the last message')
    check(previous.stop_reason !== '' && previous.stop_reason !== 'tool_use', `the thread ends with the stop reason “${previous.stop_reason}”`)
  }
  const pendingProposals = () => user.list('/proposals', { status: 'pending' })
  const finishedRun = (agent, id) =>
    until(async () => {
      const item = await user.get(`/agents/${agent.id}/runs/${id}`)
      return item.status === 'running' ? null : item
    }, `run ${id} to finish`)

  await h.step('without a key the built-in demo model answers, and says so', async () => {
    await user.register({ username: 'aria', displayName: 'Aria' })
    world = await user.call('POST', '/worlds', { name: 'AI world', start: START, data_mode: 'synthetic' })
    replayAccount = await user.call('POST', '/accounts', { name: 'AI account', world_id: world.id, starting_cash: CASH })
    secondAccount = await user.call('POST', '/accounts', { name: 'Second account', world_id: world.id, starting_cash: CASH })
    liveAccount = await user.call('POST', '/accounts', { name: 'Live account', world_id: 1, starting_cash: CASH })
    await user.goto('/settings/providers')
    const demo = page.getByRole('table', { name: 'Model providers' }).getByRole('row').filter({ hasText: DEMO_MODEL })
    await demo.getByText('Demo', { exact: true }).waitFor()
    await demo.getByText('Scripted answers that never leave this server.', { exact: false }).waitFor()
    await page.getByRole('list', { name: 'Data sources' }).getByText('Demo AI').waitFor()
    checkEqual((await user.get('/llm/providers')).map((item) => item.demo).join(), 'true', 'providers of a new user')
    await user.shot('demo-provider')
    await user.checkLayout('model providers without an own provider')
  })

  await h.step('copilot: a streamed answer with a tool call that can be inspected', async () => {
    await user.goto('/ai/copilot')
    await select('World', 'AI world')
    await select('Account', 'AI account')
    const stream = page.waitForResponse((response) => /\/messages$/.test(response.url()))
    await send(`How is ${SYMBOL} doing?`)
    checkEqual((await stream).headers()['content-type'].split(';')[0], 'text/event-stream', 'type of the answer')
    await page.waitForURL(/\/ai\/copilot\/\d+$/)
    await page.getByTestId('live-turn').waitFor({ state: 'hidden' })
    const tool = messages.locator('details[data-tool=get_quotes]')
    await tool.getByText('Done', { exact: true }).waitFor()
    await tool.locator('summary').click()
    await tool.getByText('"SYN-ALFA"', { exact: false }).first().waitFor()
    await page.getByText('AI-generated', { exact: true }).waitFor()
    await page.getByText('Demo output', { exact: true }).waitFor()
    const stored = await thread()
    checkWellFormed(stored)
    // The answer quotes the price of the world the user looks at, not today's.
    const { quotes } = JSON.parse(stored.messages.flatMap((message) => message.parts).find((part) => part.type === 'tool_result' && part.name === 'get_quotes').content)
    const { bars } = await user.get('/market/bars', { symbol: SYMBOL, world_id: world.id, limit: 5 })
    check(Math.abs(Number(quotes[0].price ?? quotes[0].last) - bars.at(-1).c) < 0.01, `the copilot saw ${JSON.stringify(quotes[0])}, the last close of the world is ${bars.at(-1).c}`)
    await user.shot('copilot-answer')
    await user.checkLayout('a conversation')
  })

  await h.step('a request to trade becomes a proposal; nothing is traded before the approval', async () => {
    const stored = await ask(`Buy 10 ${SYMBOL}`)
    checkWellFormed(stored)
    const [proposal, ...more] = await pendingProposals()
    checkEqual(more.length, 0, 'further proposals')
    checkEqual(proposal.account_id, replayAccount.id, 'account of the proposal')
    await messages.getByRole('article', { name: `Trade proposal ${proposal.id}` }).getByText(`Buy 10 ${SYMBOL}`, { exact: true }).waitFor()
    // The card is loaded after the answer and pushes its end down.
    await until(() => messages.evaluate((log) => log.scrollHeight - log.scrollTop - log.clientHeight < 2), 'the end of the conversation in view')
    checkEqual((await orders(replayAccount)).length, 0, 'orders before the approval')
    await user.shot('proposal')

    // The approval counts for the proposal's own world and account, whatever is selected by then.
    await select('World', 'Live market')
    await user.goto('/ai/proposals')
    await proposalCard(proposal.id).getByText('AI account in AI world (simulated money)', { exact: true }).waitFor()
    await proposalCard(proposal.id).getByRole('button', { name: 'Approve and submit order' }).click()
    await page.getByText('Proposal approved').first().waitFor()
    const [order, ...others] = await orders(replayAccount)
    checkEqual(others.length, 0, 'further orders')
    checkEqual([order.symbol, order.side, Number(order.qty), order.source].join(), `${SYMBOL},buy,10,copilot`, 'the order')
    checkEqual((await orders(liveAccount)).length + (await orders(secondAccount)).length, 0, 'orders on the other accounts')
    await page.getByRole('radiogroup', { name: 'Which proposals to list' }).getByRole('radio', { name: 'All' }).click()
    await proposalCard(proposal.id).getByText(`Submitted as order #${order.id}`, { exact: false }).waitFor()
    await user.shot('proposal-approved')
    await user.stepWorld(world.id, 1)
    const filled = await user.get(`/accounts/${replayAccount.id}/orders/${order.id}`)
    checkEqual(filled.status, 'filled', 'status after the next session')
    check(Date.parse(filled.fills?.[0]?.ts ?? filled.closed_ts) < Date.parse('2024-12-31'), 'the order did not fill in the time of its world')
  })

  await h.step('a rejected proposal trades nothing', async () => {
    await user.goto('/ai/copilot')
    await select('World', 'AI world')
    await select('Account', 'AI account')
    await ask(`Buy 5 ${OTHER_SYMBOL}`)
    const [proposal] = await pendingProposals()
    const before = (await orders(replayAccount)).length
    await messages.getByRole('article', { name: `Trade proposal ${proposal.id}` }).getByRole('button', { name: 'Reject' }).click()
    await page.getByText('Proposal rejected').first().waitFor()
    await messages.getByRole('article', { name: `Trade proposal ${proposal.id}` }).getByText('Rejected', { exact: true }).waitFor()
    checkEqual((await orders(replayAccount)).length, before, 'orders after the rejection')
    await user.expectingStatus(409, '/approve', async () => {
      const status = await page.evaluate(async (id) => {
        const { csrf_token: token } = await (await fetch('/api/v1/auth/me')).json()
        return (await fetch(`/api/v1/proposals/${id}/approve`, { method: 'POST', headers: { 'X-CSRF-Token': token } })).status
      }, proposal.id)
      checkEqual(status, 409, 'approval of a rejected proposal')
    })
  })

  await h.step('a double click approves one order, not also the next one that moves up under the pointer', async () => {
    for (const symbol of ['SYN-CHIP', 'SYN-BANK']) await ask(`Buy 3 ${symbol}`)
    const before = (await orders(replayAccount)).map((order) => order.id)
    await user.goto('/ai/proposals')
    const approve = page.getByRole('article', { name: /^Trade proposal/ }).first().getByRole('button', { name: 'Approve and submit order' })
    await until(async () => (await approve.getAttribute('aria-disabled')) === null, 'the button to take clicks')
    const { x, y, width, height } = await approve.boundingBox()
    await page.mouse.click(x + width / 2, y + height / 2)
    // The pause of a slow double click: long enough for the next card to be there.
    await page.waitForTimeout(250)
    await page.mouse.click(x + width / 2, y + height / 2, { clickCount: 2 })
    await page.getByText('Proposal approved').first().waitFor()
    const placed = (await orders(replayAccount)).filter((order) => !before.includes(order.id))
    checkEqual(placed.length, 1, 'orders of the double click')
    const [waiting, ...more] = await pendingProposals()
    check(waiting && more.length === 0, 'the other proposal does not wait any more')
    await user.shot('one-of-two-approved')
    // The later steps find the account as it was.
    await user.call('DELETE', `/accounts/${replayAccount.id}/orders/${placed[0].id}`)
    await proposalCard(waiting.id).getByRole('button', { name: 'Reject' }).click()
    await page.getByText('Nothing waits for your decision').waitFor()
    await user.goto('/ai/copilot')
    await page.getByRole('list', { name: 'Conversations' }).getByRole('link').first().click()
    await page.waitForURL(/\/ai\/copilot\/\d+$/)
  })

  await h.step('an oversized order is refused by the risk limits, not proposed', async () => {
    // The account could pay for it, but it is more than a tenth of its equity.
    const stored = await ask(`Buy 200 ${SYMBOL}`)
    checkWellFormed(stored)
    const result = stored.messages.flatMap((message) => message.parts).findLast((part) => part.type === 'tool_result')
    checkEqual(JSON.parse(result.content).error?.code, 'risk_limit', 'answer of the trade tool')
    checkEqual((await pendingProposals()).length, 0, 'proposals')
    await user.shot('order-too-large')
  })

  await h.step('beside a page the copilot scrolls the conversation, not its message field', async () => {
    await user.goto('/markets')
    await page.getByRole('button', { name: 'Open Copilot' }).click()
    const panel = page.getByRole('complementary', { name: 'Copilot' })
    await panel.getByLabel('Conversation', { exact: true }).selectOption({ label: `Buy 5 ${OTHER_SYMBOL}` })
    const field = panel.getByLabel('Message to the copilot')
    const log = panel.getByRole('log', { name: 'Messages' })
    await until(() => log.evaluate((element) => element.scrollHeight > element.clientHeight && element.scrollHeight - element.scrollTop - element.clientHeight < 2), 'the end of a long conversation in view')
    const { y, height } = await field.boundingBox()
    check(y + height <= page.viewportSize().height, `the message field ends at ${y + height} pixels, below the window`)
    await user.shot('docked')
    await panel.getByRole('button', { name: 'Close Copilot' }).click()
    await panel.waitFor({ state: 'hidden' })
  })

  await h.step('Stop leaves a well-formed conversation that goes on', async () => {
    const pace = (milliseconds) => (path) => {
      const database = new DatabaseSync(path)
      try {
        checkEqual(Number(database.prepare(`update llm_providers set params = json_object('demo_chunk_delay_ms', ?) where protocol = 'demo'`).run(milliseconds).changes), 1, 'demo providers')
      } finally {
        database.close()
      }
    }
    await h.restartServer({ whileStopped: pace(200) })
    await user.goto('/ai/copilot')
    await send(`How is ${SYMBOL} doing?`)
    await page.getByTestId('live-turn').locator('details[data-tool=get_quotes]').getByText('Done', { exact: true }).waitFor()
    await until(async () => (await page.getByTestId('live-turn').innerText()).split('Done').at(-1).trim().length > 10, 'text after the tool call')
    await page.getByRole('button', { name: 'Stop' }).click()
    await messages.getByText('Stopped. Completed tool calls are kept.').waitFor()
    await until(async () => (await thread()).messages.at(-1).stop_reason === 'canceled', 'the stopped turn to be stored')
    checkWellFormed(await thread())
    await h.restartServer({ whileStopped: pace(0) })
    await page.reload()
    await messages.getByText('Stopped. Completed tool calls are kept.').waitFor()
    checkEqual(await messages.locator('details[data-tool]').count() > 0, true, 'the completed tool call is kept')
    await user.shot('stopped')
    const stored = await ask('Show my portfolio')
    checkWellFormed(stored)
    checkEqual(stored.messages.at(-1).stop_reason, 'end_turn', 'end of the next turn')
    await messages.locator('details[data-tool=get_account]').waitFor()
  })

  await h.step('the analyst writes a report as a job, with a signal and the data it used', async () => {
    await user.goto('/ai/analyst')
    await page.getByRole('main').getByRole('combobox', { name: /^Symbol/ }).fill(SYMBOL)
    await page.keyboard.press('Escape')
    await page.getByRole('radio', { name: /Position/ }).click()
    await page.getByRole('button', { name: 'Analyze' }).click()
    await page.waitForURL(/\/ai\/analyst\/\d+$/)
    await page.getByText(`Signal for ${SYMBOL}`).waitFor()
    await page.getByRole('heading', { name: /^Report/ }).getByText('AI-generated').waitFor()
    checkEqual(await page.getByText('Demo output', { exact: true }).count(), 2, 'demo labels (signal and report)')
    await page.getByText('Data used').waitFor()
    await user.shot('analysis')
    await user.checkLayout('an analysis')
    const analysis = await user.get(`/ai/analyses/${/(\d+)$/.exec(page.url())[1]}`)
    checkEqual([analysis.status, analysis.symbol, analysis.world_id].join(), `done,${SYMBOL},${world.id}`, 'the stored analysis')
    const now = (await user.get(`/worlds/${world.id}`)).now_ts
    check(Date.parse(analysis.as_of) <= Date.parse(now), `data as of ${analysis.as_of} in a world at ${now}`)
    check(!/202[5-9]-/.test(JSON.stringify(analysis.data_pack)), 'the data pack contains dates after the clock of the world')
    checkEqual((await user.get(`/jobs/${analysis.job_id}`)).status, 'done', 'status of the job')
    await user.goto('/ai/analyst')
    await page.getByRole('link', { name: SYMBOL }).first().waitFor()
  })

  await h.step('the scorecard follows the analyses as the clock of their world moves', async () => {
    const past = await user.call('POST', '/worlds', { name: 'Scorecard world', start: START, data_mode: 'synthetic' })
    const finishedAnalysis = (id) =>
      until(async () => {
        const item = await user.get(`/ai/analyses/${id}`)
        return ['queued', 'running'].includes(item.status) ? null : item
      }, `analysis ${id} to finish`)
    const asked = []
    for (const symbol of [SYMBOL, OTHER_SYMBOL, SYMBOL]) {
      const item = await user.call('POST', '/ai/analyses', { symbol, world_id: past.id })
      asked.push(await finishedAnalysis(item.id))
    }
    const card = (sessions) => user.get('/ai/analyses/scorecard', { sessions, world_id: past.id })
    await user.call('POST', `/worlds/${past.id}/step`, { steps: 4 })
    const early = await card(5)
    checkEqual([early.analyses, early.open, early.summary.measured].join(), '3,3,0', 'finished, open and measured before the fifth session is over')

    // Many sessions at once: what became due on the way is measured.
    await user.call('POST', `/worlds/${past.id}/step`, { steps: 20 })
    const measured = await until(async () => {
      const item = await card(21)
      return item.summary.measured === 3 ? item : null
    }, 'the analyses to be measured after 21 sessions')
    checkEqual([measured.summary.symbols, measured.open, (await card(63)).open].join(), '2,0,3', 'symbols, open after 21 and after 63 sessions')

    // Without dividends the return is the last close against the open of the next session.
    const followed = await user.get(`/ai/analyses/${asked[0].id}`)
    const outcome = followed.outcomes.find((item) => item.sessions === 5)
    const { bars } = await user.get('/market/bars', { symbol: SYMBOL, world_id: past.id, start: outcome.entry_day, end: outcome.exit_day })
    checkEqual(bars.length, 5, 'sessions of the first measurement')
    check(Math.abs(outcome.entry_price - bars[0].o) < 1e-6 && Math.abs(outcome.exit_price - bars.at(-1).c) < 1e-6, `measured ${JSON.stringify(outcome)}, the bars say ${bars[0].o} and ${bars.at(-1).c}`)
    check(outcome.symbol_return >= outcome.exit_price / outcome.entry_price - 1 - 1e-6, 'the return is below that of the price alone')
    check(followed.outcomes.find((item) => item.sessions === 63).symbol_return === null, 'a return from after the clock of the world')

    await user.goto(`/ai/analyst/${asked[0].id}`)
    await page.getByRole('table', { name: `Returns after the analysis of ${SYMBOL}` }).getByText(/Due after the close of/).waitFor()
    await user.shot('analysis-outcomes')
    await user.checkLayout('an analysis with its outcomes')
    await user.goto('/ai/analyst')
    await page.getByRole('link', { name: 'Scorecard', exact: true }).click()
    // The figures of the choice before make way while the next ones load, and both look alike: only the answer tells them apart.
    const answered = page.waitForResponse((response) => {
      const { pathname, searchParams } = new URL(response.url())
      return pathname.endsWith('/ai/analyses/scorecard') && searchParams.get('world_id') === String(past.id)
    })
    await page.getByRole('combobox', { name: 'World' }).selectOption({ label: 'Scorecard world' })
    await answered
    await page.getByText('Too few cases for a verdict').waitFor()
    const ratings = page.getByRole('table', { name: 'Returns by rating' })
    const numbers = await ratings.locator('tbody tr').evaluateAll((rows) => rows.map((row) => Number(row.cells[1].innerText)))
    checkEqual(numbers.join(), measured.summary.ratings.map((item) => item.count).join(), 'number of analyses by rating')
    await page.getByRole('radio', { name: '63 sessions' }).click()
    await page.getByText('Nothing measured yet').waitFor()
    await user.shot('scorecard')
    await user.checkLayout('the scorecard')
  })

  await h.step('the strategy builder writes a draft that validates and backtests', async () => {
    await user.goto('/strategies/new')
    await page.getByRole('tab', { name: 'AI builder' }).click()
    await page.getByLabel('Idea').fill(`Buy ${SYMBOL} when its 20 day average crosses above the 50 day average, sell on the opposite cross.`)
    await page.getByRole('button', { name: 'Generate draft' }).click()
    const draft = page.getByRole('region', { name: 'Draft' })
    await draft.getByText('AI-generated', { exact: true }).waitFor()
    await draft.getByText('Demo output', { exact: true }).waitFor()
    await draft.getByText('Valid', { exact: true }).waitFor()
    await user.shot('builder-draft')
    await draft.getByRole('button', { name: 'Accept into editor' }).click()
    await page.getByRole('complementary', { name: 'Validation results' }).getByText(/No problems|Valid/).first().waitFor()
    await user.shot('builder-accepted')
    await page.getByRole('button', { name: 'Save strategy' }).click()
    await page.waitForURL(/\/strategies\/\d+$/)
    await page.getByRole('link', { name: 'Run backtest' }).click()
    await page.getByRole('list', { name: 'Symbols to test' }).getByText(SYMBOL).waitFor()
    await page.getByRole('button', { name: 'Run backtest' }).click()
    await page.waitForURL(/\/backtests\/\d+$/)
    const id = /(\d+)$/.exec(page.url())[1]
    const backtest = await until(async () => {
      const item = await user.get(`/backtests/${id}`)
      return ['queued', 'running'].includes(item.status) ? null : item
    }, 'the backtest to finish', { timeoutMs: 60_000 })
    checkEqual(backtest.status, 'done', `status of the backtest (${backtest.error})`)
    await page.getByRole('region', { name: 'Key metrics' }).waitFor({ timeout: 30_000 })
  })

  /** Fill the form of a new agent; `limits` maps labels of risk fields to values. Returns the saved agent. */
  const createAgent = async ({ name, account, symbols, execute = false, limits = {} }) => {
    await user.goto('/ai/agents/new')
    const form = page.getByRole('form', { name: 'Agent' })
    await form.getByLabel('Name', { exact: false }).first().fill(name)
    await form.getByLabel(/^Paper account/).selectOption(String(account.id))
    await form.getByLabel('Instructions').fill('Follow the momentum of the universe and keep positions small.')
    for (const symbol of symbols) {
      await form.getByPlaceholder('Add a symbol').fill(symbol)
      await form.getByRole('button', { name: 'Add', exact: true }).click()
      await form.getByRole('list', { name: 'Universe symbols' }).getByText(symbol, { exact: true }).waitFor()
    }
    checkEqual(await form.getByLabel('Run after every N-th bar').inputValue(), '1', 'schedule in a replay world')
    checkEqual(await form.getByRole('radio', { name: /^Propose/ }).isChecked(), true, 'propose is preselected')
    if (execute) {
      await form.getByRole('radio', { name: /^Execute/ }).click()
      const question = page.getByRole('alertdialog').or(dialog)
      await question.getByText('Let this agent place orders by itself?').waitFor()
      await question.getByRole('button', { name: 'Keep “propose”' }).click()
      checkEqual(await form.getByRole('radio', { name: /^Propose/ }).isChecked(), true, 'propose is kept without the confirmation')
      await form.getByRole('radio', { name: /^Execute/ }).click()
      await question.getByRole('button', { name: 'Yes, allow it to execute' }).click()
      await form.getByText('This agent places orders without asking').waitFor()
    }
    for (const [label, value] of Object.entries(limits)) await form.getByLabel(label, { exact: false }).fill(value)
    await user.shot(`agent-form-${execute ? 'execute' : 'propose'}`)
    await form.getByRole('button', { name: /^(Save|Create)/ }).click()
    await page.waitForURL(/\/ai\/agents\/\d+$/)
    return user.get(`/agents/${/(\d+)$/.exec(page.url())[1]}`)
  }
  const runNow = async (agent) => {
    await user.goto(`/ai/agents/${agent.id}`)
    await page.getByRole('button', { name: 'Run now' }).click()
    await page.waitForURL(/\/runs\/\d+$/)
    return finishedRun(agent, /(\d+)$/.exec(page.url())[1])
  }
  /** Start an agent from its page; an executing agent asks once more. */
  const start = async (agent) => {
    await user.goto(`/ai/agents/${agent.id}`)
    await page.getByRole('button', { name: 'Start', exact: true }).click()
    if (agent.config.autonomy === 'execute') await page.getByRole('button', { name: 'Start agent' }).click()
  }

  /** The trial whose page is open, when it has ended. */
  const finishedTrial = () =>
    until(async () => {
      const trial = await user.get(`/agent-trials/${/trials\/(\d+)/.exec(page.url())[1]}`)
      return ['queued', 'running'].includes(trial.status) ? null : trial
    }, 'the trial to end', { timeoutMs: 60_000 })

  await h.step('an agent that proposes: run now leaves a decision, a journal note and a proposal', async () => {
    proposing = await createAgent({ name: 'Careful agent', account: secondAccount, symbols: UNIVERSE })
    checkEqual([proposing.status, proposing.config.autonomy].join(), 'paused,propose', 'a new agent')
    const result = await runNow(proposing)
    checkEqual(result.status, 'done', `status of the run (${result.error})`)
    const [proposal] = await pendingProposals()
    check(proposal, `the run made no proposal: ${result.summary}`)
    checkEqual([proposal.source_type, proposal.source_id].join(), `agent,agent:${proposing.id}:run:${result.id}`, 'origin of the proposal')
    checkEqual((await orders(secondAccount)).length, 0, 'orders of an agent that only proposes')
    await page.getByRole('list', { name: 'Proposals of this run' }).getByRole('article').waitFor()
    await page.getByText('AI-generated', { exact: true }).waitFor()
    await page.getByText('Demo output', { exact: true }).waitFor()
    await user.shot('agent-run-propose')
    await user.checkLayout('an agent run')
    await user.goto(`/ai/agents/${proposing.id}`)
    await page.getByRole('tab', { name: 'Journal' }).click()
    const notes = page.getByRole('list', { name: 'Journal notes' }).getByRole('listitem')
    await notes.first().waitFor()
    checkEqual(await notes.count(), 1, 'journal notes')
    await user.shot('agent-journal')
  })

  await h.step('an agent that executes needs an explicit confirmation and tags its orders with the run', async () => {
    executing = await createAgent({ name: 'Eager agent', account: secondAccount, symbols: UNIVERSE, execute: true })
    checkEqual([executing.status, executing.config.autonomy].join(), 'paused,execute', 'the new agent')
    const result = await runNow(executing)
    checkEqual(result.status, 'done', `status of the run (${result.error})`)
    checkEqual(result.order_ids.length, 1, `orders of the run: ${result.summary}`)
    const order = await user.get(`/accounts/${secondAccount.id}/orders/${result.order_ids[0]}`)
    checkEqual([order.source, order.source_ref].join(), `agent,agent:${executing.id}:run:${result.id}`, 'origin of the order')
    await page.getByRole('list', { name: 'Orders placed by this run' }).getByRole('listitem').waitFor()
    await user.shot('agent-run-execute')
  })

  await h.step('one automation per account: a second agent cannot start while the first is active', async () => {
    await start(executing)
    await page.getByText('Eager agent started').first().waitFor()
    await user.expectingStatus(409, `/agents/${proposing.id}/start`, async () => {
      await start(proposing)
      await page.getByText('Could not start the agent').first().waitFor()
    })
    await user.shot('automation-slot')
    checkEqual((await user.get(`/agents/${proposing.id}`)).status, 'paused', 'status of the second agent')
  })

  await h.step('an active agent runs with the clock of its world; paused it does not', async () => {
    const runs = () => user.list(`/agents/${executing.id}/runs`)
    const before = (await runs()).length
    await user.stepWorld(world.id, 2)
    const after = await runs()
    checkEqual(after.length, before + 2, 'runs after two sessions')
    const now = (await user.get(`/worlds/${world.id}`)).now_ts
    check(after.every((item) => item.status === 'done' && Date.parse(item.world_ts) <= Date.parse(now)), `runs: ${JSON.stringify(after.map((item) => [item.status, item.world_ts, item.error]))}`)
    const placed = await orders(secondAccount)
    check(placed.some((order) => order.status === 'filled'), 'no order of the agent was filled')
    check(placed.every((order) => order.source === 'agent' && after.some((item) => order.source_ref === `agent:${executing.id}:run:${item.id}`)), 'an order without its run')
    await user.goto(`/ai/agents/${executing.id}`)
    await user.shot('agent-active')
    await user.checkLayout('an agent')
    await page.getByRole('button', { name: 'Pause' }).click()
    await page.getByText('Eager agent paused').first().waitFor()
    await user.stepWorld(world.id, 1)
    checkEqual((await runs()).length, after.length, 'runs while the agent is paused')
    // The account is free again.
    await start(proposing)
    await page.getByText('Careful agent started').first().waitFor()
    await page.getByRole('button', { name: 'Pause' }).click()
    await page.getByText('Careful agent paused').first().waitFor()
  })

  await h.step('an order that breaks a risk limit is blocked by the server and shown in the run', async () => {
    // The demo rule sizes its orders by the order and position limits only: it runs into this one.
    const agent = await createAgent({ name: 'Bounded agent', account: replayAccount, symbols: UNIVERSE, execute: true, limits: { 'Gross leverage': '0.01' } })
    const before = (await orders(replayAccount)).length
    const result = await runNow(agent)
    checkEqual(result.status, 'done', `status of the run (${result.error})`)
    checkEqual(result.order_ids.length, 0, 'orders of the run')
    await page.getByRole('heading', { name: 'Blocked by risk limits' }).waitFor()
    await page.getByText(/Gross exposure would be [\d.]+ times equity; the limit is 0\.01/).first().waitFor()
    checkEqual((await orders(replayAccount)).length, before, 'orders of the account')
    await user.shot('agent-blocked')
  })

  await h.step('an agent is repeated over a generated market; the spread of the demo model is zero, and why', async () => {
    const mine = async () => JSON.stringify([(await user.list('/accounts')).map((item) => item.id), (await user.list('/worlds')).map((item) => item.id), await user.list(`/agents/${proposing.id}/runs`), await orders(secondAccount)])
    const before = await mine()
    await user.goto(`/ai/agents/${proposing.id}`)
    await page.getByRole('link', { name: 'Repeat and compare' }).click()
    await page.getByRole('radio', { name: 'Generated market' }).click()
    await page.getByLabel(/^Sessions/).fill('6')
    await page.getByLabel(/^A decision every/).fill('3')
    await page.getByLabel(/^Repetitions/).fill('2')
    const plan = page.getByRole('list', { name: 'Before you start' })
    await page.getByText('4: 2 repetitions of 2').waitFor()
    await plan.getByText(/^About [\d,]+ tokens: 4 runs/).waitFor()
    await plan.getByText(/In a trial it places them itself/).waitFor()
    await user.shot('trial-form')
    await user.checkLayout('the form of a trial')
    await page.getByRole('button', { name: 'Start the trial' }).click()
    await page.waitForURL(/\/ai\/agents\/trials\/\d+$/)
    const first = await finishedTrial()
    checkEqual([first.status, first.finished_repetitions, first.usage.runs].join(), 'done,2,4', `the trial (${first.error})`)
    checkEqual(JSON.stringify(first.results[0].curve), JSON.stringify(first.results[1].curve), 'the curves of the demo model')
    check(first.results[0].figures.trades > 0, 'the agent of the trial traded nothing')
    await page.getByText('The spread is zero because this is the demo model').waitFor()
    await page.getByRole('region', { name: 'Median and range of the repetitions' }).getByText(/in every repetition/).first().waitFor()
    checkEqual(await page.getByRole('table', { name: 'The agent against the alternatives' }).getByRole('row').count(), 3, 'rows of the alternatives')
    await page.getByRole('list', { name: 'Legend' }).getByText('Median of the repetitions').waitFor()
    await page.getByRole('row', { name: 'Open repetition 2' }).click()
    await dialog.getByText('Reports of the runs').waitFor()
    checkEqual(await dialog.getByRole('listitem').filter({ hasText: /^Run \d/ }).count(), 2, 'reports of a repetition')
    await user.shot('trial-repetition')
    await page.keyboard.press('Escape')
    await user.shot('trial')
    await user.checkLayout('a trial')

    // Another agent over the same prices, laid over the first one.
    await page.getByRole('button', { name: 'Go on', exact: true }).click()
    await page.getByText(new RegExp(`The same market as Trial ${first.id}`)).waitFor()
    await page.getByLabel(/^Repetitions/).fill('2')
    await page.getByRole('button', { name: 'Start the trial' }).click()
    await page.waitForURL(new RegExp(`/ai/agents/trials/\\d+\\?with=${first.id}$`))
    const second = await finishedTrial()
    checkEqual(JSON.stringify(second.alternatives.map((item) => item.curve)), JSON.stringify(first.alternatives.map((item) => item.curve)), 'the alternatives over the same market')
    await page.getByText('Both trials have the same median and the same range.').waitFor()
    await page.getByRole('table', { name: 'The two trials side by side' }).waitFor()
    await user.shot('trials-compared')
    await user.checkLayout('two trials')
    checkEqual(await mine(), before, 'accounts, worlds, runs and orders outside of the trials')

    await page.getByRole('button', { name: 'Delete', exact: true }).click()
    await page.getByRole('button', { name: 'Delete trial' }).click()
    await page.waitForURL(/\/ai\/agents\/trials$/)
    await page.getByRole('row', { name: `Open trial ${first.id}` }).waitFor()
    checkEqual((await user.list('/agent-trials')).map((item) => item.id).join(), String(first.id), 'trials after deleting one')
    await user.shot('trials')
  })

  await h.step('the usage report lists the calls of every feature', async () => {
    await user.goto('/settings/providers')
    await page.getByRole('heading', { name: 'By feature' }).waitFor()
    for (const label of ['Copilot', 'Analyst', 'Strategy builder', 'Trading agents']) await page.getByText(label, { exact: true }).last().waitFor()
    const { buckets, totals } = await user.get('/llm/usage')
    for (const feature of ['chat', 'analysis', 'strategy', 'agent']) {
      const requests = buckets.filter((bucket) => bucket.feature === feature).reduce((sum, bucket) => sum + bucket.requests, 0)
      check(requests > 0, `no usage of ${feature}`)
    }
    check(totals.input_tokens > 0 && totals.output_tokens > 0, 'the report counts no tokens')
    await user.shot('usage')
  })
}
