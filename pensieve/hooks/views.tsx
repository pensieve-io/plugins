// What pensieve draws. Every function takes the surface's own element
// table, so one tree serves the terminal, the desktop app and VS Code.
//
// One look, after the app's design system:
// - Ink. Default ink for the thing itself (a title, content, a value); dim for
//   what is about it (a kind, a count, a date, a label). Regular weight but
//   for the reader's title: a heading where the surface has sizes, bold on
//   the terminal. Never dim and bold.
// - Colour. One accent, the brand purple: the mark, a link to something of
//   Pensieve's, a read state, the hover of a control. Beyond it only
//   the state dot (success, warning, inactive), diff lines and errors.
// - Head. The mark, the title, then at most one dim line of meta joined by
//   " · ". Actions follow in one order: back, add to prompt, the source's own
//   tool, open in Pensieve; Close only where the pane is docked.
// - Words. Page, source, Decision, context. Sentence case. A cap is "+N more".
//   Loading is "Loading…"; an empty or failed state is one short line.
// - Nothing explains a control that shows what it does.

import type { Elements, RenderElement } from 'claude-code'

import { IMAGE_LINE } from './parse'
import type {
  PensieveCapture,
  PensieveImage,
  PensievePage,
  PensieveRef,
  PensieveSources,
  PensieveTree,
  PensieveTreeNode,
} from '../types'

export type Ui = Pick<Elements['terminal'], 'Box' | 'Text' | 'Button' | 'Link' | 'Markdown' | 'Image'>

// The brand purple, the app's own. A mod is not told whether
// the theme is light or dark and no theme key is purple, so it is one value:
// paler than the app's light-theme text purple on a light ground.
const BRAND = '#A78BFA'
/** Leads the head of everything that is Pensieve's own. */
const MARK = '֎'
// The rest of the glyphs: a state, a branch closed and open, a
// leaf, what is busy, an image, and the controls: add to the prompt, open here in
// the reader, open in the app, and back.
const ON = '●'
const OPEN = '▾'
const CLOSED = '▸'
const DOT = '•'
const IMAGE = '▣'
const BUSY = '…'
const SEP = ' · '
const ADD = '+'
const SHOW = '→'
const APP = '↗'
const BACK = '‹'
function count(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`
}

// What a cap leaves out, worded one way everywhere.
function more(left: number, of = ''): string {
  return `+${left} more${of === '' ? '' : ` ${left === 1 ? of : `${of}s`}`}`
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

// What marks a Page or source only some members can read: the word, then the topics that restrict it.
function restricted(topics: string): string {
  return `${RESTRICTED}: ${topics}`
}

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

/** What a write did, in one line: the toast and the row under the answer both say this. */
export function writeLine(call: { tool: string; args: Record<string, string | number> }, names: Names): string {
  const { args } = call
  const where = args.context_id === undefined ? '' : ` in ${contextName(names, args.context_id)}`
  if (call.tool === 'save_data') {
    return `Saved source “${args.title ?? args.source_key ?? 'untitled'}”${where}`
  }
  if (call.tool === 'create_page') {
    return `${args.author === 'user' ? 'Created' : 'Proposed'} Page “${args.title}” under Page ${args.parent_id}${where}`
  }
  if (call.tool === 'merge_pages') {
    return `Merged Page ${args.loser_page_id} into Page ${args.winner_page_id}${where}`
  }
  if (call.tool === 'move_page') {
    return `Moved Page ${args.page_id} under Page ${args.new_parent_id}${where}`
  }
  if (call.tool === 'delete_page') {
    const verb = args.archive_reason ? 'Archived' : 'Deleted'

    return `${verb} Page ${args.page_id}${args.recursive ? ' and the Pages beneath it' : ''}${where}`
  }

  return `Edited Page ${args.page_id}${where}`
}

const NAMES_SHOWN = 3

/** What an answer drew on, as one clause: its reads by kind, then its writes. */
function sourcesLine(sources: PensieveSources): string {
  const pages = sources.reads.filter(read => read.kind === 'page').length
  const decisions = sources.reads.filter(read => read.kind === 'decision').length
  const other = sources.reads.length - pages - decisions
  const saved = sources.writes.filter(write => write.tool === 'save_data').length
  const counts = [
    pages > 0 ? count(pages, 'Page') : undefined,
    other > 0 ? count(other, 'source') : undefined,
    decisions > 0 ? count(decisions, 'Decision') : undefined,
  ].filter(Boolean)
  const read =
    counts.length > 0
      ? `Grounded in ${counts.join(', ')}`
      : sources.searches > 0
        ? `Searched Pensieve ${count(sources.searches, 'time')}; opened nothing`
        : undefined
  const wrote = [
    saved > 0 ? `saved ${count(saved, 'source')}` : undefined,
    ...sources.writes
      .filter(write => write.tool !== 'save_data')
      .map(write => (write.line.split(/ “| in /)[0] ?? '').replace(/^./, first => first.toLowerCase())),
  ].filter(Boolean)
  const clause = [read, ...wrote].filter(Boolean).join(SEP)

  return clause.replace(/^./, first => first.toUpperCase())
}

export type SourcesActions = {
  onToggle: () => Promise<unknown>
  /** Shows a Page beside the chat. */
  onOpen: (read: PensieveRef) => Promise<unknown>
}

/**
 * The row under an answer that used Pensieve. Closed it is one line: the
 * mark, the count (a press opens the row), and the first few names as links.
 * Open, it lists every read and write of the turn.
 */
export function drawSources(
  ui: Ui,
  id: string,
  sources: PensieveSources,
  isExpanded: boolean,
  actions: SourcesActions,
): RenderElement {
  const { Box, Text, Button } = ui
  const head = (
    <Box key={`row:${id}`}>
      <Text color={BRAND}>{MARK} </Text>
      <Button key={`toggle:${id}`} plain hover={{ scope: `row:${id}`, color: BRAND }} onPress={actions.onToggle}>
        {sourcesLine(sources)} <Text dimColor>{isExpanded ? OPEN : CLOSED}</Text>
      </Button>
      {!isExpanded &&
        sources.reads.slice(0, NAMES_SHOWN).map(read => (
          <Box>
            <Text dimColor>{SEP}</Text>
            {named(ui, clip(read.title, 40), read.link)}
          </Box>
        ))}
      {!isExpanded && sources.reads.length > NAMES_SHOWN && (
        <Text dimColor>
          {SEP}
          {more(sources.reads.length - NAMES_SHOWN)}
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
      {sources.reads.map(read => (
        <Box key={`read:${id}:${read.ref}`}>
          {label(KIND[read.kind])}
          {named(ui, read.title, read.link)}
          {read.kind === 'page' && (
            <Button
              key={`open:${id}:${read.ref}`}
              plain
              dimColor
              label={` ${SHOW}`}
              hover={{ scope: `read:${id}:${read.ref}`, color: BRAND, dimColor: false }}
              onPress={() => actions.onOpen(read)}
            />
          )}
        </Box>
      ))}
      {sources.writes.map(write => (
        <Box>
          {label('Write')}
          <Text>{write.line}</Text>
          {write.link !== undefined && (
            <Box>
              <Text dimColor>{SEP}</Text>
              {action(ui, OPEN_IN_APP, write.link)}
            </Box>
          )}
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
  const name = clip(where ?? 'Pensieve', NAME_COLUMNS)
  const isWhole = floatColumns >= INDICATOR_ROOM

  return (
    <Box width={0} height={1}>
      <Box position="absolute" top={0} right={0}>
        <Text color={BRAND}>{MARK} </Text>
        {isWhole && <Text>{name} </Text>}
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

const REVIEW_SHOWN = 20_000
// Lines of content, and changes, the short form shows before it counts the rest.
const SHORT_LINES = 8
const SHORT_EDITS = 3

function text(value: unknown): string {
  return typeof value === 'string' ? value : typeof value === 'number' ? String(value) : ''
}

// What the pane shows of long Markdown: all of it up to a bound one drawing
// can hold, and a count of what it left out.
function shown(markdown: string): { text: string; left: number } {
  return { text: markdown.slice(0, REVIEW_SHOWN), left: Math.max(0, markdown.length - REVIEW_SHOWN) }
}

export type ReviewActions = {
  onSave: () => Promise<unknown>
  onSkip: () => Promise<unknown>
}

/**
 * What a write to Pensieve will do: where it goes, then the words themselves.
 *
 * With `actions` it is the review pane: the words scroll, and Save or Skip
 * settles the call. With `beneath` it is the short form above the engine's
 * own permission prompt, where no pane could be placed: a few lines and a
 * count of the rest, since nothing scrolls there. Null for a call this does
 * not know how to show.
 */
export function drawReview(
  ui: Ui,
  tool: string,
  input: Record<string, unknown>,
  frame: { actions: ReviewActions; seat: Seat } | { beneath: RenderElement },
  names: Names,
): RenderElement | null {
  const { Box, Text, Button, Markdown } = ui
  const isShort = 'beneath' in frame
  const where = input.context_id === undefined ? '' : contextName(names, input.context_id)
  const facts: string[] = []
  const blocks: RenderElement[] = []
  const prose = (label: string, markdown: string) => {
    const lines = markdown.split('\n')
    const { text: body, left } = shown(markdown)
    blocks.push(
      <Box flexDirection="column" marginTop={1}>
        <Text dimColor>{label}</Text>
        {isShort ? (
          lines.slice(0, SHORT_LINES).map(line => <Text wrap="truncate-end">{line === '' ? ' ' : line}</Text>)
        ) : (
          <Markdown text={body} />
        )}
        {isShort && lines.length > SHORT_LINES && <Text dimColor>{more(lines.length - SHORT_LINES, 'line')}</Text>}
        {!isShort && left > 0 && <Text dimColor>{more(left, 'character')}</Text>}
      </Box>,
    )
  }
  let title: string
  if (tool === 'edit_page') {
    title = `Edit Page ${text(input.page_id)}`
    if (text(input.title) !== '') {
      facts.push(`New title: “${text(input.title)}”`)
    }
    if (text(input.requested_purpose) !== '') {
      facts.push(`New purpose: ${text(input.requested_purpose)}`)
    }
    const edits = Array.isArray(input.edits) ? input.edits : []
    edits.slice(0, isShort ? SHORT_EDITS : edits.length).forEach((edit, at) => {
      const one: Record<string, unknown> = typeof edit === 'object' && edit !== null ? { ...edit } : {}
      blocks.push(
        <Box flexDirection="column" marginTop={1}>
          <Text dimColor>
            Change {at + 1} of {edits.length}
            {one.replace_all === true ? `${SEP}every occurrence` : ''}
          </Text>
          <Text color="diffRemoved" {...(isShort ? { wrap: 'truncate-end' as const } : {})}>
            − {isShort ? first(text(one.find)) : text(one.find)}
          </Text>
          <Text color="diffAdded" {...(isShort ? { wrap: 'truncate-end' as const } : {})}>
            {text(one.replace) === '' ? '+ (removed)' : `+ ${isShort ? first(text(one.replace)) : text(one.replace)}`}
          </Text>
        </Box>,
      )
    })
    if (isShort && edits.length > SHORT_EDITS) {
      blocks.push(<Text dimColor>{more(edits.length - SHORT_EDITS, 'change')}</Text>)
    }
    if (text(input.body) !== '') {
      prose('New body', text(input.body))
    }
  } else if (tool === 'merge_pages') {
    title = `Merge Page ${text(input.loser_page_id)} into Page ${text(input.winner_page_id)}`
    prose('Merged body', text(input.merged_body))
  } else if (tool === 'move_page') {
    title = `Move Page ${text(input.page_id)} under Page ${text(input.new_parent_id)}`
  } else if (tool === 'delete_page') {
    title = `${text(input.archive_reason) === '' ? 'Delete' : 'Archive'} Page ${text(input.page_id)}`
    if (input.recursive === true) {
      facts.push('with every Page beneath it')
    }
    if (text(input.archive_reason) !== '') {
      facts.push(`reason: ${text(input.archive_reason)}`)
    }
  } else {
    return null
  }

  const meta = [where, ...facts].filter(Boolean).join(SEP)
  const lines = (
    <Box flexDirection="column">
      <Text>
        <Text color={BRAND}>{MARK} </Text>
        {title}
      </Text>
      {meta !== '' && <Text dimColor>{`  ${meta}`}</Text>}
    </Box>
  )
  if (isShort) {
    return (
      <Box flexDirection="column">
        {lines}
        {blocks}
        <Box marginTop={1}>{frame.beneath}</Box>
      </Box>
    )
  }

  return (
    <Box flexDirection="column" paddingX={frame.seat.pad}>
      {lines}
      <Box flexDirection="column" overflowY="scroll">
        {blocks}
      </Box>
      <Box marginTop={1}>
        <Button key="save" variant="primary" autoFocus hotkey="s" label="Save (s)" onPress={frame.actions.onSave} />
        <Text> </Text>
        <Button key="skip" role="dismiss" hotkey="n" label="Skip (n)" onPress={frame.actions.onSkip} />
      </Box>
    </Box>
  )
}

// The first line of a passage, marked where more follows.
function first(passage: string): string {
  const [line = '', ...rest] = passage.split('\n')

  return rest.length > 0 ? `${line} …` : line
}

export type PageActions = {
  onOpen: (reference: string) => Promise<unknown>
  onMore: () => Promise<unknown>
  onBack: () => Promise<unknown>
  onInsert: () => Promise<unknown>
  onClose?: () => Promise<unknown>
}

// A link to something the reader can show: a Page, a source or a Decision.
const PAGE_LINK = /\/r\/\d+\/(page|data|decision)\/\d+/

// The most rows one image takes, so one never fills the pane.
const IMAGE_ROWS = 18

// The box of cells an image fills at this width, keeping its shape: a cell is
// about twice as tall as it is wide.
function cellsOf(image: PensieveImage, columns: number): { columns: number; rows: number } {
  const wide = Math.max(1, Math.min(columns, 255, image.width))
  const rows = Math.max(1, Math.round((wide * image.height) / image.width / 2))
  if (rows <= IMAGE_ROWS) {
    return { columns: wide, rows }
  }

  return { columns: Math.max(1, Math.round((IMAGE_ROWS * 2 * image.width) / image.height)), rows: IMAGE_ROWS }
}

const KIND_NAME = { page: 'Page', data: 'Source', decision: 'Decision', other: 'Item' }

/**
 * One Page, source or Decision beside the chat. A Page: where it sits, what
 * it is for, its prose with its citations live, and the Pages beneath it. A
 * source: its name, where it came from and when, its summary, then its text,
 * each image drawn where it stood. A Decision: its statement, its standing,
 * and its evidence. A link to anything of Pensieve's opens it here; every
 * other link opens as the surface opens links.
 */
export function drawPage(ui: Ui, page: PensievePage, seat: Seat, actions: PageActions): RenderElement {
  const { Box, Text, Button, Link, Markdown, Image } = ui
  const columns = seat.columns - 2 * seat.pad
  const control = (key: string, label: string, onPress: () => Promise<unknown>) => (
    <Box key={`at:${key}`}>
      <Button
        key={key}
        plain
        dimColor
        label={label}
        hover={{ scope: `at:${key}`, color: BRAND, dimColor: false }}
        onPress={onPress}
      />
    </Box>
  )
  const kind = KIND_NAME[page.kind]
  // The head is one line and never wraps. A Decision's title is its whole
  // statement, which the body opens with, so its head is the kind alone; any
  // other title is cut to the line, the whole of it being in the app.
  const isNamed = page.kind !== 'decision'
  const said = isNamed ? clip(page.title, Math.max(8, columns - kind.length - 5)) : kind
  const meta = [...(isNamed ? [kind] : []), ...page.facts, ...(page.restricted ? [restricted(page.restricted)] : [])].join(SEP)
  // A heading where the surface has sizes; the terminal has one, so there it is bold.
  const title = (
    <Text size="heading" bold={seat.isTerminal} {...(page.link === undefined ? {} : { color: BRAND })}>
      {said}
    </Text>
  )
  const heading = page.link === undefined ? title : <Link href={page.link}>{title}</Link>
  // The body in reading order: prose, and each image where its line stood.
  const parts: RenderElement[] = []
  let prose: string[] = []
  let drawn = 0
  const flush = () => {
    const text = prose.join('\n').trim()
    prose = []
    if (text === '') {
      return
    }
    const inner = [...text.matchAll(/\]\((https?:\/\/[^)\s]+)\)/g)]
      .map(found => found[1] ?? '')
      .filter(href => PAGE_LINK.test(href))
    parts.push(
      <Markdown
        key={parts.length === 0 ? 'body' : `body:${parts.length}`}
        text={text}
        pressableLinks={[...new Set(inner)].slice(0, 256)}
        onLinkPress={link => actions.onOpen(link.href)}
      />,
    )
  }
  for (const line of page.body.split('\n')) {
    const found = IMAGE_LINE.exec(line)
    if (!found?.[2]) {
      prose.push(line)
      continue
    }
    flush()
    const image = page.images[drawn]
    drawn += 1
    parts.push(
      <Box flexDirection="column" marginY={1}>
        {image !== undefined && (
          <Image
            key={`image:${drawn}`}
            source={{ file: image.file, format: 'png' }}
            {...cellsOf(image, columns)}
            alt={found[1] || 'image'}
          />
        )}
        {action(ui, `${IMAGE} ${found[1] || 'image'}`, found[2])}
      </Box>,
    )
  }
  flush()

  return (
    <Box flexDirection="column" paddingX={seat.pad}>
      {page.error !== null && <Text color="error">{page.error}</Text>}
      {page.reference === null && page.error === null && (
        <Text dimColor>{page.isBusy ? 'Loading…' : 'Nothing is open.'}</Text>
      )}
      {page.breadcrumb.length > 0 && (
        <Box>
          {page.breadcrumb.map((crumb, at) => (
            <Box>
              {at > 0 && <Text dimColor>{SEP}</Text>}
              {control(`crumb:${at}`, clip(crumb.title, 24), () => actions.onOpen(crumb.link))}
            </Box>
          ))}
        </Box>
      )}
      {page.title !== '' && (
        <Box>
          <Text color={BRAND}>{MARK} </Text>
          {heading}
          {meta !== '' && columns - said.length - 5 >= 2 && (
            <Text dimColor wrap="truncate-end">
              {SEP}
              {clip(meta, columns - said.length - 5)}
            </Text>
          )}
        </Box>
      )}
      {page.reference !== null && (
        <Box>
          {[
            page.back.length > 0 ? control('back', `${BACK} back`, actions.onBack) : null,
            page.title !== '' ? control('insert', `${ADD} add to prompt`, actions.onInsert) : null,
            page.native !== undefined ? action(ui, page.native.title, page.native.link) : null,
            page.link !== undefined ? action(ui, OPEN_IN_APP, page.link) : null,
            page.isBusy ? <Text dimColor>Loading…</Text> : null,
          ]
            .filter(one => one !== null)
            .map((one, at) => (
              <Box>
                {at > 0 && <Text dimColor>{SEP}</Text>}
                {one}
              </Box>
            ))}
        </Box>
      )}
      <Box flexDirection="column" overflowY="scroll" marginTop={1}>
        {page.purpose !== undefined && parts.length === 0 && (
          <Box marginBottom={1}>
            <Text dimColor>{page.purpose}</Text>
          </Box>
        )}
        {parts}
        {page.cursor !== null && (
          <Box marginTop={1}>{control('more', 'Continue reading', actions.onMore)}</Box>
        )}
        {page.children.length > 0 && (
          <Box flexDirection="column" marginTop={1}>
            <Text dimColor>Child Pages</Text>
            {page.children.map((child, at) => (
              <Box key={`at:child:${at}`}>
                <Button
                  key={`child:${at}`}
                  plain
                  hover={{ scope: `at:child:${at}`, color: BRAND }}
                  onPress={() => actions.onOpen(child.link)}
                >
                  <Text dimColor>{DOT}</Text> {clip(child.title, columns - 2)}
                </Button>
              </Box>
            ))}
          </Box>
        )}
      </Box>
      {actions.onClose !== undefined && (
        <Box marginTop={1}>
          <Button key="close" plain dimColor role="dismiss" label="Close" onPress={actions.onClose} />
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
  /** Shows the Page in the reader pane. */
  onOpen: (node: PensieveTreeNode) => Promise<unknown>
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
  { Box, Text, Button }: Ui,
  tree: PensieveTree,
  trail: readonly PensieveRef[],
  names: Names,
  seat: Seat,
  actions: PaneActions,
): RenderElement {
  const lines = treeLines(tree.nodes, trail, tree.contextId, tree.busy, seat.isTerminal)
  const columns = seat.columns - 2 * seat.pad
  const isChoosing = tree.choices.length > 0 && tree.chosen === null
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
            {control(`open:${node.ref}`, SHOW, () => actions.onOpen(node))}
          </Box>
        )
      })}
      {tree.nodes.length > 0 && (
        <Box marginTop={1}>
          <Text dimColor>
            {`${ADD} add to prompt${SEP}${SHOW} open here`}
          </Text>
        </Box>
      )}
      {close}
    </Box>
  )
}
