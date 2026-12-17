// What pensieve draws. Every function takes the surface's own element
// table, so one drawing serves the terminal, the desktop app and VS Code.
//
// One look, after the app's design system:
// - Ink. Default ink for the thing itself (a title, content, a value); dim for
//   what is about it (a kind, a count, a date, a label). Regular weight.
// - Colour. One accent, the brand purple: the mark, a link to something of
//   Pensieve's, the hover of a control. Beyond it only
//   the state dot (success, warning, inactive), diff lines and errors.
// - An action on what is shown ("open in Pensieve") is dim.
// - Words. Page, source, Decision, context. Sentence case. A cap is "+N more".
//   Loading is "Loading…"; an empty or failed state is one short line.
// - Nothing explains a control that shows what it does.

import type { Elements, RenderElement } from 'claude-code'

import type { PensieveCapture, PensieveRef } from '../types'

export type Ui = Pick<Elements['terminal'], 'Box' | 'Text' | 'Button' | 'Link'>

// The brand purple, the app's own. A mod is not told whether
// the theme is light or dark and no theme key is purple, so it is one value:
// paler than the app's light-theme text purple on a light ground.
const BRAND = '#A78BFA'
/** Leads the head of everything that is Pensieve's own. */
const MARK = '֎'
// The rest of the glyphs: a state, a row closed and open, a separator and
// the mark of a link that opens in the app.
const ON = '●'
const OPEN = '▾'
const CLOSED = '▸'
const SEP = ' · '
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

function clip(text: string, width: number): string {
  return text.length > width ? `${text.slice(0, Math.max(1, width - 1))}…` : text
}

const KIND = { page: 'Page', data: 'Source', decision: 'Decision', transcript: 'Transcript', other: 'Source' }

export type Names = Readonly<Record<string, string>>

/** What to call a context to a person: its name, or its id where no name is known. */
export function contextName(names: Names, id: unknown): string {
  return names[String(id)] ?? `context ${String(id)}`
}

const NAMES_SHOWN = 3
const MIN_TITLE_COLUMNS = 8
// Leave space for the conversation's gutters when sizing from the viewport.
const ROW_GUTTERS = 4
const graphemes = new Intl.Segmenter('en', { granularity: 'grapheme' })

// Keep composed characters intact. Allow two cells for potentially wide
// graphemes, including CJK and emoji, even on surfaces that draw them narrower.
function fitTitle(title: string, columns: number): { text: string; used: number } {
  const line = title.replace(/\s+/g, ' ').trim()
  let used = 0
  let text = ''
  for (const { segment, index } of graphemes.segment(line)) {
    const cells = /^[\x20-\x7e]$/.test(segment) ? 1 : 2
    const last = index + segment.length === line.length
    if (used + cells + (last ? 0 : 1) > columns) {
      return { text: text.trimEnd() + '…', used: used + 1 }
    }
    text += segment
    used += cells
  }
  return { text, used }
}

// Reserve the hidden count, then fit the shortest titles first so a long
// first title can use any spare columns. Render in the original read order.
function preview(sources: PensieveRef[], room: number) {
  if (room <= SEP.length) return { names: [], more: '' }
  const candidates = sources.slice(0, NAMES_SHOWN).map((read, index) => ({
    index, width: fitTitle(read.title, room).used,
  }))
  for (let n = candidates.length; n > 0; n--) {
    const more = n < sources.length ? `${SEP}+${sources.length - n} more` : ''
    let available = room - n * SEP.length - more.length
    const visible = candidates.slice(0, n)
    const minimum = visible.reduce((total, { width }) => total + Math.min(width, MIN_TITLE_COLUMNS), 0)
    if (available < minimum) continue
    const names = sources.slice(0, n)
    visible.sort((a, b) => a.width - b.width).forEach(({ index }, i) => {
      const read = names[index]!
      const { text, used } = fitTitle(read.title, Math.floor(available / (n - i)))
      available -= used
      names[index] = { ...read, title: text }
    })
    return { names, more }
  }
  return { names: [], more: '' }
}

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
  columns: number | undefined,
  isExpanded: boolean,
  onToggle: () => Promise<unknown>,
): RenderElement {
  const { Box, Text, Button } = ui
  const width = Math.max(1, (columns ?? 80) - ROW_GUTTERS)
  const full = sourcesLine(sources)
  const compact = count(sources.length, 'source')
  // Two columns for the mark and space, two for the space and toggle.
  const summary = [full, compact, String(sources.length)].find(line => line.length + 4 <= width)
  const { names, more } = isExpanded || !summary
    ? { names: [], more: '' }
    : preview(sources, width - summary.length - 4)
  const head = (
    <Box key={`row:${id}`} height={1} overflow="hidden">
      {summary && <Text color={BRAND}>{MARK} </Text>}
      <Button key={`toggle:${id}`} plain hover={{ scope: `row:${id}`, color: BRAND }} onPress={onToggle}>
        {summary && `${summary} `}<Text dimColor>{isExpanded ? OPEN : CLOSED}</Text>
      </Button>
      {names.map(read => (
        <Box key={`preview:${id}:${read.ref}`}>
          <Text dimColor>{SEP}</Text>
          {named(ui, read.title, read.link)}
        </Box>
      ))}
      {more && <Text dimColor>{more}</Text>}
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
