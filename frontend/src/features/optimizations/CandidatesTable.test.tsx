import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { renderWithProviders } from '@/test/render'

import { CandidatesTable } from './CandidatesTable'
import { weakerOutOfSample } from './search'
import type { Trial } from './types'

const best: Trial = {
  params: { fast: 10, slow: 50 },
  objective: 1.82,
  eligible: true,
  in_sample: { total_return: 0.42, sharpe: 1.82, max_drawdown: -0.12, trades: 38 },
  out_of_sample: { total_return: -0.03, sharpe: 0.21, max_drawdown: -0.09, trades: 9 },
}
const second: Trial = {
  params: { fast: 20, slow: 100 },
  objective: 1.1,
  eligible: true,
  in_sample: { total_return: 0.2, sharpe: 1.1, max_drawdown: -0.1, trades: 31 },
  out_of_sample: { total_return: 0.07, sharpe: 0.95, max_drawdown: -0.05, trades: 8 },
}
const thin: Trial = { params: { fast: 5, slow: 200 }, objective: 0.4, eligible: false, in_sample: { total_return: 0.01, sharpe: 0.4, max_drawdown: -0.02, trades: 2 }, out_of_sample: null }

describe('CandidatesTable', () => {
  it('sets in-sample beside out-of-sample results and flags sets that fall apart on unseen data', async () => {
    const onApply = vi.fn()
    renderWithProviders(<CandidatesTable rows={[best, second, thin]} objective="calmar" inSample={['2019-01-01', '2022-06-30']} outOfSample={['2022-07-01', '2023-12-31']} benchmark={{ in_sample: 0.3, out_of_sample: 0.11 }} onApply={onApply} />)
    const table = screen.getByRole('table', { name: 'In-sample and out-of-sample results of the top candidates' })
    expect(within(table).getByRole('columnheader', { name: /In sample Jan 1, 2019 to Jun 30, 2022/ })).toBeInTheDocument()
    expect(within(table).getByRole('columnheader', { name: /Out of sample Jul 1, 2022 to Dec 31, 2023/ })).toBeInTheDocument()
    expect(within(table).getByRole('columnheader', { name: 'Calmar ratio (in sample)' })).toBeInTheDocument()

    const rows = within(table).getAllByRole('row').slice(2)
    const first = rows[0] as HTMLElement
    expect(first).toHaveTextContent('Best')
    expect(first).toHaveTextContent('fast = 10, slow = 50')
    expect(first).toHaveTextContent('+42.00%')
    expect(first).toHaveTextContent('\u25B2')
    expect(first).toHaveTextContent('\u22123.00%')
    expect(first).toHaveTextContent('\u25BC')
    expect(first).toHaveTextContent('1.82')
    expect(first).toHaveTextContent('0.21')
    expect(first).toHaveTextContent('Weaker out of sample')

    expect(rows[1]).not.toHaveTextContent('Weaker out of sample')
    expect(rows[1]).toHaveTextContent('+7.00%')
    expect(rows[2]).toHaveTextContent('Too few trades')
    expect(rows[2]).toHaveTextContent('Not evaluated')
    expect(rows[3]).toHaveTextContent('Benchmark, bought and held')
    expect(rows[3]).toHaveTextContent('+30.00%')
    expect(rows[3]).toHaveTextContent('+11.00%')

    await userEvent.setup().click(within(rows[1] as HTMLElement).getByRole('button', { name: 'Apply fast = 20, slow = 100' }))
    expect(onApply).toHaveBeenCalledWith(1, second)
  })

  it('does not repeat the objective when the samples already show it', () => {
    renderWithProviders(<CandidatesTable rows={[best]} objective="sharpe" />)
    expect(screen.queryByRole('columnheader', { name: /\(in sample\)/ })).not.toBeInTheDocument()
    expect(screen.getAllByRole('columnheader', { name: 'Sharpe' })).toHaveLength(2)
  })

  it('explains an empty result and judges weakness by the Sharpe ratio', () => {
    renderWithProviders(<CandidatesTable rows={[]} objective="cagr" />)
    expect(screen.getByText('No candidate')).toBeInTheDocument()
    expect(weakerOutOfSample(best)).toBe(true)
    expect(weakerOutOfSample(second)).toBe(false)
    expect(weakerOutOfSample(thin)).toBe(false)
  })
})
