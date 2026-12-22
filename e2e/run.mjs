#!/usr/bin/env node
// Runs end-to-end journeys, each against its own freshly started server.
//   node e2e/run.mjs                 every journey
//   node e2e/run.mjs auth trading    the named journeys

import { readdirSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

import { openHarness, shotsRoot, StepFailed } from './harness.mjs'

const JOURNEY_DIR = join(dirname(fileURLToPath(import.meta.url)), 'journeys')

function availableJourneys() {
  return readdirSync(JOURNEY_DIR)
    .filter((file) => file.endsWith('.mjs'))
    .map((file) => file.slice(0, -'.mjs'.length))
    .sort()
}

/** Run one journey module (`export const env?`, `export async function run(harness)`) on a fresh server. */
async function runJourney(name) {
  const started = Date.now()
  const outcome = { name, steps: 0, failed: 0, problems: 0, seconds: 0, ok: false, note: '' }
  let harness = null
  try {
    const journey = await import(pathToFileURL(join(JOURNEY_DIR, `${name}.mjs`)).href)
    harness = await openHarness(name, { env: journey.env ?? {} })
    try {
      await journey.run(harness)
    } catch (error) {
      if (!(error instanceof StepFailed)) throw error
      outcome.note = `stopped at "${error.step}"`
    }
  } catch (error) {
    outcome.note = `harness error: ${String(error?.message ?? error).split('\n')[0]}`
    console.log(`FAIL ${name} › ${error?.stack ?? error}`)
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

function printTable(outcomes) {
  const rows = [
    ['journey', 'steps', 'failed', 'problems', 'seconds', 'result'],
    ...outcomes.map((outcome) => [outcome.name, String(outcome.steps), String(outcome.failed), String(outcome.problems), outcome.seconds.toFixed(1), outcome.ok ? 'pass' : 'FAIL']),
  ]
  const widths = rows[0].map((_, column) => Math.max(...rows.map((row) => row[column].length)))
  const line = (row) => row.map((cell, column) => (column === 0 || column === 5 ? cell.padEnd(widths[column]) : cell.padStart(widths[column]))).join('  ')
  console.log('')
  console.log(line(rows[0]))
  console.log(widths.map((width) => '-'.repeat(width)).join('  '))
  for (const row of rows.slice(1)) console.log(line(row))
  for (const outcome of outcomes) if (outcome.note) console.log(`${outcome.name}: ${outcome.note}`)
}

async function main() {
  const available = availableJourneys()
  const requested = process.argv.slice(2)
  const unknown = requested.filter((name) => !available.includes(name))
  if (unknown.length > 0) {
    console.error(`unknown journey: ${unknown.join(', ')} (available: ${available.join(', ')})`)
    return 2
  }
  const outcomes = []
  for (const name of requested.length > 0 ? requested : available) outcomes.push(await runJourney(name))
  printTable(outcomes)
  console.log(`screenshots: ${shotsRoot()}`)
  return outcomes.every((outcome) => outcome.ok) ? 0 : 1
}

process.exitCode = await main()
