import { screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { renderWithProviders } from '@/test/render'

import { luckSentence, TriesCard, type Tries } from './TriesCard'

const tries = (overrides: Partial<Tries> = {}): Tries => ({ own: 1, earlier: 53, total: 54, origin: '', luck: { days: 251, sharpe: 1.2, lucky_sharpe: 2.27, spread: 'sampling' }, ...overrides })

describe('the tries of a strategy', () => {
  it('shows the result beside the best that so many worthless tries would reach by luck', () => {
    renderWithProviders(<TriesCard tries={tries()} kind="backtest" />)
    expect(screen.getByText('This strategy has been tried 54 times up to this report.')).toBeInTheDocument()
    expect(screen.getByText('1 in this backtest, 53 before')).toBeInTheDocument()
    expect(screen.getByText(/If 54 strategies without any merit were tried over the same 251 days, the best of them would show a Sharpe ratio of about 2\.27 by luck alone\. This result, 1\.20, is no better/)).toBeInTheDocument()
    expect(screen.getByText(/assumes independent tries\. Similar ones/)).toBeInTheDocument()
    expect(screen.getByText(/One result cannot show how far tries lie apart/)).toBeInTheDocument()
    expect(screen.getByText(/Backtests that a model runs in a conversation are not stored/)).toBeInTheDocument()
  })

  it('does not promise anything when the result is better than luck', () => {
    const text = luckSentence(81, { days: 400, sharpe: 3, lucky_sharpe: 2.1, spread: 'search' })
    expect(text).toContain('is better than that. It can still be luck')
  })

  it('says where the distance between the tries of a search comes from', () => {
    expect(luckSentence(81, { days: 400, sharpe: 3, lucky_sharpe: 2.1, spread: 'search' })).toContain('as far apart as the parameter sets of this search')
    renderWithProviders(<TriesCard tries={tries()} kind="search" />)
    expect(screen.getByText(/The results of this search are too few or all the same, which does not show how far tries lie apart/)).toBeInTheDocument()
  })

  it('says that few parameter sets make a poor yardstick', () => {
    const search = (own: number) => tries({ own, total: own, earlier: 0, luck: { days: 400, sharpe: 3, lucky_sharpe: 0.4, spread: 'search' } })
    const few = renderWithProviders(<TriesCard tries={search(6)} kind="search" />)
    expect(screen.getByText(/With only 6 of them, that distance is uncertain/)).toBeInTheDocument()
    few.unmount()
    renderWithProviders(<TriesCard tries={search(20)} kind="search" />)
    expect(screen.queryByText(/that distance is uncertain/)).not.toBeInTheDocument()
  })

  it('has nothing to correct at the first try, whatever the ratio', () => {
    renderWithProviders(<TriesCard tries={tries({ earlier: 0, total: 1, luck: { days: 251, sharpe: 1.2, lucky_sharpe: 0, spread: 'sampling' } })} kind="backtest" />)
    expect(screen.getByText('This strategy has been tried once up to this report.')).toBeInTheDocument()
    expect(screen.getByText('Nothing to compare yet')).toBeInTheDocument()
    expect(screen.getByText(/This was the first try/)).toBeInTheDocument()
  })

  it('names the origin of a fork, unknown earlier tries and a missing ratio', () => {
    renderWithProviders(<TriesCard tries={tries({ own: 9, earlier: null, total: 9, luck: null, origin: 'Forked from “Trend” (strategy 3, version 2).' })} kind="search" />)
    expect(screen.getByText('9 in this search, earlier tries are unknown, because it belongs to no saved strategy')).toBeInTheDocument()
    expect(screen.getByText('Forked from “Trend” (strategy 3, version 2). The tries of the original are not counted here.')).toBeInTheDocument()
    expect(screen.getByText(/has no Sharpe ratio to compare/)).toBeInTheDocument()
    expect(screen.queryByText(/assumes independent tries/)).not.toBeInTheDocument()
  })

  it('says for an old search that the number of days is not known, and for a walk-forward analysis that it is strict', () => {
    const { unmount } = renderWithProviders(<TriesCard tries={tries({ luck: { days: null, sharpe: 1, lucky_sharpe: 2, spread: 'search' } })} kind="search" />)
    expect(screen.getByText(/were tried over the same period/)).toBeInTheDocument()
    expect(screen.getByText(/measured among the parameter sets of this search/)).toBeInTheDocument()
    unmount()
    renderWithProviders(<TriesCard tries={tries()} kind="walk_forward" />)
    expect(screen.getByText(/makes the yardstick a strict one/)).toBeInTheDocument()
  })

  it('shows nothing for a report without a count', () => {
    renderWithProviders(<TriesCard tries={null} kind="backtest" />)
    expect(screen.queryByText('Skill or luck?')).not.toBeInTheDocument()
  })
})
