import { render } from '@testing-library/react'
import { expect, it } from 'vitest'

import { PageHeader } from '@/ui'

import { usePageTitle } from './usePageTitle'

function Detail({ name }: { name: string | undefined }) {
  usePageTitle('detail', name)
  return null
}
function Section({ name }: { name: string }) {
  usePageTitle('section', name)
  return null
}

it('names the browser tab after the most specific thing on screen, and forgets what has left it', () => {
  const { rerender, unmount } = render(<><PageHeader title="Simulator" /><Section name="Competitions" /><Detail name={undefined} /></>)
  expect(document.title).toBe('Competitions · Simulator · SlothQuant')
  rerender(<><PageHeader title="Simulator" /><Section name="Competitions" /><Detail name="Spring cup" /></>)
  expect(document.title).toBe('Spring cup · Simulator · SlothQuant')
  rerender(<><PageHeader title="Simulator" /><Section name="Accounts" /></>)
  expect(document.title).toBe('Accounts · Simulator · SlothQuant')
  rerender(<PageHeader key="next page" title={<b>AAPL</b>} name="AAPL Apple Inc." />)
  expect(document.title).toBe('AAPL Apple Inc. · SlothQuant')
  unmount()
  expect(document.title).toBe('SlothQuant')
})
