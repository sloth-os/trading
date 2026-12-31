import { screen } from '@testing-library/react'
import { expect, it } from 'vitest'

import { renderRoutes } from '@/test/render'

import { TrialsTable } from './OptimizationPage'
import type { Trial } from './types'

const trial: Trial = { params: { fast: 10 }, objective: 1.82, eligible: true, in_sample: { total_return: 0.41, sharpe: 1.82, max_drawdown: -0.12, trades: 24 }, out_of_sample: null }

it.each([
  { objective: 'sharpe', headers: ['Rank', 'Parameters', 'Sharpe ratio', 'Return', 'Max drawdown', 'Trades'] },
  { objective: 'total_return', headers: ['Rank', 'Parameters', 'Total return', 'Sharpe', 'Max drawdown', 'Trades'] },
  { objective: 'calmar', headers: ['Rank', 'Parameters', 'Calmar ratio', 'Return', 'Sharpe', 'Max drawdown', 'Trades'] },
])('shows every statistic of the trials once when the objective is $objective', ({ objective, headers }) => {
  renderRoutes([{ path: '/', element: <TrialsTable trials={[trial]} objective={objective} onApply={() => {}} /> }])
  const shown = screen.getAllByRole('columnheader').map((cell) => cell.textContent?.replace(/, not sorted.*/, '').trim())
  expect(shown.filter((label) => label && label !== 'Actions')).toEqual(headers)
})
