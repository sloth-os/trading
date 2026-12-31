# Web Client

A single-page application served by the API process. It uses the public HTTP API and nothing else. A script with an
API token can do the same, except for what no token may do ([09](09-security.md)): reading and changing model
providers, tokens and sessions, changing the user account, and administration.

## 1. Stack

Versions were resolved together on 2026-12-10 (`docs/research/06-web-stack-architecture.md` §1.3).

| Concern | Choice | Notes |
|---|---|---|
| Language, build | TypeScript 7, Vite 8, React 19 | `pnpm`; strict TypeScript |
| Routing | `react-router` 8 | client-side routes; the server falls back to `index.html`, also for a name with a dot that a browser opens as a page (`/markets/BRK.B`); other missing files are 404 |
| Server state | `@tanstack/react-query` 5 | one query key factory per resource; the event stream invalidates queries |
| API types | `openapi-typescript` + `openapi-fetch` | generated from the backend's OpenAPI document and checked in |
| Styling | Tailwind CSS 4 with design tokens as CSS variables | light and dark themes are both designed, not derived |
| Components | a small in-repo kit (button, input, select, dialog, tabs, table, toast, tooltip) on Radix primitives | no component framework lock-in |
| Charts | `lightweight-charts` 5 for every time series (candles, equity, drawdown); plain SVG/CSS for bars and heat maps | attribution shown as its licence requires |
| Markdown | `react-markdown` + `remark-gfm` | no raw HTML: model output is rendered safely |
| Tests | Vitest + Testing Library for units, Playwright for end-to-end flows against the demo provider and synthetic data | |

Not used in v1: a global client-state library (React context is enough for session, theme and the selected
account) and a form library. Internationalization is **deferred**: all interface text is English.

## 2. Application shell

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ ◧ SlothQuant   [search symbols…]        World ▾  Account ▾   🔔  user ▾     │
├───────────┬──────────────────────────────────────────────────────────────────┤
│ Dashboard │                                                                  │
│ Markets   │                         page content                             │
│ Trade     │                                                                  │
│ Simulator │                                                                  │
│ Strategies│                                                                  │
│ Backtests │                                                                  │
│ Bots      │                                                                  │
│ AI        │                                                  ┌─────────────┐ │
│ Settings  │                                                  │ Copilot     │ │
│ Admin     │                                                  │ (docked)    │ │
└───────────┴──────────────────────────────────────────────────┴─────────────┘ │
```

* The **world** and **account** selectors are global context: every market read and every trade applies to the
  selected world (live, or one of the user's replay worlds) and account. A persistent banner shows the virtual
  date of a replay world on every page; the clock controls are at the top of the Dashboard, Trade and Simulator
  worlds pages. While the worlds or accounts could not be loaded, the header says so, and neither the copilot nor the
  analyst sends anything: a question about a replay world would otherwise be answered from the live market (`SelectionError`).
* **Every browser tab has its own selection.** What is chosen in one tab never changes the account that a ticket in
  another tab trades; a new tab begins with the selection of the tab that was used last (`useLocalSetting` with
  `perTab`; the conversation in the copilot panel is kept in the same way, and so is that there is none). When the
  selected account or world has gone (closed or deleted elsewhere, a competition left), another one takes its place, a
  notice says which one, and the order ticket is emptied: what stood in it was meant for the other account. When it went
  while the tab was not loaded, nothing is said: the ticket is empty then, and header and ticket name the account.
* A data-mode badge shows `Live data (delayed)`, `Synthetic data` or `Demo AI` whenever those apply, and `Connecting to market data`
  after a start of the server until its sources have answered.
* While no source of prices answers, one sentence below the header of every page says so (`GET /meta`, asked every
  10 seconds then and every minute otherwise).
* An account that stands still (`03-simulator.md` §1) says why, and of when its figures are, on the pages Dashboard, Trade and Performance
  and on those of its bot and agent. The order ticket is closed; the list of accounts still offers reset and close. The
  event `market_mode` makes all queries stale.
* The copilot panel can be docked beside any page and receives the page's context (symbol, account, strategy). In a window
  narrower than 1280 px it covers a part of the page instead: it opens only on demand, and closes with Escape and when the page
  changes. Beside the page it takes 384 px of its width, so a page sets out its columns by the room it has itself, not by the
  width of the window (container `page`; `page-md:`, `page-lg:`, `page-xl:` and `page-2xl:` in place of `md:` to `2xl:`).
* The browser tab is named after what the page shows, the most specific part first (`Spring cup · Simulator · SlothQuant`), so
  that tabs, history and bookmarks can be told apart. The headings do it themselves (`PageHeader`, `SectionNav`, `usePageTitle`).
* On a narrow screen (below 768 px) the navigation opens as a drawer and the badges stand above the page. On a phone the
  world and account selectors take a second line of the header.
* A page that fails, or whose code cannot be loaded (connection lost, server updated), says so in its own place: the header, the
  navigation and the tabs of its section stay. When code is missing, *Try again* loads the whole page anew.
* A `401` does not sign the user out by itself: the client asks `GET /auth/me`, and that answer decides. A request that was under
  way while the browser signed in again carries the cookie of the replaced session; it is repeated once.
* After signing out, the next sign-in starts on the dashboard. After a session expired, the same user returns to
  the page they were on; another user starts on the dashboard.

## 3. Pages

| Area | Pages and what they do |
|---|---|
| Access | sign in, register (invite code when required); *Choose a new password*, the only page open after signing in with a temporary password |
| Dashboard | equity and day change of the selected account, equity curve (three months; the week, which has a point every five minutes, while a live account has fewer than five closes), positions, open orders, recent fills, watchlist with quotes, market clock, the automation that trades the account; for new users a card with first steps, ticked from what they have done, until they finish or dismiss it (preference `first_steps: false`, after which the card asks the server nothing) |
| Markets | symbol search; symbol page with candlestick chart (ranges, indicator overlays written in the strategy expression language), minute line of the latest session, quote panel, key figures with their source, headlines; watchlists; market overview; screener (universe, filter, rank and extra columns written in the expression language) |
| Trade | order ticket (market, limit, stop, stop-limit, trailing stop; quantity or notional; time in force; bracket take-profit / stop-loss) with a server-side preview of cost, fees and buying-power effect, the largest quantity that the rules of a competition allow, and at most one remark on the order (`03-simulator.md` §9); positions with close buttons; orders with status timeline and cancel/replace; fills; cash ledger; round-trip trades |
| Simulator | paper accounts (create, settings for commissions, slippage, margin and shorting, reset, deposit/withdraw); worlds (create a replay world from a start date or preset scenario, real or synthetic data; step, play at a speed, pause, run to a date); a page for each account with its positions, orders, fills, cash and performance, which stays readable after the account was closed; competitions (list, creation, joining with a code after reading the rules, and a page for each: rules, fairness note, clock, standings with the equity lines of the leaders and one's own, edit, leave, delete); performance report per account versus the benchmark, with the measured habits; leaderboard |
| Strategies | library with templates and the public gallery; editor with three synchronized views — **AI builder** (describe the idea, review the generated spec and its explanation), **form** (universe, parameters, indicators, entry/exit rules, sizing, risk) and **JSON**; live validation with issues linked to fields; version history; fork |
| Backtests | run form (symbols, period, capital, account kind, costs, benchmark); result page with metric tiles, the number of tries so far beside the Sharpe ratio that luck alone would show, equity versus benchmark, drawdown, monthly-returns heat map, trade list with markers on the price chart, per-symbol contribution, warnings; optimization runs with in-sample / out-of-sample table, parameter heat map and overfitting warnings; walk-forward analyses with the number of windows and runs shown while the form is filled in, a verdict in words, the joined out-of-sample curve, the table of windows and the path of each parameter |
| Bots | deployments of a strategy version on an account: status, last signals, run log, pause/resume |
| AI | copilot conversations (streaming text, visible tool calls, trade proposals to approve or reject), with an inbox for proposals; analyst reports (signal card with confidence and horizon, evidence, risks, what the price did afterwards, the data pack used) and their scorecard (per rating, stated against actual confidence, against always naming the more frequent direction; filters by horizon, model and world); trading agents (instructions, universe, schedule, autonomy level, risk limits, journal, run transcripts, pause); trials (*Repeat and compare*: form with the tokens it will take, progress, median and range, counts against the alternatives, one thin line per repetition, two trials over each other, list) |
| Settings | profile and password; **model providers** (presets, protocol, base URL with the effective request URL, key, model, connection test, capability check, default); API tokens with their end; sessions; the password again for a token, a new e-mail address and the password itself, with the reason; appearance, with the switch for remarks in the order ticket |
| Admin | users (role, status, token allowance, sessions, password reset) and invites (for one or many accounts, with the list of who used one), registration mode, shared model providers, their use per user and quotas, market-data source status, jobs, audit log with failed sign-ins. Resetting a password and giving the administrator role ask for the administrator's own |

Every long operation (backtest, optimization, analysis, trial) is a job, and a run of an agent is followed in the same
way: the page shows progress from the event stream and stays usable; results are addressable by URL.

## 4. Data flow

* `GET /stream` (Server-Sent Events) is opened once per tab after sign-in. Events are hints (`order`, `fill`,
  `account`, `world`, `job`, `quote`, `notification`, …; `07-api.md` §3): handlers update or invalidate
  the matching queries. REST stays the source of truth; on every reconnect the visible queries are refetched.
* An event refetches what it changes and what is on screen, nothing else: otherwise the pages of a class slow down the
  clock they watch.

  | Event | Refetched | Written from the event | Only marked: the next page that opens asks again |
  |---|---|---|---|
  | `quote`, the live world | values of the accounts that hold the symbol (detail, positions), the estimate of an open order ticket; nothing in a tab in the background until it is looked at again | the price in watchlists, on the symbol page and in the ticket | |
  | `world`, a replay | values of the accounts in that world (detail, positions, equity, performance, habits, order preview), its prices; unless it plays also the competition and its standings | the world in the list and in the header | lists of accounts |
  | `order`, `fill` | everything about that account | | lists of accounts |
  | `account` | everything about that account; with `listed` also the lists of accounts, the bots and the agents: they may have been paused, stopped or deleted with it | | lists of accounts |
  | `lists` | competitions, worlds, lists of accounts | | |
  | `notification` of a competition | competitions, worlds, accounts | | |
  | `market_mode`, `missed`, a reconnect | everything | | |

  The page that lists the accounts with their values refetches that list with each of these events while it is open. A
  world that is new, or an answer on its way from before the event, is asked for instead of written.
  A screen reader is told the price and the estimate of an order ticket once per symbol and ticket, and a refusal when it
  begins; figures that follow the prices are not in live regions there. The message of an estimate that failed stays
  until another answer has come. An order can be sent while its estimate is renewed: the simulator checks it again.
  `features/trade/freshness.test.ts` holds this table and compares it with what was refreshed when every event refetched
  whole resources.
* The events of one moment (25 ms) share one refetch. The next refetch of the same query follows after half a second at
  the earliest, and after three times what this one took, so a slow server is asked less often. The last event of a series
  always leads to a refetch, also when the first answer of a page that has just been opened is still on its way.
* The lines of a competition keep their colour while their member is among the leaders. The standings carry no identifiers
  of others, so members of the same name are told apart by their order only.
* The list of worlds and the list of accounts are one request each for the header and all pages (`lib/lists.ts`).
* A notification names its subject (`ref_type`, `ref_id`). Its title is a link to the page of that account, competition,
  bot, agent, proposal, analysis, backtest or optimization; following it marks the notice as read. A notice without a
  subject is plain text, and a subject that is gone gives the page of its kind that says so.
* Streaming POST responses (copilot, strategy builder) are read with `fetch` and a small SSE parser.
* Exact numbers (cash, quantities, fill prices) arrive as decimal strings and are formatted without converting
  through binary floats where precision matters; market data and analytics are plain numbers.
* All times are shown in the user's time zone with the exchange time zone available on hover; world times are
  visually distinguished from wall-clock times. When the clocks of the two zones differ, the zone is named: behind a
  single time (`22:00 GMT+1`), and once in the header of a table column (`Time (Berlin time)`, column flag `times`), in a second
  line where the column is narrow, instead of in every row. The notice of a replay world gives both clocks. A user in the exchange's zone sees no zone.
* A field for numbers (`NumberInput`) holds a decimal string and reads the comma too: as the decimal separator (`0,5`,
  `1.000,50`), and as a divider of groups when it stands where one belongs (`1,000`). When the field is left, it shows the number
  that is used.
* A field for a symbol (`SymbolInput`) lists the matches of the text as it stands, never those of an earlier text. Enter takes the
  marked one: the match chosen with the arrow keys or a moving mouse (one that rests where the list opens chooses nothing), else the
  symbol that was typed, else the first. While the search is still going on, Enter waits for the matches, and a second Enter takes
  the text as it was typed. Enter also counts when the keyboard goes on to another field meanwhile; only the search in the header
  forgets it then, because it would lead to another page. A field that adds to a list (`several`) can be filled without waiting:
  what is typed after Enter begins the next entry, and the last one is taken as it was typed.
* Fields for expressions (`ExpressionInput`, on `Textarea` with `grow`) wrap and grow with their text, so a rule is never cut
  off. For the keyboard they are one-line fields: Enter inserts the suggestion or submits the form, and a pasted line
  break becomes one space, so the character position in an error message stays right. They keep the role of a textarea
  (`textbox` with `aria-autocomplete`, `aria-controls` and `aria-activedescendant`); the number of suggestions is announced politely.
* When a refresh in the background fails, a page keeps its data and says so in one quiet line with the time of the data
  and a retry (`RefreshFailed` in `ui/`). Only a page without data shows the error in its place.
* The outcome of an action is announced wherever the user is by then: notices go through `announce`
  (`lib/mutations.ts`), because callbacks passed to `mutate` are dropped with their component. In a tab that nobody
  looks at, notices wait. They go when their user leaves, whatever ended the session (`onUserLeft` in
  `lib/session.tsx`), and so does a question that is still open: the next person must not read them.
* An action is sent when it is pressed or not at all. A browser that sees no network does not keep it for later (`networkMode:
  'always'` in `lib/query.ts`): an order would otherwise be placed hours afterwards without a word, and a server on the same
  computer could not be used without a network.
* An action that got no answer (connection lost, server failure, a proxy that gave up) may have been carried out. An
  answer that breaks off, or that a proxy gives in the server's place, counts as none (`apiFetch`). No notice claims
  that it failed: it says that there was no answer and that one has to look first (`ApiError.maybeDone`, used by
  `toast.error` and `ErrorState`). Before the notice appears, everything on the page is read again (`readAgain` in
  `lib/query.ts`), for at most three seconds, so it stands beside the state of now, and until then the button takes no
  second press. The same happens when the server refuses with 404 or 409: the page showed something that is no longer
  so. The requests of the session (sign-in, registration, a new password, sign-out, the deletion of the user account)
  follow the same rule and read the session first: when it shows that the action was carried out, it counts as done.
  In the simulator (closing a position, changing or canceling an order, moving cash, resetting an account, creating or
  joining something, moving a clock), when an account is registered, when a password is changed and wherever something
  is created that the page does not show (a bot, strategy, backtest, optimization, trial, analysis, agent, provider,
  token or invitation), the notice names what may have happened and where to look. Two places find out by themselves.
  The strategy editor compares: when the version on the server holds what stands in the editor, it was saved (the
  server stores a document in a form of its own, which the check of the document returns as `normalized`). The copilot
  looks for the message in its conversation: it is shown as sent, or as not sent, and only when nobody can tell it
  goes back into its field with the advice to look first.
* What was deleted elsewhere is recognized by a 404 (`isGone` in `lib/api/errors.ts`). Its page says that it does not
  exist any more, in place of data that would be old, and stops asking for it, also in the middle of a run
  (`pollWhile` in `lib/query.ts`). A form stays open with everything that was typed: a strategy or an agent that was
  deleted meanwhile is saved as a new one.
* Questions that carry a document are asked by POST as well (the estimate of an order, the check of a strategy, a plan, a screen, a
  test of a provider). They change nothing that one would have to look for (a test is noted with its provider), so without an answer
  they say only that the server could not be reached (`QUESTIONS` in `lib/api/client.ts` lists them; a new route of this kind has to
  be added there).
* An order that got no answer can be sent again: its `client_order_id` is remembered per account and ticket content for the
  browser tab, so submitting the same ticket again returns that order instead of placing a second one. The id is forgotten once
  the server has accepted or refused the order.
* The estimate in the order ticket is renewed with every new price and every minute without one: the market closes and the last
  trade gets older all the same. When it gets no answer, the ticket says that nothing has been submitted and asks again on request.
  From the moment an order is submitted until its outcome is known, the ticket keeps the estimate it was submitted with: a newer one
  would judge the order beside itself.
* The first chart of a symbol asks with `preliminary=true` and, while the answer says `loading`, again every two seconds.
  A sentence below the title says what is still to come; the view stays where the user left it when bars are replaced or
  added. The minute line waits until the splits are checked, because the same source answers one request at a time. The
  symbol page and the order ticket say *Loading the price…* while the first price of a symbol is on its way.
* An open strategy editor looks for a newer version saved elsewhere (every 20 seconds and when the window gets the
  focus) and offers to load it or to go on. Unsaved edits are set aside, not lost. When the strategy itself was deleted, the page
  says so; unsaved edits stay, and saving them creates a new strategy.
* The two long forms, the strategy editor and that of an agent, ask before a link, *Back* or a closed tab would lose
  what has not been saved (`useUnsavedGuard`).
* Back and Forward return to the place where the reader was: the page of a list, its filter and search text
  (`useKept`, `useCursorPagination`) and how far the page was scrolled (`useKeptPlace`). Each entry of the browser's
  history has its own, so a link that opens the same page once more starts afresh. It is kept in the memory of the
  tab, not in the address, and forgotten with a reload and when the user leaves. What belongs to the selected account
  carries its number in the name.
* An answer of the copilot that ends without a word says so, live and in the stored conversation.
* The registration page follows the mode of the server: when a request is refused because the mode was changed meanwhile, it
  asks for the invitation code or says that registration is closed.

## 5. Charts

Rules applied to every visualization:

* The form follows the job: candlesticks for price (a line where only closing prices are known, as in a backtest whose prices the
  server does not give any more, because the share has been split since or the server has changed to real prices), lines for equity and benchmark on **one** shared axis
  (indexed to the same starting value — never a second y-axis), an area below zero for drawdown, a single-hue
  sequential scale for the parameter heat map, a diverging scale with a neutral midpoint for monthly returns,
  stat tiles for headline numbers.
* A fixed categorical palette assigned in a fixed order (never cycled), validated for both themes against their
  surfaces; text always uses text colours, never series colours.
* Gains and losses are never encoded by colour alone: values carry a sign and an arrow. The up/down colour
  convention is a user preference (green-up/red-down or red-up/green-down).
* Thin marks, hairline grids, a legend whenever there are two or more series (lines that are read as a group, such as the
  repetitions of a trial, are thin and share one entry), crosshair and tooltip on every
  time series, and a table view of the underlying data for accessibility.
* New data does not move the view: a chart follows the newest bar only while that bar is visible.
* The steps of a value axis are as fine as its labels tell apart, so a small movement still has more than one label and no
  label appears twice.

## 6. Accessibility and quality

Keyboard-reachable controls with visible focus, semantic landmarks and labels, colour contrast checked in both
themes, reduced-motion respected, responsive layouts down to a phone of 360 px: no page is wider than the window, and
no table is wider than its card (`e2e/journeys/layout.mjs` checks every page at 360, 390, 640, 768, 820, 1280 and 1536 px in
both themes, and at 1280, 1366 and 1536 px beside the docked copilot, in a time zone with a long name, and that no two pages
have the same title). A table measures its own card, not the
screen: below 35 rem (`phoneBelow`: up to 45 rem for tables of many columns) it leaves out columns (`hideBelow`) and says the
important ones of them in a second line of a cell (`narrow`), such as quantity, price and profit of a position. When a table is
still too wide, its longest words break, which are mostly names and addresses without a space; short words and figures stay whole.
Only the comparison of the best parameters in and out of sample, the bars in an analysis, the data tables of the charts and the
heat maps (monthly returns, results of an optimization) scroll sideways in their card, and any table may on a screen narrower than 360 px.
Figures that do not fit a tile are set in smaller type, never cut off. Dates are written in one way, `Jan 2, 2020`, also in the sentences of the server (`day_text`); the form
`2020-01-02` stays with input fields, exports and the data pack of an analysis, which is shown as the model received it. Destructive or irreversible actions (account reset, world deletion, agent autonomy
`execute`) require confirmation. A dialog starts in the field it is about, also when it was opened from a menu, and a menu
that is longer than the window scrolls. An overlay gives the focus back to the control it was opened from (for a menu item: the
button of the menu; when the control is gone or disabled by then: the page), and a button that waits for an answer
keeps the focus and takes no second press; a double click sends a form once. When a row goes whose menu or button was used (a canceled
order, a removed condition), the focus goes to the row that takes its place (`keepPlace` in `ui/`), in some lists to the control that took it (`useKeptFocus`).
When the last row of a later page goes, the list goes back a page (`Pagination`). The menu of a row is called by the row's name, which every table with such
menus has to give (`rowLabel`). When the last page of a list takes away the button that led there, the focus goes to the way back, and the
other way round. When a change of page takes away the control that had the focus (the button of a form that led there), or follows a
link beside the page (navigation, account menu, notices), the focus goes to the content of the new page. What is shown only
once (a token, a code, a temporary password) and long forms do not close on Escape or a click beside them. Where something is
shown only once, no button has the focus at first: Enter pressed twice does not close it. Empty states explain what to do next; errors show the server's message, its
remarks on single fields and the error code.

## 7. Safety messaging

Simulated money, delayed or synthetic data, and machine-generated analysis are labelled where they appear, with
one short disclaimer in the footer: educational simulation, not investment advice.
