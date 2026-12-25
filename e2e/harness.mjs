// End-to-end harness: one backend process per journey (fresh data directory, synthetic market data, demo
// model, built web client), one Chromium, recorders for everything a browser reports as broken, and helpers
// the journeys share. Plain Node, no test framework.

import { spawn } from 'node:child_process'
import { closeSync, existsSync, mkdirSync, mkdtempSync, openSync, readFileSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

// Playwright is installed outside the repository; ESM `import` ignores NODE_PATH, `require` does not.
const { chromium } = createRequire(import.meta.url)('playwright')

export const REPO_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
export const API = '/api/v1'
export const PASSWORD = 'correct-horse-battery'

const BACKEND_DIR = join(REPO_ROOT, 'backend')
const READY_TIMEOUT_MS = 90_000
const STOP_TIMEOUT_MS = 20_000
/** Variables of the surrounding machine that must never reach the server under test. */
const FOREIGN_ENV = /^(ANTHROPIC_|OPENAI_|CLAUDE_|SQ_)/
/** Tables that set many figures side by side: on a phone or tablet, and beside the docked copilot, they scroll inside their card. */
const SCROLLING_TABLES = ['In-sample and out-of-sample results of the top candidates', 'Recent bars']

const sleep = (ms) => new Promise((done) => setTimeout(done, ms))

export class AssertionError extends Error {}

/** Fail the running step with `message` unless `condition` holds. */
export function check(condition, message) {
  if (!condition) throw new AssertionError(message)
}

const show = (value) => (typeof value === 'bigint' ? `${value} (1e-8 units)` : JSON.stringify(value))

export function checkEqual(actual, expected, what) {
  check(Object.is(actual, expected), `${what}: expected ${show(expected)}, got ${show(actual)}`)
}

/** Poll `probe` until it returns a truthy value, which is returned; fail with `what` after `timeoutMs`. */
export async function until(probe, what, { timeoutMs = 15_000, intervalMs = 200 } = {}) {
  const deadline = Date.now() + timeoutMs
  let last
  for (;;) {
    last = await probe()
    if (last) return last
    if (Date.now() > deadline) throw new AssertionError(`timed out after ${timeoutMs} ms waiting for ${what}`)
    await sleep(intervalMs)
  }
}

/** Exact decimal arithmetic on the API's decimal strings: a value becomes an integer count of 1e-8 units. */
const SCALE = 8
export function units(text) {
  const match = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(text))
  check(match, `not a decimal string: ${JSON.stringify(text)}`)
  const [, sign, whole, fraction = ''] = match
  check(fraction.length <= SCALE, `more than ${SCALE} decimal places: ${text}`)
  const value = BigInt(whole + fraction.padEnd(SCALE, '0'))
  return sign ? -value : value
}

export function sumUnits(texts) {
  return texts.reduce((total, text) => total + units(text), 0n)
}

/** How the client shows a decimal string of US dollars: `$1,234.50`, with a real minus sign. */
export function money(text) {
  const exact = units(text)
  const perCent = 10n ** BigInt(SCALE - 2)
  const cents = ((exact < 0n ? -exact : exact) + perCent / 2n) / perCent
  const digits = String(cents).padStart(3, '0')
  const whole = digits.slice(0, -2).replace(/\B(?=(\d{3})+$)/g, ',')
  return `${exact < 0n && cents > 0n ? '−' : ''}$${whole}.${digits.slice(-2)}`
}

/** A complete cash ledger (newest first): the amounts add up to `cash` and every running balance is right. */
export function checkLedger(entries, cash) {
  let balance = 0n
  for (const entry of entries.toReversed()) {
    balance += units(entry.amount)
    checkEqual(units(entry.balance_after), balance, `running balance of ledger entry ${entry.id} (${entry.kind})`)
  }
  checkEqual(balance, units(cash), 'the sum of the cash ledger against the cash balance')
}

function freePort() {
  return new Promise((done, fail) => {
    const probe = createServer()
    probe.once('error', fail)
    probe.listen(0, '127.0.0.1', () => {
      const { port } = probe.address()
      probe.close(() => done(port))
    })
  })
}

const running = new Set()
process.once('exit', () => {
  for (const server of running) server.killNow()
})
for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) {
  process.once(signal, () => {
    for (const server of running) server.killNow()
    process.exit(130)
  })
}

/** The backend under test. `stop()` then `start()` restarts it on the same data directory. */
export class Server {
  constructor({ workDir, staticDir, env = {} }) {
    this.workDir = workDir
    this.dataDir = join(workDir, 'data')
    this.logPath = join(workDir, 'server.log')
    this.staticDir = staticDir
    this.env = env
    this.child = null
    this.port = 0
    this.baseUrl = ''
  }

  /** Start the server and wait until it answers the health check. A restart keeps the port. */
  async start(extraEnv = {}) {
    check(!this.child, 'the server is already running')
    mkdirSync(this.dataDir, { recursive: true })
    this.port ||= await freePort()
    const port = this.port
    const inherited = Object.fromEntries(Object.entries(process.env).filter(([name]) => !FOREIGN_ENV.test(name)))
    const env = {
      ...inherited,
      SQ_ENV: 'test',
      SQ_MARKET_DATA_MODE: 'synthetic',
      SQ_DEMO_LLM_ENABLED: 'true',
      SQ_DATA_DIR: this.dataDir,
      SQ_STATIC_DIR: this.staticDir,
      ...this.env,
      ...extraEnv,
    }
    const log = openSync(this.logPath, 'a')
    // Its own process group, so that stopping reaches uvicorn behind `uv run` as well.
    const child = spawn('uv', ['run', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(port)], {
      cwd: BACKEND_DIR,
      env,
      detached: true,
      stdio: ['ignore', log, log],
    })
    closeSync(log)
    this.child = child
    this.exited = new Promise((done) => child.once('exit', done))
    child.once('exit', () => {
      running.delete(this)
      if (this.child === child) this.child = null
    })
    child.once('error', () => {})
    running.add(this)
    this.baseUrl = `http://127.0.0.1:${port}`
    try {
      await this.waitUntilReady(child)
    } catch (error) {
      await this.stop()
      throw error
    }
    return this.baseUrl
  }

  async waitUntilReady(child) {
    const deadline = Date.now() + READY_TIMEOUT_MS
    for (;;) {
      if (this.child !== child) throw new Error(`the server exited during start-up; last log lines:\n${this.logTail()}`)
      try {
        const response = await fetch(`${this.baseUrl}${API}/health`, { signal: AbortSignal.timeout(2_000) })
        if (response.ok) return
      } catch {
        // not listening yet
      }
      if (Date.now() > deadline) throw new Error(`the server was not ready after ${READY_TIMEOUT_MS} ms; last log lines:\n${this.logTail()}`)
      await sleep(150)
    }
  }

  /** Graceful stop (SIGTERM, then SIGKILL after a grace period). Returns whether the grace period sufficed. */
  async stop() {
    const child = this.child
    if (!child) return true
    let graceful = true
    this.signalGroup(child, 'SIGTERM')
    const timer = setTimeout(() => {
      graceful = false
      this.signalGroup(child, 'SIGKILL')
    }, STOP_TIMEOUT_MS)
    await this.exited
    clearTimeout(timer)
    return graceful
  }

  killNow() {
    if (this.child) this.signalGroup(this.child, 'SIGKILL')
  }

  signalGroup(child, signal) {
    try {
      process.kill(-child.pid, signal)
    } catch {
      // already gone
    }
  }

  logTail(lines = 40) {
    if (!existsSync(this.logPath)) return '(no log)'
    return readFileSync(this.logPath, 'utf8').trimEnd().split('\n').slice(-lines).join('\n')
  }
}

/** The browser's own log line for a response with an error status. */
function loadFailure(text) {
  const match = /Failed to load resource: the server responded with a status of (\d{3})/.exec(text)
  return match ? Number(match[1]) : null
}

/**
 * The one standing exception: the client asks "am I signed in?" on every page load and the answer for a
 * visitor is 401, which the browser logs.
 */
const SESSION_PROBE = {
  seen: 0,
  matches: (kind, text, url) => kind === 'console' && loadFailure(text) === 401 && URL.parse(url)?.pathname === `${API}/auth/me`,
}

/** What the browser reported as broken, attributed to the step that was running. */
class Problems {
  constructor() {
    this.items = []
    // The first match counts: announced responses come before the standing exception.
    this.allowances = [SESSION_PROBE]
  }

  record(kind, text, url = '') {
    for (const allowance of this.allowances) {
      if (allowance.matches(kind, text, url)) {
        allowance.seen += 1
        return
      }
    }
    this.items.push({ kind, text, url })
  }

  take() {
    const items = this.items
    this.items = []
    return items
  }
}

/**
 * One signed-in (or anonymous) browser session: a context, its page and an API client that acts with the
 * same session cookie.
 */
export class Actor {
  constructor(harness, name, context, page) {
    this.harness = harness
    this.name = name
    this.context = context
    this.page = page
    this.csrf = null
    /** API requests of the page without an answer yet; the event stream never gets a complete one. */
    this.pending = new Set()
    page.on('request', (request) => {
      // Loading a new page abandons what the old one asked, without an event for each request.
      if (request.isNavigationRequest()) this.pending.clear()
      const path = URL.parse(request.url())?.pathname ?? ''
      if (path.startsWith(`${API}/`) && path !== `${API}/stream`) this.pending.add(request)
    })
    for (const event of ['requestfinished', 'requestfailed']) page.on(event, (request) => this.pending.delete(request))
  }

  /**
   * Wait until the page has asked nothing for a moment. A step that ends or replaces the session starts here:
   * a request still under way would rightly be refused, and be reported as a problem.
   */
  async quiet() {
    let since = Date.now()
    await until(
      () => {
        if (this.pending.size > 0) since = Date.now()
        return Date.now() - since >= 300
      },
      `the page of ${this.name} to come to rest`,
      { intervalMs: 50 },
    )
  }

  get baseUrl() {
    return this.harness.server.baseUrl
  }

  async cookieHeader() {
    const cookies = await this.context.cookies(this.baseUrl)
    return cookies.map((cookie) => `${cookie.name}=${cookie.value}`).join('; ')
  }

  /**
   * Call the API as this actor: the session cookie plus the CSRF header and Origin on unsafe methods, or,
   * with `token`, a personal API token instead of the cookie. Returns `{ status, body, headers }`; never
   * throws on an error status.
   */
  async api(method, path, body, { token, query } = {}) {
    const url = new URL(`${API}${path}`, this.baseUrl)
    for (const [name, value] of Object.entries(query ?? {})) url.searchParams.set(name, String(value))
    const headers = { accept: 'application/json' }
    const unsafe = !['GET', 'HEAD', 'OPTIONS'].includes(method)
    if (token) {
      headers.authorization = `Bearer ${token}`
    } else {
      const cookie = await this.cookieHeader()
      if (cookie) headers.cookie = cookie
      if (unsafe) {
        headers.origin = this.baseUrl
        const csrf = cookie ? await this.csrfToken() : null
        if (csrf) headers['x-csrf-token'] = csrf
      }
    }
    if (body !== undefined) headers['content-type'] = 'application/json'
    const response = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), signal: AbortSignal.timeout(60_000) })
    const text = await response.text()
    let parsed = null
    if (text) {
      try {
        parsed = JSON.parse(text)
      } catch {
        parsed = text
      }
    }
    return { status: response.status, body: parsed, headers: response.headers }
  }

  /** The CSRF token of the actor's session; null without a valid session (the server then refuses by itself). */
  async csrfToken() {
    if (!this.csrf) {
      const me = await this.api('GET', '/auth/me')
      this.csrf = me.status === 200 ? me.body.csrf_token : null
    }
    return this.csrf
  }

  /** `api()` that insists on a success status and returns the body. */
  async call(method, path, body, options) {
    const response = await this.api(method, path, body, options)
    check(response.status >= 200 && response.status < 300, `${method} ${path} answered ${response.status}: ${JSON.stringify(response.body)}`)
    return response.body
  }

  get(path, query) {
    return this.call('GET', path, undefined, { query })
  }

  /** Every item of a paged list (`{ items, next_cursor }`). */
  async list(path, query = {}) {
    const items = []
    let cursor = null
    do {
      const page = await this.get(path, { limit: 200, ...query, ...(cursor ? { cursor } : {}) })
      items.push(...page.items)
      cursor = page.next_cursor
    } while (cursor)
    return items
  }

  /**
   * Events of the server-sent event stream that reach this actor while `during` runs (plus `settleMs`),
   * as `{ event, data }` objects.
   */
  async streamEvents(during, { settleMs = 1_500 } = {}) {
    const abort = new AbortController()
    const response = await fetch(`${this.baseUrl}${API}/stream`, { headers: { cookie: await this.cookieHeader(), accept: 'text/event-stream' }, signal: abort.signal })
    check(response.status === 200, `GET /stream answered ${response.status} for ${this.name}`)
    const events = []
    const reading = (async () => {
      const decoder = new TextDecoder()
      let buffer = ''
      try {
        for await (const chunk of response.body) {
          buffer += decoder.decode(chunk, { stream: true })
          let end
          while ((end = buffer.indexOf('\n\n')) >= 0) {
            const frame = buffer.slice(0, end)
            buffer = buffer.slice(end + 2)
            const event = { event: 'message', data: '' }
            for (const line of frame.split('\n')) {
              if (line.startsWith('event:')) event.event = line.slice(6).trim()
              else if (line.startsWith('data:')) event.data += line.slice(5).trim()
            }
            if (frame.startsWith(':') && !event.data) continue
            try {
              event.data = JSON.parse(event.data)
            } catch {
              // keep the text
            }
            events.push(event)
          }
        }
      } catch (error) {
        if (error.name !== 'AbortError') throw error
      }
    })()
    try {
      await during()
      await sleep(settleMs)
    } finally {
      abort.abort()
      await reading
    }
    return events
  }

  // --- what a person does in the browser -------------------------------------------------------------

  async goto(path) {
    await this.page.goto(this.baseUrl + path)
  }

  async register({ username, password = PASSWORD, displayName = '', inviteCode = null }) {
    const page = this.page
    await this.goto('/register')
    const form = page.getByRole('form', { name: 'Create an account' })
    await form.waitFor()
    if (inviteCode !== null) await form.getByLabel('Invitation code').fill(inviteCode)
    await form.getByLabel('User name').fill(username)
    if (displayName) await form.getByLabel('Display name').fill(displayName)
    await form.locator('input[name=password]').fill(password)
    await form.getByLabel('Repeat password').fill(password)
    await form.getByRole('button', { name: 'Create account' }).click()
    await page.getByRole('navigation', { name: 'Main' }).waitFor()
    this.csrf = null
  }

  /** Fill and send the sign-in form; the caller asserts what happens next. */
  async submitSignIn(username, password) {
    const form = this.page.getByRole('form', { name: 'Sign in' })
    await form.getByLabel('User name').fill(username)
    await form.getByLabel('Password').fill(password)
    await form.getByRole('button', { name: 'Sign in' }).click()
  }

  async signIn(username, password = PASSWORD) {
    await this.goto('/sign-in')
    await this.submitSignIn(username, password)
    await this.page.getByRole('navigation', { name: 'Main' }).waitFor()
    this.csrf = null
  }

  async signOut() {
    await this.quiet()
    await this.page.getByRole('button', { name: /^Account menu/ }).click()
    await this.page.getByRole('menuitem', { name: 'Sign out' }).click()
    await this.page.getByRole('form', { name: 'Sign in' }).waitFor()
    this.csrf = null
  }

  /** Advance a replay world by `steps` sessions through the API and wait until it has settled. */
  async stepWorld(worldId, steps = 1) {
    const { world } = await this.call('POST', `/worlds/${worldId}/step`, { steps })
    if (world.phase === 'idle') return world
    return until(
      async () => {
        const world = await this.get(`/worlds/${worldId}`)
        return world.phase === 'idle' ? world : null
      },
      `world ${worldId} to settle`,
    )
  }

  /** Full-page screenshot `<shots>/<journey>/<nn>-<name>.png`. */
  async shot(name) {
    return this.harness.shot(this.page, name)
  }

  /** What is cut off sideways: the page, a control of the header, a tile or, on a desktop screen, a table inside its card. */
  async layoutProblems() {
    return this.page.evaluate(async (scrolling) => {
      // After a change of the window size the page needs a frame to notice and one to draw.
      for (let frame = 0; frame < 2; frame += 1) await new Promise(requestAnimationFrame)
      const wider = (element) => element.scrollWidth - element.clientWidth
      const found = []
      for (const element of [document.documentElement, ...document.querySelectorAll('main')]) if (wider(element) > 0) found.push(`the page by ${wider(element)} px`)
      const header = [...(document.querySelector('header')?.querySelectorAll('a, button, input, li') ?? [])].filter((element) => element.checkVisibility())
      const boxes = header.map((element) => ({ element, name: element.getAttribute('aria-label') ?? element.textContent, box: element.getBoundingClientRect() }))
      boxes.forEach(({ element, name, box }, index) => {
        for (const other of boxes.slice(index + 1)) {
          const nested = element.contains(other.element) || other.element.contains(element)
          const across = Math.min(box.right, other.box.right) - Math.max(box.left, other.box.left)
          const down = Math.min(box.bottom, other.box.bottom) - Math.max(box.top, other.box.top)
          if (!nested && across > 1 && down > 1) found.push(`"${name}" of the header covers "${other.name}"`)
        }
        if (box.left < 0 || box.right > window.innerWidth) found.push(`"${name}" of the header is outside the window`)
      })
      for (const button of header) if (button.matches('button') && wider(button) > 0) found.push(`the content of "${button.getAttribute('aria-label') ?? button.textContent}" of the header sticks out by ${wider(button)} px`)
      for (const tile of document.querySelectorAll('main a, main dl > div')) {
        if (tile.checkVisibility() && getComputedStyle(tile).overflowX === 'visible' && wider(tile) > 1) found.push(`"${tile.innerText.slice(0, 40)}" by ${wider(tile)} px`)
      }
      for (const table of document.querySelectorAll('table')) {
        const by = wider(table.parentElement)
        const caption = table.caption?.textContent
        const roomy = (document.querySelector('main')?.clientWidth ?? 0) >= 1000 // as on a desktop screen without a docked panel
        if (table.checkVisibility() && by > 1 && (roomy || !scrolling.includes(caption))) found.push(`table "${caption}" by ${by} px`)
      }
      return found
    }, SCROLLING_TABLES)
  }

  async checkLayout(what) {
    const cut = await this.layoutProblems()
    check(cut.length === 0, `${what} does not fit its width: ${cut.join('; ')}`)
  }

  /**
   * Run `action`, during which this page is expected to receive an error response `status` from a URL
   * containing `urlPart` (for example a refused sign-in). The browser's log line for exactly that response
   * is not a problem; the step fails when the response does not come.
   */
  async expectingStatus(status, urlPart, action) {
    return this.harness.expectingStatus(status, urlPart, action)
  }
}

/** Everything one journey works with. Created by `openHarness()`, closed by `close()`. */
export class Harness {
  constructor({ journey, server, browser, shotsDir, workDir, log }) {
    this.journey = journey
    this.log = log
    this.server = server
    this.browser = browser
    this.shotsDir = shotsDir
    this.workDir = workDir
    this.problems = new Problems()
    this.steps = []
    this.contexts = []
    this.shotCount = 0
  }

  get baseUrl() {
    return this.server.baseUrl
  }

  /** A new browser context (its own cookies) with one page; `name` labels its problems. Without `timezoneId` it has the zone of the machine. */
  async actor(name, { colorScheme = 'light', viewport = { width: 1360, height: 900 }, timezoneId } = {}) {
    const context = await this.browser.newContext({ viewport, colorScheme, timezoneId, baseURL: this.baseUrl })
    context.setDefaultTimeout(15_000)
    this.contexts.push(context)
    const page = await context.newPage()
    this.watch(page, name)
    return new Actor(this, name, context, page)
  }

  watch(page, name) {
    const problems = this.problems
    page.on('console', (message) => {
      if (message.type() !== 'error') return
      const url = message.location().url ?? ''
      problems.record('console', `[${name}] ${message.text()}${url ? ` (${url})` : ''}`, url)
    })
    page.on('pageerror', (error) => problems.record('pageerror', `[${name}] ${error.message}`, page.url()))
    page.on('requestfailed', (request) => {
      const reason = request.failure()?.errorText ?? 'failed'
      // A request the page itself cancelled (navigation, a superseded preview, closing the event stream)
      // did not fail.
      if (reason === 'net::ERR_ABORTED') return
      problems.record('requestfailed', `[${name}] ${request.method()} ${request.url()}: ${reason}`, request.url())
    })
    page.on('response', (response) => {
      if (response.status() >= 500) problems.record('response', `[${name}] ${response.status()} ${response.request().method()} ${response.url()}`, response.url())
    })
  }

  async expectingStatus(status, urlPart, action) {
    const allowance = {
      seen: 0,
      matches: (kind, text, url) => kind === 'console' && loadFailure(text) === status && url.includes(urlPart),
    }
    this.problems.allowances.unshift(allowance)
    try {
      const result = await action()
      await until(() => allowance.seen > 0, `the expected ${status} from ${urlPart}`, { timeoutMs: 5_000, intervalMs: 50 })
      return result
    } finally {
      this.problems.allowances.splice(this.problems.allowances.indexOf(allowance), 1)
    }
  }

  /**
   * One named step. It fails when `action` throws (the journey stops there: later steps build on it) or
   * when the browser reported a problem while it ran (the journey goes on).
   */
  async step(name, action) {
    const started = Date.now()
    let error = null
    try {
      await action()
    } catch (caught) {
      error = caught
    }
    // Let late console messages of this step arrive before attributing problems.
    await sleep(50)
    const problems = this.problems.take()
    const result = { name, ok: !error && problems.length === 0, ms: Date.now() - started, error: error ? firstLine(error) : null, problems }
    this.steps.push(result)
    this.log(`${result.ok ? 'ok  ' : 'FAIL'} ${this.journey} › ${name} (${result.ms} ms)`)
    if (error) this.log(`       ${error instanceof AssertionError ? error.message : (error.stack ?? error.message)}`)
    for (const problem of problems) this.log(`       ${problem.kind}: ${problem.text}`)
    if (error) {
      await this.failureShots(name)
      throw new StepFailed(name, error)
    }
  }

  async failureShots(stepName) {
    let index = 0
    for (const page of this.contexts.flatMap((context) => context.pages())) {
      index += 1
      try {
        await page.screenshot({ path: join(this.shotsDir, `FAIL-${slug(stepName)}-${index}.png`), fullPage: true })
      } catch {
        // the page may be gone
      }
    }
  }

  async shot(page, name) {
    this.shotCount += 1
    const path = join(this.shotsDir, `${String(this.shotCount).padStart(2, '0')}-${slug(name)}.png`)
    // The shell scrolls inside its main area: a window as tall as the content shows all of it.
    const viewport = page.viewportSize()
    const hidden = await page.evaluate(() => Math.max(0, ...[...document.querySelectorAll('main')].map((main) => main.scrollHeight - main.clientHeight)))
    if (hidden > 0) await page.setViewportSize({ width: viewport.width, height: Math.min(viewport.height + hidden, 4_000) })
    // Charts draw on animation frames and toasts slide in: give the page a moment to come to rest.
    await page.waitForTimeout(400)
    await page.screenshot({ path, fullPage: true })
    if (hidden > 0) await page.setViewportSize(viewport)
    return path
  }

  /**
   * Stop the server and start it again on the same data directory and port, optionally with other settings
   * (`env`). `whileStopped(databasePath)` runs in between. Pages may stay open: the connections they lose
   * while the server is away are not problems.
   */
  async restartServer({ env = {}, whileStopped = null } = {}) {
    const lostConnection = {
      seen: 0,
      matches: (kind, text) => ['console', 'requestfailed'].includes(kind) && /net::ERR_(CONNECTION_\w+|EMPTY_RESPONSE|INCOMPLETE_CHUNKED_ENCODING|SOCKET_NOT_CONNECTED)/.test(text),
    }
    this.problems.allowances.unshift(lostConnection)
    try {
      check(await this.server.stop(), 'the server did not stop on SIGTERM while pages were open')
      if (whileStopped) await whileStopped(join(this.server.dataDir, 'slothquant.db'))
      await this.server.start(env)
      await sleep(200)
    } finally {
      this.problems.allowances.splice(this.problems.allowances.indexOf(lostConnection), 1)
    }
  }

  /** Close the browser and stop the server; the data directory and the server log are removed unless `keepData`. */
  async close({ keepData = false } = {}) {
    for (const context of this.contexts) await context.close().catch(() => {})
    await this.browser.close().catch(() => {})
    await this.server.stop()
    if (!keepData) rmSync(this.workDir, { recursive: true, force: true })
  }
}

export class StepFailed extends Error {
  constructor(step, cause) {
    super(`step "${step}" failed`, { cause })
    this.step = step
  }
}

function firstLine(error) {
  return String(error?.message ?? error).split('\n')[0]
}

function slug(text) {
  return text.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')
}

export function staticDir() {
  return resolve(process.env.E2E_STATIC_DIR || join(REPO_ROOT, 'frontend', 'dist'))
}

/** Where screenshots go: `E2E_SHOTS`, or a temporary directory that is kept after the run. */
let shotsRootDir = null
export function shotsRoot() {
  shotsRootDir ??= process.env.E2E_SHOTS ? resolve(process.env.E2E_SHOTS) : mkdtempSync(join(tmpdir(), 'slothquant-e2e-shots-'))
  return shotsRootDir
}

/**
 * Start a server and a browser for the journey `journey`.
 * `env`: extra environment variables for the server (settings are `SQ_*`); `log`: receives the output lines.
 */
export async function openHarness(journey, { env = {}, log = console.log } = {}) {
  const client = staticDir()
  if (!existsSync(join(client, 'index.html'))) {
    throw new Error(`no built web client in ${client}: run "pnpm build" in frontend/ or point E2E_STATIC_DIR at a build`)
  }
  const workDir = mkdtempSync(join(tmpdir(), `slothquant-e2e-${journey}-`))
  const shotsDir = join(shotsRoot(), journey)
  rmSync(shotsDir, { recursive: true, force: true })
  mkdirSync(shotsDir, { recursive: true })
  const server = new Server({ workDir, staticDir: client, env })
  await server.start()
  let browser
  try {
    browser = await chromium.launch()
  } catch (error) {
    await server.stop()
    throw error
  }
  return new Harness({ journey, server, browser, shotsDir, workDir, log })
}
