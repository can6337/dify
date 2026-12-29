import { page, userEvent } from 'vite-plus/test/browser'
import { render } from 'vitest-browser-react'
import { ResourceCard, ResourceCardLink, ResourceCardTitle } from '..'
import { WindowedCardGrid } from '../windowed-grid'

function Catalog({
  count = 241,
  narrow = false,
  header = 56,
}: {
  count?: number
  narrow?: boolean
  header?: number
}) {
  return (
    <div
      data-testid="viewport"
      style={{ width: narrow ? 320 : 960, height: 390, overflowY: 'auto' }}
    >
      <div style={{ height: header }} />
      <WindowedCardGrid aria-label="Projects">
        {Array.from({ length: count }, (_, i) => (
          <ResourceCard key={i}>
            <ResourceCardLink href={`#item-${i}`}>
              <ResourceCardTitle>Project {i + 1}</ResourceCardTitle>
            </ResourceCardLink>
          </ResourceCard>
        ))}
      </WindowedCardGrid>
    </div>
  )
}

it('bounds a cached catalog and keeps its last partially filled row reachable after reflow', async () => {
  await page.viewport(1100, 650)
  const screen = await render(<Catalog />)
  const viewport = screen.getByTestId('viewport').element()
  const list = screen.getByRole('list', { name: 'Projects' }).element()
  const last = screen.getByRole('listitem', { name: 'Project 241', exact: true })
  const distanceFromBottom = () =>
    Math.abs(
      last.element().getBoundingClientRect().bottom - viewport.getBoundingClientRect().bottom,
    )
  await expect.element(last).toHaveAttribute('aria-posinset', '241')
  await expect.element(last).toHaveAttribute('aria-setsize', '241')
  expect(list.querySelectorAll('a').length).toBeLessThan(50)
  const wideHeight = viewport.scrollHeight
  viewport.scrollTop = wideHeight
  await expect.poll(distanceFromBottom).toBeLessThan(1)
  await screen.rerender(<Catalog narrow />)
  await expect.poll(() => viewport.scrollHeight).toBeGreaterThan(wideHeight * 2)
  viewport.scrollTop = viewport.scrollHeight
  await expect.poll(distanceFromBottom).toBeLessThan(1)
  expect(list.querySelectorAll('a').length).toBeLessThan(20)
})

it('keeps keyboard focus and the adjacent tab stop when a row leaves the visible window', async () => {
  const screen = await render(<Catalog narrow />)
  const viewport = screen.getByTestId('viewport').element()
  const entry = (n: number) => screen.getByRole('link', { name: `Project ${n}`, exact: true })
  viewport.scrollTop = viewport.scrollHeight / 2
  await expect.element(entry(121)).toBeInTheDocument()
  entry(121).element().focus()
  viewport.scrollTop = 0
  await expect.element(entry(2)).toBeInTheDocument()
  await expect.element(entry(121)).toHaveFocus()
  await userEvent.keyboard('{Tab}')
  await expect.element(entry(122)).toHaveFocus()
  await userEvent.keyboard('{Shift>}{Tab}{/Shift}')
  await expect.element(entry(121)).toHaveFocus()
})

it('keeps the active card mounted when the next page makes the list large', async () => {
  const screen = await render(<Catalog count={30} narrow />)
  const entry = screen.getByRole('link', { name: 'Project 29', exact: true })
  const link = entry.element()
  const viewport = screen.getByTestId('viewport').element()
  link.focus()
  const before = viewport.scrollTop
  expect(before).toBeGreaterThan(0)
  await screen.rerender(<Catalog count={60} narrow />)
  await expect.element(link).toHaveFocus()
  expect(viewport.scrollTop).toBe(before)
  await userEvent.keyboard('{Tab}')
  await expect.element(screen.getByRole('link', { name: 'Project 30', exact: true })).toHaveFocus()
})

it('fills the viewport when a long starred section above the list disappears without scrolling', async () => {
  const screen = await render(<Catalog header={1600} narrow />)
  const entry = screen.getByRole('link', { name: 'Project 2', exact: true })
  const viewport = screen.getByTestId('viewport').element()
  await screen.rerender(<Catalog narrow />)
  expect(viewport.scrollTop).toBe(0)
  await expect.element(entry).toBeInTheDocument()
  expect(entry.element().getBoundingClientRect().top).toBeLessThan(
    viewport.getBoundingClientRect().bottom,
  )
})
