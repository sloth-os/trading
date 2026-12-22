#!/usr/bin/env node
// Runs end-to-end journeys, each against its own freshly started server.
//   node e2e/run.mjs                      every journey, two at a time
//   node e2e/run.mjs auth trading         the named journeys
//   node e2e/run.mjs --jobs 1 trading     one at a time, output as it happens

import { readdirSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { parseArgs } from 'node:util'

import { openHarness, shotsRoot, StepFailed } from './harness.mjs'

const JOURNEY_DIR = join(dirname(fileURLToPath(import.meta.url)), 'journeys')
const DEFAULT_JOBS = 2
const USAGE = 'usage: node e2e/run.mjs [--jobs N] [journey ...]'

function availableJourneys() {
  return readdirSync(JOURNEY_DIR)
    .filter((file) => file.endsWith('.mjs'))
    .map((file) => file.slice(0, -'.mjs'.length))
    .sort()
}

/**
 * Run one journey module on a fresh server. A module exports `run(harness)` and optionally `env`: extra
 * settings of the server, or an async function that returns them (for a journey that first starts a service
 * the server is told about).
 */
async function runJourney(name, log) {
  const started = Date.now()
  const outcome = { name, steps: 0, failed: 0, problems: 0, seconds: 0, ok: false, note: '' }
  let harness = null
  try {
    const journey = await import(pathToFileURL(join(JOURNEY_DIR, `${name}.mjs`)).href)
    const env = typeof journey.env === 'function' ? await journey.env() : journey.env
    harness = await openHarness(name, { env, log })
    try {
      await journey.run(harness)
    } catch (error) {
      if (!(error instanceof StepFailed)) throw error
      outcome.note = `stopped at "${error.step}"`
    }
  } catch (error) {
    outcome.note = `harness error: ${String(error?.message ?? error).split('\n')[0]}`
    log(`FAIL ${name} › ${error?.stack ?? error}`)
  }
  if (harness) {
    outcome.steps = harness.steps.length
    outcome.failed = harness.steps.filter((step) => !step.ok).length
    outcome.problems = harness.steps.reduce((count, step) => count + step.problems.length, 0)
  }
  outcome.ok = outcome.note === '' && outcome.failed === 0 && outcome.steps > 0
  if (harness) {
    await harness.close({ keepData: !outcome.ok })
    if (!outcome.ok) outcome.note += `${outcome.note ? '; ' : ''}server log and data kept in ${harness.workDir}`
  }
  outcome.seconds = (Date.now() - started) / 1000
  return outcome
}

/**
 * Run the journeys with at most `jobs` at a time; outcomes come back in the order of `names`. With several
 * jobs a journey's lines are printed together when it ends, so that two journeys never mix.
 */
async function runAll(names, jobs) {
  const outcomes = new Array(names.length)
  let next = 0
  const worker = async () => {
    while (next < names.length) {
      const index = next
      next += 1
      const lines = []
      const log = jobs === 1 ? console.log : (line) => lines.push(line)
      outcomes[index] = await runJourney(names[index], log)
      if (lines.length > 0) console.log(`${lines.join('\n')}\n`)
    }
  }
  await Promise.all(Array.from({ length: Math.min(jobs, names.length) }, worker))
  return outcomes
}

function printTable(outcomes) {
  const rows = [
    ['journey', 'steps', 'failed', 'problems', 'seconds', 'result'],
    ...outcomes.map((outcome) => [outcome.name, String(outcome.steps), String(outcome.failed), String(outcome.problems), outcome.seconds.toFixed(1), outcome.ok ? 'pass' : 'FAIL']),
  ]
  const widths = rows[0].map((_, column) => Math.max(...rows.map((row) => row[column].length)))
  const line = (row) => row.map((cell, column) => (column === 0 || column === 5 ? cell.padEnd(widths[column]) : cell.padStart(widths[column]))).join('  ').trimEnd()
  console.log(line(rows[0]))
  console.log(widths.map((width) => '-'.repeat(width)).join('  '))
  for (const row of rows.slice(1)) console.log(line(row))
  for (const outcome of outcomes) if (outcome.note) console.log(`${outcome.name}: ${outcome.note}`)
}

async function main() {
  let options
  try {
    options = parseArgs({ allowPositionals: true, options: { jobs: { type: 'string', default: String(DEFAULT_JOBS) } } })
  } catch (error) {
    console.error(`${error.message}\n${USAGE}`)
    return 2
  }
  const jobs = Number(options.values.jobs)
  if (!Number.isInteger(jobs) || jobs < 1) {
    console.error(`--jobs needs a positive whole number\n${USAGE}`)
    return 2
  }
  const available = availableJourneys()
  const requested = [...new Set(options.positionals)]
  const unknown = requested.filter((name) => !available.includes(name))
  if (unknown.length > 0) {
    console.error(`unknown journey: ${unknown.join(', ')} (available: ${available.join(', ')})\n${USAGE}`)
    return 2
  }
  const outcomes = await runAll(requested.length > 0 ? requested : available, jobs)
  printTable(outcomes)
  console.log(`screenshots: ${shotsRoot()}`)
  return outcomes.every((outcome) => outcome.ok) ? 0 : 1
}

process.exitCode = await main()
