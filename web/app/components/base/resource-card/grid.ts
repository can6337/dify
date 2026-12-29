import { createContext } from 'react'

export const ResourceCardPositionContext = createContext<
  | {
      'aria-posinset': number
      'aria-setsize': number
    }
  | undefined
>(undefined)

export const RESOURCE_CARD_GRID_CLASS_NAME =
  'grid grid-cols-[repeat(auto-fill,minmax(min(100%,288px),1fr))]'
