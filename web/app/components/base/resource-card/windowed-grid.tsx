import type { AriaAttributes, Key, ReactElement, ReactNode, SyntheticEvent } from 'react'
import { Fragment, useLayoutEffect, useState } from 'react'
import { ResourceCardGrid } from '.'
import { ResourceCardPositionContext } from './grid'

const OVERSCAN_ROWS = 2
const FULL_GRID_LIMIT = 30

type Layout = {
  columns: number
  first: number
  end: number
  pitch: number
  gap: number
}

function scrollParent(grid: HTMLElement) {
  let ancestor = grid.parentElement
  while (ancestor) {
    const { overflowY } = getComputedStyle(ancestor)
    if (overflowY === 'auto' || overflowY === 'scroll') return ancestor
    ancestor = ancestor.parentElement
  }
  return null
}

function useGridLayout(grid: HTMLElement | null, large: boolean) {
  // Probe just one card on a cached mount. Keep existing cards intact as a short list grows.
  const [layout, setLayout] = useState<Layout | null | undefined>(large ? undefined : null)
  useLayoutEffect(() => {
    if (!grid) return
    const viewport = scrollParent(grid)
    const scrollTarget = viewport ?? window
    const measure = () => {
      const card = grid.firstElementChild
      if (!card) return
      const { height, top: cardTop } = card.getBoundingClientRect()
      // If layout isn't available, keep the whole list usable until the next resize.
      if (!height) {
        setLayout(null)
        return
      }
      const style = getComputedStyle(grid)
      // Let the actual auto-fill tracks account for padding, scrollbars and zoom.
      const columns = style.gridTemplateColumns.split(' ').length
      const gap = Number.parseFloat(style.rowGap) || 0
      const pitch = height + gap
      // A preceding section can collapse without resizing this grid or firing a scroll event.
      const top = Math.max(0, (viewport?.getBoundingClientRect().top ?? 0) - cardTop)
      const visibleHeight = viewport?.clientHeight ?? window.innerHeight
      const first = Math.max(0, Math.floor(top / pitch) - OVERSCAN_ROWS)
      const end = Math.ceil((top + visibleHeight) / pitch) + OVERSCAN_ROWS
      setLayout((previous) =>
        previous?.columns === columns &&
        previous.pitch === pitch &&
        previous.gap === gap &&
        previous.first === first &&
        previous.end === end
          ? previous
          : { columns, first, end, pitch, gap },
      )
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(grid)
    if (viewport) observer.observe(viewport)
    else window.addEventListener('resize', measure)
    scrollTarget.addEventListener('scroll', measure)
    return () => {
      observer.disconnect()
      scrollTarget.removeEventListener('scroll', measure)
      if (!viewport) window.removeEventListener('resize', measure)
    }
  }, [grid])
  return layout
}

type Slot = number | { start: number; height: number }

function cardSlots(count: number, layout: Layout | null | undefined, anchor: number): Slot[] {
  if (layout === undefined) return [0]
  if (layout === null) return Array.from({ length: count }, (_, i) => i)
  const { columns, gap, pitch, first, end } = layout
  const rows = Math.ceil(count / columns)
  // Keep the first row for measurement and tours, and the partial last row for trailing skeletons.
  const ranges = [
    { start: 0, end: 1 },
    { start: first, end },
    { start: rows - 1, end: rows },
  ]
  if (anchor >= 0) {
    const row = Math.floor(anchor / columns)
    // An offscreen card can still own a menu or dialog. Its neighbours receive focus after deletion.
    ranges.push({ start: Math.max(0, row - 1), end: row + 2 })
  }
  let cursor = 0
  const slots: Slot[] = []
  for (const range of ranges.sort((a, b) => a.start - b.start)) {
    const start = Math.min(rows, range.start)
    if (start > cursor) slots.push({ start: cursor, height: (start - cursor) * pitch - gap })
    const stop = Math.min(count, range.end * columns)
    for (let i = Math.max(cursor, start) * columns; i < stop; i++) slots.push(i)
    cursor = Math.max(cursor, range.end)
  }
  return slots
}

// Keep the position value stable for cards which stay mounted while the window moves.
function PositionedCard({
  children,
  index,
  count,
}: {
  children: ReactElement
  index: number
  count: number
}) {
  const position = { 'aria-posinset': index + 1, 'aria-setsize': count }
  return <ResourceCardPositionContext value={position}>{children}</ResourceCardPositionContext>
}

type WindowedCardGridProps = AriaAttributes & {
  as?: 'ul' | 'div'
  className?: string
  children: ReactElement[] | ReactElement
  trailing?: ReactNode
}

/** A grid of equally tall keyed cards, with the same flat DOM and native scroll position as the full grid. */
export function WindowedCardGrid({
  as = 'ul',
  children,
  trailing,
  ...props
}: WindowedCardGridProps) {
  const [grid, setGrid] = useState<HTMLElement | null>(null)
  const [anchor, setAnchor] = useState<Key | null>(null)
  const large = Array.isArray(children) && children.length > FULL_GRID_LIMIT
  const layout = useGridLayout(grid, large)
  const cards = Array.isArray(children) ? children : [children]
  const pinned = anchor === null ? -1 : cards.findIndex((card) => card.key === anchor)
  const slots = cardSlots(cards.length, large ? layout : null, pinned)
  const rememberCard = (event: SyntheticEvent<HTMLElement>) => {
    const target = event.target
    if (!(target instanceof Node)) return
    const index = Array.from(event.currentTarget.children).findIndex((child) =>
      child.contains(target),
    )
    const slot = slots[index]
    if (typeof slot === 'number') setAnchor(cards[slot]!.key)
  }
  const Spacer = as === 'ul' ? 'li' : 'div'
  const Grid = as === 'ul' ? ResourceCardGrid : 'div'
  return (
    <Grid
      {...props}
      ref={large ? setGrid : undefined}
      onFocusCapture={rememberCard}
      onPointerDownCapture={rememberCard}
    >
      {slots.map((slot) => {
        if (typeof slot !== 'number')
          return (
            <Spacer
              key={`skip-${slot.start}`}
              aria-hidden
              className="col-span-full"
              style={{ height: slot.height }}
            />
          )
        const card = cards[slot]!
        if (as === 'div') return <Fragment key={card.key ?? slot}>{card}</Fragment>
        return (
          <PositionedCard key={card.key ?? slot} index={slot} count={cards.length}>
            {card}
          </PositionedCard>
        )
      })}
      {trailing}
    </Grid>
  )
}
