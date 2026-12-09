// The values the Pensieve hooks module keeps in `$.state` for the session.

export type PensieveRef = {
  /** As Pensieve spells it: `page:12`, `data:8841`. */
  ref: string
  kind: 'page' | 'data' | 'decision' | 'transcript' | 'other'
  title: string
  /** The link exactly as a tool returned it; absent when none was returned. */
  link?: string
  contextId?: number
}

export type PensieveContext = {
  id: number
  name: string
}

export type PensieveCapture = {
  saving: 'unknown' | 'on' | 'paused' | 'off'
  /** The context this conversation is saved to: its name where the plugin gave one, and its id. */
  context?: string
  contextId?: number
  reason?: string
  /** Every `Name: value` line of the plugin's own status answer, in its order. */
  fields: [name: string, value: string][]
}

/** A write the turn made: its one-line account, and the link the tool returned. */
export type PensieveWrite = { tool: string; line: string; link?: string }

/** What one answer drew on: what it read, how many times it searched, what it wrote. */
export type PensieveSources = { reads: PensieveRef[]; searches: number; writes: PensieveWrite[] }

/** A title with the link the server gave for it, exactly as given. */
export type PensieveLinked = { title: string; link: string }

/** An image of a body as the engine saved it: a PNG file and its pixels. */
export type PensieveImage = { file: string; width: number; height: number }

/** What a reader pane shows: a Page, a source or a Decision. */
export type PensievePage = {
  /** What was asked for (`page:12`, a Pensieve link); null while nothing is open. */
  reference: string | null
  contextId: number | null
  title: string
  link?: string
  /** What it is: the reader shows a Page, a source and a Decision each its own way. */
  kind: 'page' | 'data' | 'decision' | 'other'
  breadcrumb: PensieveLinked[]
  /** A Page's purpose, a source's summary. */
  purpose?: string
  /** What matters of a source or a Decision at a glance: origin, date, standing. */
  facts: string[]
  /** The sensitive topics that restrict it, where the read says so. */
  restricted?: string
  /** Where a source lives in the tool it came from. */
  native?: PensieveLinked
  /** The images of the body, in its order. */
  images: PensieveImage[]
  /** The window of the body on show, as Markdown. */
  body: string
  children: PensieveLinked[]
  /** The server's cursor for the next window; null when the whole Page is read. */
  cursor: string | null
  isBusy: boolean
  error: string | null
  /** The references opened before this one, to go back to. */
  back: string[]
}

export type PensieveTreeNode = {
  ref: string
  title: string
  depth: number
  /** Children the outline counted and did not list. */
  below: number
  /** The sensitive topics that restrict it, as the server names them. */
  restricted?: string
}

export type PensieveTree = {
  contextId: number | null
  nodes: PensieveTreeNode[]
  /** The branch being fetched, by its ref. */
  busy: string | null
  error: string | null
  /** The contexts the pane offers where none is known; empty where there is nothing to choose. */
  choices: PensieveContext[]
  /** The one picked there, held while the pane is open and nowhere else. */
  chosen: number | null
}

declare module 'claude-code' {
  interface PluginState {
    'pensieve': {
      trail: Shaped<PensieveRef[]>
      /** The context the conversation's newest Pensieve call named. */
      lastContext: number | null
      pending: Shaped<PensieveSources>
      bands: Shaped<Record<string, PensieveSources>>
      server: string | null
      capture: Shaped<PensieveCapture>
      tree: Shaped<PensieveTree>
      /** How many of this mod's own Pensieve fetches are in flight. */
      fetches: number
      /** What each open reader pane shows, by the pane's id. */
      pages: Shaped<Record<string, PensievePage>>
      /** The sources rows the person has expanded, by row id. */
      expanded: string[]
      /** The plugin command this mod is running for the person, until it answers. */
      relayed: string | null
      /** What to call each context the session has met, by id: its name, with the id only where two share one. */
      names: Record<string, string>
      /** Whether the member's contexts have been listed for their names. */
      isListed: boolean
      /** The writes waiting on the person, by the id of the pane that shows each. */
      reviews: Record<string, { tool: string; input: Record<string, unknown> }>
    }
  }
}
