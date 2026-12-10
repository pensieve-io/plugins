// What pensieve draws. Every function takes the surface's own element
// table, so one tree serves the terminal, the desktop app and VS Code.
//
// One look, after the app's design system:
// - Ink. Default ink for the thing itself (a title, content, a value); dim for
//   what is about it (a kind, a count, a date, a label). Regular weight.
// - Colour. One accent, the brand purple: the mark, a link to something of
//   Pensieve's, a read state, the hover of a control. Beyond it only
//   the state dot (success, warning, inactive), diff lines and errors.
// - Actions follow in one order: add to prompt, open in Pensieve; Close only
//   where the pane is docked.
// - Words. Page, source, Decision, context. Sentence case. A cap is "+N more".
//   Loading is "Loading…"; an empty or failed state is one short line.
// - Nothing explains a control that shows what it does.

import type { Elements, RenderElement } from 'claude-code'

import { pageLink } from './parse'
import type {
  PensieveCapture,
  PensieveRef,
  PensieveTree,
  PensieveTreeNode,
} from '../types'

export type Ui = Pick<Elements['terminal'], 'Box' | 'Text' | 'Button' | 'Link'>

// The brand purple, the app's own. A mod is not told whether
// the theme is light or dark and no theme key is purple, so it is one value:
// paler than the app's light-theme text purple on a light ground.
const BRAND = '#A78BFA'
/** Leads the head of everything that is Pensieve's own. */
const MARK = '֎'
// The rest of the glyphs: a state, a branch closed and open, a leaf, what is
// busy, and the controls: add to the prompt and open in the app.
const ON = '●'
const OPEN = '▾'
const CLOSED = '▸'
const DOT = '•'
const BUSY = '…'
const SEP = ' · '
const ADD = '+'
const APP = '↗'
function count(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`
}

// A link to something of Pensieve's, by its name: the one place the accent
// colours prose. Without a link it is the name alone.
function named({ Text, Link }: Ui, title: string, link: string | undefined): RenderElement {
  return link === undefined ? (
    <Text>{title}</Text>
  ) : (
    <Link href={link}>
      <Text color={BRAND}>{title}</Text>
    </Link>
  )
}

// A link that is an action on what is shown ("open in Pensieve"): dim, as every action is.
function action({ Text, Link }: Ui, label: string, href: string): RenderElement {
  return (
    <Link href={href}>
      <Text dimColor>{label}</Text>
    </Link>
  )
}

const OPEN_IN_APP = `${APP} open in Pensieve`
const RESTRICTED = 'restricted'

function clip(text: string, width: number): string {
  return text.length > width ? `${text.slice(0, Math.max(1, width - 1))}…` : text
}

function isRead(trail: readonly PensieveRef[], ref: string, contextId: number | null): boolean {
  return trail.some(
    read =>
      read.ref === ref &&
      (contextId === null || read.contextId === undefined || read.contextId === contextId),
  )
}

// What a row says of children the outline did not list: how many.
function unlisted(node: PensieveTreeNode): string | null {
  return node.below > 0 ? `+${node.below}` : null
}

// One row of the Page tree: the rule
// that joins it to its parent, a mark (a branch closed or open, a leaf, the
// accent once the session has read the Page), then its title.
type TreeLine = { rule: string; mark: string; hasRead: boolean; isOpen: boolean; isBranch: boolean }

function treeLines(
  nodes: readonly PensieveTreeNode[],
  trail: readonly PensieveRef[],
  contextId: number | null,
  busy: string | null,
  hasGuides: boolean,
): TreeLine[] {
  // The connectors join only in a font of one width: elsewhere a row is indented and no more.
  const base = nodes[0]?.depth ?? 0
  const rules = hasGuides ? guides(nodes) : nodes.map(node => '  '.repeat(Math.max(0, node.depth - base)))

  return nodes.map((node, at) => {
    const open = isOpen(nodes, at)
    const isBranch = open || unlisted(node) !== null

    return {
      rule: rules[at] ?? '',
      mark: busy === node.ref ? BUSY : isBranch ? (open ? OPEN : CLOSED) : DOT,
      hasRead: isRead(trail, node.ref, contextId),
      isOpen: open,
      isBranch,
    }
  })
}

function treeMark(Text: Ui['Text'], line: TreeLine): RenderElement {
  return (
    <Text color={line.hasRead ? BRAND : undefined} dimColor={!line.hasRead}>
      {line.mark}
    </Text>
  )
}

const KIND = { page: 'Page', data: 'Source', decision: 'Decision', transcript: 'Transcript', other: 'Source' }

export type Names = Readonly<Record<string, string>>

/** What to call a context to a person: its name, or its id where no name is known. */
export function contextName(names: Names, id: unknown): string {
  return names[String(id)] ?? `context ${String(id)}`
}

const NAMES_SHOWN = 3

/** Describe the reads the server returned for this turn. */
function sourcesLine(sources: PensieveRef[]): string {
  const pages = sources.filter(read => read.kind === 'page').length
  const decisions = sources.filter(read => read.kind === 'decision').length
  const other = sources.length - pages - decisions
  const counts = [
    pages > 0 ? count(pages, 'Page') : undefined,
    other > 0 ? count(other, 'source') : undefined,
    decisions > 0 ? count(decisions, 'Decision') : undefined,
  ].filter(Boolean)
  return `Read ${counts.join(', ')}`
}

/**
 * The row under an answer that used Pensieve. Closed it is one line: the
 * mark, the count (a press opens the row), and the first few names as links.
 * Open, it lists the references returned by reads in this turn, each a link
 * to the item in Pensieve.
 */
export function drawSources(
  ui: Ui,
  id: string,
  sources: PensieveRef[],
  isExpanded: boolean,
  onToggle: () => Promise<unknown>,
): RenderElement {
  const { Box, Text, Button } = ui
  const head = (
    <Box key={`row:${id}`}>
      <Text color={BRAND}>{MARK} </Text>
      <Button key={`toggle:${id}`} plain hover={{ scope: `row:${id}`, color: BRAND }} onPress={onToggle}>
        {sourcesLine(sources)} <Text dimColor>{isExpanded ? OPEN : CLOSED}</Text>
      </Button>
      {!isExpanded &&
        sources.slice(0, NAMES_SHOWN).map(read => (
          <Box>
            <Text dimColor>{SEP}</Text>
            {named(ui, clip(read.title, 40), read.link)}
          </Box>
        ))}
      {!isExpanded && sources.length > NAMES_SHOWN && (
        <Text dimColor>
          {SEP}
          +{sources.length - NAMES_SHOWN} more
        </Text>
      )}
    </Box>
  )
  if (!isExpanded) {
    return head
  }
  const label = (text: string) => <Text dimColor>{`  ${text.padEnd(9)}`}</Text>

  return (
    <Box flexDirection="column">
      {head}
      {sources.map(read => (
        <Box key={`read:${id}:${read.ref}`}>
          {label(KIND[read.kind])}
          {named(ui, read.title, read.link)}
        </Box>
      ))}
    </Box>
  )
}

const STATE = {
  on: { color: 'success', word: 'saving' },
  paused: { color: 'warning', word: 'paused' },
  off: { color: 'inactive', word: 'not saved' },
  unknown: { color: 'inactive', word: 'not known' },
}

// The longest a context's name may run, and the room the float needs beside
// the prompt's own footer before it says more than its two marks.
const NAME_COLUMNS = 24
const INDICATOR_ROOM = 24
// What stands for the name until the conversation has a context.
const NO_CONTEXT = 'no context yet'

/**
 * The indicator beside the prompt: the mark, a dot in the state's colour,
 * then the state and where the conversation is saved.
 *
 * Its cell is no columns wide, so the prompt gives up none. What shows floats
 * from the cell along the footer's row, its right edge at the prompt's: the
 * surface cuts it at the footer's own words, and nothing of it is painted but
 * its letters. With `floatColumns` short of the room it is the two marks.
 */
export function drawIndicator(
  { Box, Text }: Pick<Ui, 'Box' | 'Text'>,
  capture: PensieveCapture,
  where: string | undefined,
  floatColumns: number,
): RenderElement {
  const state = STATE[capture.saving]
  // The swirl is the brand, so the name beside it is the context's own.
  const said = capture.saving === 'unknown' ? '' : state.word
  // Until the conversation has a context there is no name to show: the words
  // say so, dim, since the brand's own name there reads as a context's.
  const name = clip(where ?? NO_CONTEXT, NAME_COLUMNS)
  const isWhole = floatColumns >= INDICATOR_ROOM

  return (
    <Box width={0} height={1}>
      <Box position="absolute" top={0} right={0}>
        <Text color={BRAND}>{MARK} </Text>
        {isWhole && <Text dimColor={where === undefined}>{name} </Text>}
        <Text color={state.color}>{ON}</Text>
        {isWhole && said !== '' && <Text dimColor> {said}</Text>}
      </Box>
    </Box>
  )
}

export type StatusActions = {
  /** Asks the Pensieve plugin to pause or resume. */
  onPause: () => Promise<unknown>
  onResume: () => Promise<unknown>
}

/**
 * Whether this conversation is saved, as the Pensieve plugin itself last
 * answered: every line of its answer, in its order, and nothing of the mod's.
 */
export function drawStatus(
  ui: Ui,
  capture: PensieveCapture,
  where: string | undefined,
  isAsking: boolean,
  actions: StatusActions,
): RenderElement {
  const { Box, Text, Button } = ui
  const state = STATE[capture.saving]
  // The head says the state, so the plugin's own line of it is not repeated.
  const rows: [string, string][] = [
    ...(capture.fields.length === 0 && where ? [['Context', where] as [string, string]] : []),
    ...(capture.reason && capture.saving !== 'on' ? [['Reason', capture.reason] as [string, string]] : []),
    ...capture.fields
      .filter(([name]) => name !== 'Saving' && name !== 'Reason')
      .map(([name, value]): [string, string] => [name, name === 'Context' ? (where ?? value) : value]),
  ]
  const width = Math.max(0, ...rows.map(([name]) => name.length)) + 2
  const act = capture.saving === 'on' ? actions.onPause : capture.saving === 'paused' ? actions.onResume : undefined

  return (
    <Box flexDirection="column">
      <Text>
        <Text color={BRAND}>{MARK}</Text> Pensieve <Text color={state.color}>{ON}</Text>{' '}
        {isAsking ? <Text dimColor>Loading…</Text> : state.word}
      </Text>
      {rows.map(([name, value]) => (
        <Box>
          <Text dimColor>{`  ${name.padEnd(width)}`}</Text>
          {/^https:\/\/\S+$/.test(value) ? action(ui, OPEN_IN_APP, value) : <Text>{value}</Text>}
        </Box>
      ))}
      {act !== undefined && (
        <Box key="act">
          <Text>{'  '}</Text>
          <Button
            key={capture.saving === 'on' ? 'pause' : 'resume'}
            label={capture.saving === 'on' ? 'Pause saving' : 'Resume saving'}
            hover={{ scope: 'act', color: BRAND }}
            onPress={act}
          />
        </Box>
      )}
    </Box>
  )
}

/** True when the rows beneath `at` are its own: the branch is drawn open. */
function isOpen(nodes: readonly PensieveTreeNode[], at: number): boolean {
  const held = nodes[at]
  const next = nodes[at + 1]

  return held !== undefined && next !== undefined && next.depth > held.depth
}

/** Closes the branch at `at`: its rows go, and it keeps how many children it has. */
export function fold(nodes: readonly PensieveTreeNode[], at: number): PensieveTreeNode[] {
  const held = nodes[at]
  if (held === undefined || !isOpen(nodes, at)) {
    return [...nodes]
  }
  let end = at + 1
  let children = 0
  for (let node = nodes[end]; node !== undefined && node.depth > held.depth; node = nodes[++end]) {
    if (node.depth === held.depth + 1) {
      children++
    }
  }

  return [...nodes.slice(0, at), { ...held, below: Math.max(children, held.below) }, ...nodes.slice(end)]
}

/** Closes every branch at `depth`, so an outline shows one level beneath its first row. */
export function foldAt(nodes: readonly PensieveTreeNode[], depth: number): PensieveTreeNode[] {
  let folded = [...nodes]
  for (let at = folded.length - 1; at >= 0; at--) {
    if (folded[at]?.depth === depth) {
      folded = fold(folded, at)
    }
  }

  return folded
}

/** The room a pane's drawing has, and the blank columns it keeps each side of it. */
export type Seat = { columns: number; pad: number; isTerminal: boolean }

/** A pane's seat: two blank columns each side docked, one inline, where the engine's border already stands. */
export function seatOf(props: { bodyColumns: number; placement?: string }, surface: string): Seat {
  return { columns: props.bodyColumns, pad: props.placement === 'inline' ? 1 : 2, isTerminal: surface === 'terminal' }
}

export type PaneActions = {
  onToggle: (node: PensieveTreeNode, isOpen: boolean) => Promise<unknown>
  onInsert: (node: PensieveTreeNode) => Promise<unknown>
  /** Shows the tree of one of the contexts offered. */
  onPick: (contextId: number) => Promise<unknown>
  /** Present where the surface's own close mark cannot be relied on. */
  onClose?: () => Promise<unknown>
}

/**
 * The connector drawn before each row, as the app's tree draws its own: a
 * rule down each ancestor that has rows still to come, then the bend to
 * this row. The first row, the tree's root, has none.
 */
function guides(nodes: readonly PensieveTreeNode[]): string[] {
  const base = nodes[0]?.depth ?? 0
  // Whether a later row sits at `depth` before the branch holding it ends.
  const hasMore = (at: number, depth: number): boolean => {
    for (let next = at + 1; next < nodes.length; next++) {
      const found = nodes[next]?.depth ?? 0
      if (found < depth) {
        return false
      }
      if (found === depth) {
        return true
      }
    }

    return false
  }

  return nodes.map((node, at) => {
    let drawn = ''
    for (let depth = base + 1; depth < node.depth; depth++) {
      drawn += hasMore(at, depth) ? '│ ' : '  '
    }

    return node.depth > base ? `${drawn}${hasMore(at, node.depth) ? '├ ' : '╰ '}` : ''
  })
}

export function drawPane(
  ui: Ui,
  tree: PensieveTree,
  trail: readonly PensieveRef[],
  names: Names,
  seat: Seat,
  actions: PaneActions,
): RenderElement {
  const { Box, Text, Button } = ui
  const lines = treeLines(tree.nodes, trail, tree.contextId, tree.busy, seat.isTerminal)
  const columns = seat.columns - 2 * seat.pad
  const isChoosing = tree.choices.length > 0 && tree.contextId === null
  const close = actions.onClose !== undefined && (
    <Box marginTop={1}>
      <Button key="close" plain dimColor role="dismiss" label="Close" onPress={actions.onClose} />
    </Box>
  )
  if (isChoosing) {
    return (
      <Box flexDirection="column" paddingX={seat.pad}>
        <Text dimColor>Contexts</Text>
        {tree.choices.map(one => (
          <Box key={`row:pick:${one.id}`}>
            <Button
              key={`pick:${one.id}`}
              plain
              hover={{ scope: `row:pick:${one.id}`, color: BRAND }}
              onPress={() => actions.onPick(one.id)}
            >
              <Text dimColor>{CLOSED}</Text> {contextName(names, one.id)}
            </Button>
          </Box>
        ))}
        {close}
      </Box>
    )
  }

  return (
    <Box flexDirection="column" paddingX={seat.pad}>
      {tree.error !== null && <Text color="error">{tree.error}</Text>}
      {tree.nodes.length === 0 && tree.error === null && (
        <Text dimColor>{tree.busy === null ? 'No Pages.' : 'Loading…'}</Text>
      )}
      {tree.nodes.map((node, at) => {
        const line = lines[at]
        if (line === undefined) {
          return null
        }
        const count = !line.isOpen && node.below > 0 ? ` ${node.below}` : ''
        const link = tree.contextId === null ? undefined : pageLink(tree.contextId, node.ref)
        // The row's own controls take six columns; a restricted Page keeps room to say so.
        const mark = node.restricted === undefined ? '' : `${SEP}${RESTRICTED}`
        const room = Math.max(8, columns - line.rule.length - 2 - count.length - 6 - mark.length)
        const scope = `row:${node.ref}`
        const control = (key: string, label: string, onPress: () => Promise<unknown>) => (
          <Button
            key={key}
            plain
            dimColor
            label={` ${label}`}
            hover={{ scope, color: BRAND, dimColor: false }}
            onPress={onPress}
          />
        )

        return (
          <Box key={scope}>
            <Text dimColor>{line.rule}</Text>
            <Button
              key={line.isBranch ? `toggle:${node.ref}` : `insert:${node.ref}`}
              plain
              hover={{ scope, color: BRAND }}
              onPress={() => (line.isBranch ? actions.onToggle(node, line.isOpen) : actions.onInsert(node))}
            >
              {treeMark(Text, line)} {clip(node.title, room)}
            </Button>
            {count !== '' && <Text dimColor>{count}</Text>}
            {mark !== '' && <Text dimColor>{mark}</Text>}
            {line.isBranch && control(`insert:${node.ref}`, ADD, () => actions.onInsert(node))}
            {link !== undefined && action(ui, ` ${APP}`, link)}
          </Box>
        )
      })}
      {tree.nodes.length > 0 && (
        <Box marginTop={1}>
          <Text dimColor>
            {`${ADD} add to prompt${SEP}${OPEN_IN_APP}`}
          </Text>
        </Box>
      )}
      {close}
    </Box>
  )
}
