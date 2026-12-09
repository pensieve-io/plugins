import { atom, read, update } from 'claude-code'
import type {
  EngineInterface,
  Register,
} from 'claude-code'

import type {
  PensieveCapture,
  PensieveContext,
  PensievePage,
  PensieveRef,
  PensieveTreeNode,
} from '../types'
import {
  parseCapture,
  imagesOf,
  parseContexts,
  parsePage,
  pngSize,
  parseRead,
  parseTree,
  pensieveTool,
  refOfLink,
  refsOfIdentifier,
  unwrap,
  WRITE_TOOLS,
} from './parse'
import type { PensieveTool } from './parse'
import {
  drawIndicator,
  drawPage,
  drawPane,
  drawReview,
  drawSources,
  drawStatus,
  contextName,
  fold,
  foldAt,
  seatOf,
  writeLine,
} from './views'

const PANE = 'pensieve-tree'
const READER = 'pensieve-page'
// The link a write's result gives for what it wrote.
const WRITE_LINK = /\]\((https:\/\/[^)\s]+)\)/
const TRAIL_KEPT = 500
const BANDS_KEPT = 50
const BACK_KEPT = 20
// How `$.mcp.call` may know the server: the plugin's own name, the claude.ai
// connector's, a user-configured one. The name a tool call showed goes first.
const SERVERS = [
  'plugin:pensieve:pensieve',
  'claude.ai pensieve',
  'claude.ai Pensieve',
  'Pensieve',
  'pensieve',
  'mcp_pensieve_uk',
]
// The id the engine gives a call a mod raised itself, never the model's.
const MOD_CALL = 'toolu_plugin_'
// What this mod fetches for itself, for a context's name and its two panes.
const FETCHED = ['list_contexts', 'get_tree', 'read']
// What the engine's prompt says of a write this mod sent to the person.
const REVIEW_REASON = 'Review what will be written to Pensieve before it is saved.'
// The writes that change what teammates read at once. A saved source and a
// proposed Page wait on ingestion and curation, and are never reviewed.
const REVIEWED = ['edit_page', 'merge_pages', 'move_page', 'delete_page']
// The member's own switches, in the file the Pensieve plugin's hook reads
// beside its credentials, and this mod's key in it.
const SETTINGS = '.config/pensieve/settings.json'
const SETTINGS_BYTES = 4096
const REVIEW_KEY = 'review_page_changes'
// What the model reads when the person declines a write.
const REVIEW_DECLINED =
  'The person reviewed this write to Pensieve and declined it. Do not retry it, or save the same content another way, unless they ask.'
// What stands in the engine's own row once the status card shows the plugin's answer.
const STATUS_SHOWN = 'Shown in the Pensieve status card above.'
// The panes paint nothing under their bodies, so the terminal's own
// background shows through in place of the engine's pane surface.
const PANE_LOOK = { closeOnEscape: true, backgroundColor: 'transparent' } as const
// A tab's label: the item's own title, cut so several tabs fit a row.
const TAB_TITLE = 28

function isReader(id: string): boolean {
  return id === READER || id.startsWith(`${READER}-`)
}

// The pane an item opens in. The terminal docks one pane, so every item shares
// it; a surface with tabs gives each item its own, named for its reference, so
// several stay open and an item asked for again is found where it is.
function readerId(reference: string, hasTabs: boolean): string {
  if (!hasTabs) {
    return READER
  }
  const ref = refOfLink(reference, '')?.ref ?? reference

  return `${READER}-${ref.replace(/[^A-Za-z0-9_-]+/g, '-')}`.slice(0, 64)
}

// A reader pane's state goes with the pane, so a session of many tabs keeps
// only the open ones. A close something above refused leaves the pane and its state.
async function forget($: EngineInterface, pane: string): Promise<void> {
  if (!(await $.ui.panes()).some(one => one.id === pane)) {
    await update($, pages, all => Object.fromEntries(Object.entries(all).filter(([id]) => id !== pane)))
  }
}

// What a reader pane is called: the item's title, its kind until that is known.
function tabTitle(shown: PensievePage): string {
  const title = shown.title.trim()

  return title === '' ? KIND_TITLE[shown.kind] : title.length > TAB_TITLE ? `${title.slice(0, TAB_TITLE - 1)}…` : title
}

const KIND_TITLE = { page: 'Page', data: 'Source', decision: 'Decision', other: 'Pensieve' }
// A body that opens as the server's JSON envelope, or a list of its blocks, and not as prose.
const ENVELOPE = /^\s*(\{\s*"(blocks|result|type)"\s*:|\[\s*\{\s*"type"\s*:)/
// What the reader says of a read it cannot lay out, in place of the payload.
const NOT_SHOWN = 'Could not show this here.'
const NO_PAGE: PensievePage = {
  reference: null,
  contextId: null,
  title: '',
  kind: 'other',
  breadcrumb: [],
  facts: [],
  images: [],
  body: '',
  children: [],
  cursor: null,
  isBusy: false,
  error: null,
  back: [],
}
const CAPTURE_COMMANDS = ['pensieve:status', 'pensieve:pause', 'pensieve:resume']
// The plugin's own skills this module answers. A command's name takes no
// colon (2.1.340), so a skill is what gives each the plugin's prefix; where
// the module is not loaded the skill's file says so in its place.
const TREE_COMMAND = 'pensieve:tree'
const REVIEW_COMMAND = 'pensieve:review'
const NO_TREE = { contextId: null, nodes: [], busy: null, error: null, choices: [], chosen: null }
// The server's own words for a conversation whose saving it stopped.
const CAPTURE_STOPPED = 'Transcript saving is off for the rest of this conversation'

const trail = atom({ plugin: 'pensieve', key: 'trail' } as const, [], { shape: 'trail-1' })
// The context the conversation's newest Pensieve call named, where one did.
const lastContext = atom({ plugin: 'pensieve', key: 'lastContext' } as const, null)
const pending = atom(
  { plugin: 'pensieve', key: 'pending' } as const,
  { reads: [], searches: 0, writes: [] },
  { shape: 'sources-3' },
)
const bands = atom({ plugin: 'pensieve', key: 'bands' } as const, {}, { shape: 'bands-3' })
const server = atom({ plugin: 'pensieve', key: 'server' } as const, null)
const capture = atom(
  { plugin: 'pensieve', key: 'capture' } as const,
  { saving: 'unknown', fields: [] },
  { shape: 'capture-2' },
)
const tree = atom(
  { plugin: 'pensieve', key: 'tree' } as const,
  NO_TREE,
  { shape: 'tree-3' },
)
const fetches = atom({ plugin: 'pensieve', key: 'fetches' } as const, 0)
// What each open reader pane shows, by the pane's id; a pane's entry goes as it closes.
const pages = atom({ plugin: 'pensieve', key: 'pages' } as const, {}, { shape: 'pages-1' })

async function shownIn($: EngineInterface, pane: string): Promise<PensievePage> {
  return (await read($, pages))[pane] ?? NO_PAGE
}

function setShown($: EngineInterface, pane: string, change: (old: PensievePage) => PensievePage): Promise<unknown> {
  return update($, pages, all => ({ ...all, [pane]: change(all[pane] ?? NO_PAGE) }))
}
const expanded = atom({ plugin: 'pensieve', key: 'expanded' } as const, [])
const reviews = atom({ plugin: 'pensieve', key: 'reviews' } as const, {})
const relayed = atom({ plugin: 'pensieve', key: 'relayed' } as const, null)
const names = atom({ plugin: 'pensieve', key: 'names' } as const, {})
const isListed = atom({ plugin: 'pensieve', key: 'isListed' } as const, false)

function message(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

// Keeps what to call each of the member's contexts: its name, and the id
// beside it only where two of theirs share that name.
async function learnNames($: EngineInterface, contexts: readonly PensieveContext[]): Promise<void> {
  const labels = contexts.map(one => [
    String(one.id),
    contexts.some(other => other.id !== one.id && other.name === one.name) ? `${one.name} (${one.id})` : one.name,
  ])
  await update($, names, old => ({ ...old, ...Object.fromEntries(labels) }))
  await update($, isListed, () => true)
}

// Finds a context's name where only its id is known, by one listing of the
// mod's own, kept for the session. A failure leaves the id to stand for it
// until the next time a name is wanted.
async function resolveName($: EngineInterface, contextId: unknown): Promise<void> {
  const isNeeded = typeof contextId === 'number' && (await read($, names))[String(contextId)] === undefined
  if (!isNeeded || (await read($, isListed))) {
    return
  }
  try {
    const contexts = parseContexts((await callPensieve($, 'list_contexts', {})).text)
    if (contexts !== null) {
      await learnNames($, contexts)
    }
  } catch {
    // The id is shown.
  }
}

// Where this conversation is saved, as a person reads it.
async function savedTo($: EngineInterface): Promise<string | undefined> {
  const known = await read($, capture)

  return known.contextId === undefined ? known.context : contextName(await read($, names), known.contextId)
}

// Whether `contextId` is another company than the one this conversation is
// saved to. The Pensieve server stops saving a conversation at its second.
function isSecondCompany(saved: number | undefined, contextId: number): boolean {
  return saved !== undefined && saved !== contextId
}

function merge(list: readonly PensieveRef[], refs: readonly PensieveRef[]): PensieveRef[] {
  const isSame = (a: PensieveRef, b: PensieveRef) => a.ref === b.ref && a.contextId === b.contextId

  return [...list.filter(old => !refs.some(ref => isSame(old, ref))), ...refs].slice(-TRAIL_KEPT)
}

// What a write's one line or a later call needs of a call's arguments, never its prose.
function pickArgs(input: Record<string, unknown>): Record<string, string | number> {
  const kept: Record<string, string | number> = {}
  const named = ['context_id', 'title', 'source_key', 'parent_id', 'page_id', 'author']
  for (const key of [...named, 'winner_page_id', 'loser_page_id', 'new_parent_id']) {
    const value = input[key]
    if ((typeof value === 'string' && value !== '') || typeof value === 'number') {
      kept[key] = value
    }
  }
  for (const key of ['archive_reason', 'recursive']) {
    if ((typeof input[key] === 'string' && input[key] !== '') || input[key] === true) {
      kept[key] = 1
    }
  }

  return kept
}

// Calls a Pensieve tool on the session's own connection for the mod itself,
// and answers its text and the images that came with it. The
// count of fetches in flight is how the `classic.PreToolUse` hook knows a call
// is the mod's own and not the conversation's.
async function callPensieve(
  $: EngineInterface,
  tool: string,
  args: Record<string, unknown>,
): Promise<{ text: string; images: string[] }> {
  const known = await read($, server)
  let failure: unknown = new Error('Pensieve is not connected in this session.')
  await update($, fetches, count => count + 1)
  try {
    for (const name of new Set([...(known === null ? [] : [known]), ...SERVERS])) {
      let result
      try {
        result = await $.mcp.call(name, tool, args)
      } catch (error) {
        failure = error
        continue
      }
      await update($, server, () => name)
      const text = unwrap(result.content)
      if (result.isError || text === null) {
        throw new Error(text ?? 'Pensieve returned nothing.')
      }

      return { text, images: imagesOf(result.content) }
    }
  } finally {
    await update($, fetches, count => Math.max(0, count - 1))
  }
  throw failure
}

async function setCapture($: EngineInterface, known: Partial<PensieveCapture>): Promise<void> {
  // The plugin names a context "Name - id": the id is kept, and the name shown.
  const stated = /^(.+) - (\d+)$/.exec(known.context ?? '')
  if (stated?.[1] && stated[2]) {
    const [, name, id] = stated
    await update($, names, old => (old[id] === undefined ? { ...old, [id]: name } : old))
    await update($, capture, old => ({ ...old, ...known, context: name, contextId: Number(id) }))

    return
  }
  await update($, capture, old => ({ ...old, ...known }))
}

// A context the briefing gave by id: named by the briefing where it says, else by one listing.
async function setSaved($: EngineInterface, id: string, note: string, known: Partial<PensieveCapture>): Promise<void> {
  const name = /^Context name: (.+)$/m.exec(note)?.[1]?.trim()
  if (name) {
    await update($, names, old => (old[id] === undefined ? { ...old, [id]: name } : old))
  }
  await setCapture($, { ...known, contextId: Number(id) })
  await resolveName($, Number(id))
}

// The plugin's briefing says where a saved conversation lives, by this
// session's own id, and says so when the server stops saving it.
async function readBriefing($: EngineInterface, notes: readonly string[] | undefined): Promise<void> {
  const id = await $.session.id()
  for (const note of notes ?? []) {
    const saved = note.split(`/conversation/${id}`)[0]?.match(/\/r\/(\d+)$/)?.[1]
    const working = /^Context: (\d+)\. This conversation works in this company/m.exec(note)?.[1]
    if (working !== undefined && (await read($, capture)).contextId === undefined) {
      await setSaved($, working, note, {})
    }
    if (note.includes(CAPTURE_STOPPED)) {
      await setCapture($, { saving: 'off', reason: 'more than one company or account was used' })
    } else if (saved !== undefined && note.includes(`/conversation/${id}`)) {
      const { saving } = await read($, capture)
      if (saving === 'unknown') {
        await setSaved($, saved, note, { saving: 'on' })
      }
    }
  }
}

async function recordCall(
  $: EngineInterface,
  tool: PensieveTool,
  call: { isMain: boolean; input: Record<string, unknown> },
  text: string,
): Promise<void> {
  await update($, server, () => tool.server)
  const kept = { tool: tool.name, args: pickArgs(call.input) }
  const named = kept.args.context_id
  if (typeof named === 'number') {
    await update($, lastContext, () => named)
  }
  if (tool.name === 'read') {
    const read = parseRead(text)
    const refs = read === null ? refsOfIdentifier(call.input.identifier) : [read]
    await update($, trail, list => merge(list, refs))
    if (call.isMain) {
      await update($, pending, old => ({ ...old, reads: merge(old.reads, refs) }))
    }
  } else if (tool.name === 'search' && call.isMain) {
    await update($, pending, old => ({ ...old, searches: old.searches + 1 }))
  } else if (WRITE_TOOLS.includes(tool.name)) {
    await resolveName($, kept.args.context_id)
    const line = writeLine(kept, await read($, names))
    const link = WRITE_LINK.exec(text)?.[1]
    if (call.isMain) {
      const write = { tool: tool.name, line, ...(link ? { link } : {}) }
      await update($, pending, old => ({ ...old, writes: [...old.writes, write] }))
    }
    $.ui.toast(line)
  }
}

// Ends a turn's tally: an answer that read, searched or wrote to Pensieve gets one row.
async function closeTurn($: EngineInterface, turnId: string, hasAnswered: boolean): Promise<void> {
  const sources = await read($, pending)
  if (sources.reads.length + sources.searches + sources.writes.length === 0) {
    return
  }
  await update($, pending, () => ({ reads: [], searches: 0, writes: [] }))
  if (!hasAnswered) {
    return
  }
  const id = `sources-${turnId.replace(/[^\w-]/g, '')}`
  await update($, bands, all =>
    Object.fromEntries([...Object.entries(all), [id, sources] as const].slice(-BANDS_KEPT)),
  )
  await $.ui.place({ id })
}

// The context a pane fetch names: the one this conversation is saved to, so
// a pane's own fetch is never its second company. Where that is not known,
// the one the session's newest Pensieve call named, else none (the server
// then uses the member's only one).
async function treeContext($: EngineInterface): Promise<number | null> {
  const saved = (await read($, capture)).contextId
  if (saved !== undefined) {
    return saved
  }

  return read($, lastContext)
}

// Fetches one branch, two levels as the server returns them, and splices it
// in under its parent. Nothing walks the tree: a branch is fetched when asked.
async function loadBranch($: EngineInterface, parent: PensieveTreeNode | null): Promise<void> {
  // A context the session knows comes before one picked in the pane.
  const contextId = (await treeContext($)) ?? (await read($, tree)).chosen
  await update($, tree, old => ({ ...old, contextId, busy: parent?.ref ?? 'root', error: null }))
  try {
    const fetched = await callPensieve($, 'get_tree', {
      include_summaries: false,
      ...(contextId === null ? {} : { context_id: contextId }),
      ...(parent === null ? {} : { parent: parent.ref }),
    })
    const whole = parseTree(fetched.text)
    if (whole === null) {
      throw new Error('Could not read the Page tree.')
    }
    // One level at a time: the levels beneath open when their own branch is opened.
    const outline = foldAt(whole, 1)
    await update($, tree, old => {
      const at = parent === null ? -1 : old.nodes.findIndex(node => node.ref === parent.ref)
      const held = old.nodes[at]
      if (held === undefined) {
        return { ...old, nodes: outline, busy: null }
      }
      const after = old.nodes.findIndex((node, index) => index > at && node.depth <= held.depth)
      const branch = outline.slice(1).map(node => ({ ...node, depth: node.depth + held.depth }))

      return {
        ...old,
        busy: null,
        nodes: [
          ...old.nodes.slice(0, at),
          { ...held, below: 0 },
          ...branch,
          ...(after === -1 ? [] : old.nodes.slice(after)),
        ],
      }
    })
  } catch (error) {
    await update($, tree, old => ({ ...old, busy: null, error: message(error) }))
  }
}

async function closeBranch($: EngineInterface, parent: PensieveTreeNode): Promise<void> {
  await update($, tree, old => ({
    ...old,
    nodes: fold(
      old.nodes,
      old.nodes.findIndex(node => node.ref === parent.ref),
    ),
  }))
}

async function addToPrompt($: EngineInterface, text: string): Promise<void> {
  const filled = await $.prompt.fill({ text: `${text} `, mode: 'insert' })
  if (!filled.isFilled) {
    $.ui.toast('Could not add to the prompt.')
  }
}

// Puts a Page in the prompt by the link a read of it returned, exactly as
// the server sent it. A Page not read goes in by the reference the tree
// gave, never a link built here.
async function insertPage($: EngineInterface, node: PensieveTreeNode): Promise<void> {
  const { contextId } = await read($, tree)
  const link = (await read($, trail)).find(
    one => one.ref === node.ref && one.link !== undefined && (contextId === null || one.contextId === contextId),
  )?.link
  const where = contextId === null ? '' : `, context_id ${contextId}`
  const text = link === undefined ? `“${node.title}” (${node.ref}${where})` : `[${node.title}](${link})`
  await addToPrompt($, text)
}

// /pensieve:status, :pause and :resume belong to the Pensieve plugin, whose
// capture hook is the only thing that may read or change its state. The mod's
// hook on `classic.UserPromptExpansion` hears what the plugin answered and
// draws it as a card. A press on the card runs the plugin's own command for
// the person; `relayed` names it meanwhile, so its answer lands on that card.
async function runPlugin($: EngineInterface, command: string): Promise<void> {
  await update($, relayed, () => command)
  try {
    await $.command.run({ command })
  } catch {
    await $.prompt.fill({ text: `/${command}`, mode: 'replace' })
    $.ui.toast(`Press Enter to run /${command}.`)
  } finally {
    await update($, relayed, () => null)
  }
}

// Shows one Page in the reader pane, by the mod's own read: it binds nothing
// and joins no trail. `turn` says how the pane got here: a new Page, the one
// before, or the next window of this one. Answers why not, or null once shown.
async function openPage(
  $: EngineInterface,
  pane: string,
  reference: string,
  turn: 'open' | 'back' | 'more' = 'open',
  within: number | null = null,
): Promise<string | null> {
  const shown = await shownIn($, pane)
  // An item already on show in its pane is brought forward, not read again.
  if (turn === 'open' && shown.reference === reference && shown.error === null) {
    return (await $.ui.open({ ...PANE_LOOK, id: pane, title: tabTitle(shown), focus: true })).isPlaced
      ? null
      : 'No pane can be shown here.'
  }
  const linked = /\/r\/(\d+)\//.exec(reference)?.[1]
  // A bare reference is read where the session's context is known to be,
  // else where the tree it was opened from, or the item on show, is.
  const contextId =
    linked === undefined ? ((await treeContext($)) ?? within ?? shown.contextId) : Number(linked)
  const opened = await $.ui.open({ ...PANE_LOOK, id: pane, title: tabTitle(shown) })
  if (!opened.isPlaced) {
    return 'No pane can be shown here.'
  }
  // Only a link names a context of its own: a bare reference is read where the conversation is saved.
  if (contextId !== null && isSecondCompany((await read($, capture)).contextId, contextId)) {
    const error = `Not opened: this conversation is saved to ${await savedTo($)}, and reading ${contextName(await read($, names), contextId)} could stop that.`
    await setShown($, pane, old => ({ ...old, isBusy: false, error }))

    return error
  }
  await setShown($, pane, old => ({ ...old, isBusy: true, error: null }))
  try {
    const fetched = await callPensieve($, 'read', {
      identifier: reference,
      // A link carries its own context; a bare reference needs it named.
      ...(linked !== undefined || contextId === null ? {} : { context_id: contextId }),
      ...(turn === 'more' && shown.cursor !== null ? { cursor: shown.cursor } : {}),
    })
    const got = parsePage(fetched.text, turn === 'more' ? shown.kind : undefined)
    // A body that is still the server's envelope is never shown as it came.
    if (ENVELOPE.test(got.body)) {
      throw new Error(NOT_SHOWN)
    }
    const images = await sized($, fetched.images)
    const link = got.link
    if (turn === 'more') {
      await setShown($, pane, old => ({
        ...old,
        body: got.body,
        images,
        children: got.children.length > 0 ? got.children : old.children,
        cursor: got.cursor,
        isBusy: false,
      }))

      return null
    }
    const back =
      turn === 'back' ? shown.back.slice(0, -1) : shown.reference === null ? [] : [...shown.back, shown.reference]
    // A Decision is known by its statement, which the read alone gives.
    const title = got.title ?? ''
    const loaded: PensievePage = {
      reference,
      contextId: got.contextId ?? contextId,
      title,
      ...(link ? { link } : {}),
      kind: got.kind,
      breadcrumb: got.breadcrumb,
      ...(got.purpose ? { purpose: got.purpose } : {}),
      facts: got.facts,
      ...(got.restricted ? { restricted: got.restricted } : {}),
      ...(got.native ? { native: got.native } : {}),
      images,
      body: got.body,
      children: got.children,
      cursor: got.cursor,
      isBusy: false,
      error: null,
      back: back.slice(-BACK_KEPT),
    }
    await setShown($, pane, () => loaded)
    await $.ui.open({ ...PANE_LOOK, id: pane, title: tabTitle(loaded) })

    return null
  } catch (error) {
    // What stays on screen is what was open; a first open that failed keeps its link to the app.
    const link = /^https:\/\//.test(reference) ? reference : undefined
    await setShown($, pane, old => ({
      ...old,
      ...(old.reference === null && link ? { reference, link } : {}),
      isBusy: false,
      error: message(error),
    }))

    return message(error)
  }
}

// The pixel size of each image the engine saved, read from the file's head;
// one whose size cannot be read is left to its link.
async function sized($: EngineInterface, files: readonly string[]): Promise<PensievePage['images']> {
  const images: PensievePage['images'] = []
  for (const file of files) {
    try {
      const size = pngSize((await $.fs.read(file, { as: 'bytes', length: 24 })).base64)
      if (size === null) {
        break
      }
      images.push({ file, ...size })
    } catch {
      // The images are matched to the body by order, so none past a gap is drawn.
      break
    }
  }

  return images
}

async function insertShown($: EngineInterface, pane: string): Promise<void> {
  const shown = await shownIn($, pane)
  const text = shown.link === undefined ? `“${shown.title}” (${shown.reference})` : `[${shown.title}](${shown.link})`
  await addToPrompt($, text)
}

// Opens the tree pane at the whole tree. Where the session knows no context
// the pane offers the member's own: the one picked is the pane's alone, held
// until it is next opened, and told to nothing else. A member with one
// context has nothing to pick.
async function openTree($: EngineInterface): Promise<boolean> {
  const opened = await $.ui.open({ ...PANE_LOOK, id: PANE, title: 'Page tree', focus: true })
  await update($, tree, () => NO_TREE)
  if ((await treeContext($)) === null) {
    const contexts = await callPensieve($, 'list_contexts', {}).then(
      listed => parseContexts(listed.text),
      () => null,
    )
    if (contexts === null) {
      await update($, tree, old => ({ ...old, error: 'Could not list your contexts.' }))

      return opened.isPlaced
    }
    await learnNames($, contexts)
    if (contexts.length > 1) {
      await update($, tree, old => ({ ...old, choices: contexts }))

      return opened.isPlaced
    }
    await update($, tree, old => ({ ...old, chosen: contexts[0]?.id ?? null }))
  }
  await loadBranch($, null)

  return opened.isPlaced
}

// Shows the tree of the context picked in the pane.
async function pickTree($: EngineInterface, chosen: number): Promise<void> {
  await update($, tree, () => ({ ...NO_TREE, chosen }))
  await loadBranch($, null)
}

// The member's settings file as it stands: its keys, `{}` where there is no
// file, null where it cannot be read as an object (which nothing overwrites).
async function readSettings($: EngineInterface): Promise<{ path: string; keys: Record<string, unknown> | null }> {
  const path = `${(await $.env.get('HOME')) ?? ''}/${SETTINGS}`
  try {
    if (!(await $.fs.exists(path))) {
      return { path, keys: {} }
    }
    const kept: unknown = JSON.parse(await $.fs.read(path, { as: 'text', length: SETTINGS_BYTES }))

    return { path, keys: typeof kept === 'object' && kept !== null && !Array.isArray(kept) ? { ...kept } : null }
  } catch {
    return { path, keys: null }
  }
}

// Whether the member asked to review Page changes. Read at each check, so a
// change applies at once; anything but a plain `true` there is off.
async function isReviewOn($: EngineInterface): Promise<boolean> {
  return (await readSettings($)).keys?.[REVIEW_KEY] === true
}

// /pensieve:review on|off writes the member's switch, keeping the file's
// other keys; alone, it says which it is. Answers the line to show.
async function setReview($: EngineInterface, asked: string): Promise<string> {
  const { path, keys } = await readSettings($)
  const isOn = keys?.[REVIEW_KEY] === true
  const what = 'edits, merges, moves and deletions of Pages'
  if (asked !== 'on' && asked !== 'off') {
    return isOn
      ? `Review is on for ${what}. /pensieve:review off turns it off.`
      : `Review is off for ${what}. /pensieve:review on turns it on.`
  }
  const line = `"${REVIEW_KEY}": ${asked === 'on'}`
  if (keys === null) {
    return `Could not read ${path}, so it was left as it is. Add ${line} to it by hand.`
  }
  try {
    await $.fs.write(path, `${JSON.stringify({ ...keys, [REVIEW_KEY]: asked === 'on' }, null, 2)}\n`)
  } catch (error) {
    return `Could not write ${path}: ${message(error)}. Add ${line} to it by hand.`
  }

  return asked === 'on' ? `Review is on for ${what}, in every session.` : `Review is off for ${what}.`
}

// Puts one write to the person in a pane of its own and waits for them, with
// no time limit: a write that waits is right, one that runs unread is not.
// Answers their choice, or null where no pane could ask (none placed, or the
// mod unloaded while it waited), which leaves the call to the engine.
async function reviewWrite(
  $: EngineInterface,
  callId: string,
  tool: string,
  input: Record<string, unknown>,
): Promise<'save' | 'skip' | null> {
  const id = `review-${callId.replace(/[^A-Za-z0-9_-]/g, '').slice(-48)}`
  const pane = { ...PANE_LOOK, id, title: 'Review', focus: true } as const
  await update($, reviews, old => ({ ...old, [id]: { tool, input } }))
  await resolveName($, input.context_id)
  try {
    // Opened first without waiting: a pane left undrawn would never be answered.
    if (!(await $.ui.open(pane)).isPlaced) {
      await $.ui.close({ id })

      return null
    }
    const closed = await $.ui.open({ ...pane, wait: true })
    if (!closed.isPlaced || closed.origin?.kind === 'unload') {
      return null
    }

    // Skip, Escape and the close mark all decline.
    return closed.value === 'save' ? 'save' : 'skip'
  } catch {
    return null
  } finally {
    await update($, reviews, old => Object.fromEntries(Object.entries(old).filter(([key]) => key !== id)))
  }
}

// The engine's own close mark does nothing on a pane docked in the terminal
// (2.1.340), so a pane draws a Close of its own there and nowhere else.
function hasOwnClose(e: { surface: string; props: { placement?: string } }): boolean {
  return e.surface === 'terminal' && e.props.placement !== 'inline'
}

export const register: Register = on => {
  on('tool.call', async ($, e, next) => {
    const tool = pensieveTool(String(e.tool))
    const ran = await next(e)
    // A call a mod raised is not the conversation's: it joins no trail, no
    // sources row, and names no context for the tree pane.
    if (tool === null || e.tool_use_id.startsWith(MOD_CALL) || ran.deny !== undefined || ran.isError === true) {
      return ran
    }
    const text = unwrap(ran.text ?? ran.result)
    if (text !== null) {
      try {
        const input: Record<string, unknown> = { ...e }
        const call = { isMain: e.agentId === undefined, input }
        await recordCall($, tool, call, text)
      } catch (error) {
        $.ui.log(`pensieve: a ${tool.name} call was not recorded: ${message(error)}`, { to: 'debug' })
      }
    }

    return ran
  }).catch(($, e, next) => next(e))

  // The Pensieve plugin's PreToolUse command hook binds a call's id to this
  // conversation, and the server then counts the call as the conversation
  // using that company. The mod's own fetches must bind nothing, so the hooks
  // beneath never hear them. The call still runs: no answer is no decision.
  on('classic.PreToolUse', async ($, e, next) => {
    const tool = pensieveTool(String(e.tool))
    const isOwn =
      tool !== null &&
      FETCHED.includes(tool.name) &&
      e.tool_use_id.startsWith(MOD_CALL) &&
      (await read($, fetches)) > 0

    return isOwn ? {} : next(e)
  }).catch(($, e, next) => next(e))

  // A model's write to Pensieve is put to the person once, in every mode, in a
  // pane that shows what will be written. Its answer stands in place of the
  // engine's own prompt, so nobody is asked twice.
  on('tool.check', async ($, e, next) => {
    const verdict = await next(e)
    const tool = pensieveTool(String(e.tool))
    const input = e.input
    // Nothing to review: not a write, not the model's own real call, already
    // refused, or nobody here to answer (`-p`, a host, an agent's loop).
    if (
      tool === null ||
      !REVIEWED.includes(tool.name) ||
      verdict.decision === 'deny' ||
      e.approver !== 'person' ||
      e.agentId !== undefined ||
      e.tool_use_id === undefined ||
      e.tool_use_id.startsWith(MOD_CALL) ||
      typeof input !== 'object' ||
      input === null ||
      !(await isReviewOn($))
    ) {
      return verdict
    }
    const answer = await reviewWrite($, e.tool_use_id, tool.name, { ...input })
    if (answer === 'save') {
      return { decision: 'allow', reason: 'The person reviewed this write and chose Save.' }
    }
    if (answer === 'skip') {
      return { decision: 'deny', reason: REVIEW_DECLINED }
    }

    // No pane here: the engine's prompt asks, with the short form above it.
    return verdict.decision === 'allow' ? { decision: 'ask', reason: REVIEW_REASON } : verdict
  }).catch(($, e, next) => next(e))

  on('turn.complete', async ($, e, next) => {
    const done = await next(e)
    if (e.agentId === undefined) {
      try {
        await closeTurn($, e.turnId, e.reason === 'answer')
      } catch (error) {
        $.ui.log(`pensieve: the sources row was not placed: ${message(error)}`, { to: 'debug' })
      }
    }

    return done
  })

  // The indicator floats from a cell beside the prompt that takes no room.
  // Nothing is drawn until something of Pensieve is known to this session.
  on('ui.render', { component: 'BesidePrompt' }, async ($, e, next) => {
    const known = await read($, capture)
    const isKnown = known.saving !== 'unknown' || (await read($, server)) !== null
    if (!isKnown || e.props.floatColumns < 3) {
      return next(e)
    }

    return drawIndicator($.ui.resolve(e), known, await savedTo($), e.props.floatColumns)
  })

  on('ui.render', { component: 'Ask' }, async ($, e, next) => {
    const beneath = await next(e)
    const tool = pensieveTool(e.props.tool)
    const input = e.props.input
    const isReviewed = tool !== null && REVIEWED.includes(tool.name)
    if (!isReviewed || typeof input !== 'object' || input === null || !(await isReviewOn($))) {
      return beneath
    }

    return drawReview($.ui.resolve(e), tool.name, { ...input }, { beneath }, await read($, names)) ?? beneath
  })

  on('ui.render', { component: 'Pane' }, async ($, e, next) => {
    const id = e.requestId ?? ''
    const held = (await read($, reviews))[id]
    if (held === undefined) {
      return next(e)
    }
    const actions = {
      onSave: () => $.ui.close({ id, value: 'save' }),
      onSkip: () => $.ui.close({ id, value: 'skip' }),
    }
    const drawn = drawReview($.ui.resolve(e), held.tool, held.input, { actions, seat: seatOf(e.props, e.surface) }, await read($, names))

    return drawn ?? next(e)
  })

  on('ui.render', { component: 'Placed' }, async ($, e, next) => {
    if (e.props.plugin !== $.plugin.name) {
      return next(e)
    }
    const ui = $.ui.resolve(e)
    const { id } = e.props
    if (id.startsWith('status-')) {
      return drawStatus(ui, await read($, capture), await savedTo($), (await read($, relayed)) !== null, {
        onPause: () => runPlugin($, 'pensieve:pause'),
        onResume: () => runPlugin($, 'pensieve:resume'),
      })
    }
    const sources = (await read($, bands))[id]
    if (sources === undefined) {
      return next(e)
    }

    return drawSources(ui, id, sources, (await read($, expanded)).includes(id), {
      onToggle: () => update($, expanded, open => (open.includes(id) ? open.filter(one => one !== id) : [...open, id])),
      onOpen: one => openPage($, readerId(one.link ?? one.ref, e.surface !== 'terminal'), one.link ?? one.ref),
    })
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) =>
    drawPane($.ui.resolve(e), await read($, tree), await read($, trail), await read($, names), seatOf(e.props, e.surface), {
      onToggle: (node, isOpen) => (isOpen ? closeBranch($, node) : loadBranch($, node)),
      onInsert: node => insertPage($, node),
      onPick: chosen => pickTree($, chosen),
      onOpen: async node =>
        openPage($, readerId(node.ref, e.surface !== 'terminal'), node.ref, 'open', (await read($, tree)).contextId),
      ...(hasOwnClose(e) ? { onClose: () => $.ui.close({ id: PANE }) } : {}),
    }),
  )

  on('ui.render', { component: 'Pane' }, async ($, e, next) => {
    const pane = e.requestId ?? ''
    if (!isReader(pane)) {
      return next(e)
    }

    // What a link in the pane opens stays in the pane: each tab keeps its own way back.
    return drawPage($.ui.resolve(e), await shownIn($, pane), seatOf(e.props, e.surface), {
      onOpen: reference => openPage($, pane, reference),
      onMore: async () => openPage($, pane, (await shownIn($, pane)).reference ?? '', 'more'),
      onBack: async () => openPage($, pane, (await shownIn($, pane)).back.at(-1) ?? '', 'back'),
      onInsert: () => insertShown($, pane),
      ...(hasOwnClose(e) ? { onClose: () => $.ui.close({ id: pane }).then(() => forget($, pane)) } : {}),
    })
  })

  // The person's own close of a reader pane; the pane's own Close button forgets it itself.
  on('ui.close', async ($, e, next) => {
    const closed = await next(e)
    if (isReader(e.id)) {
      await forget($, e.id)
    }

    return closed
  })

  on('classic.UserPromptExpansion', async ($, e, next) => {
    const answered = await next(e)
    // The module's own commands: answered here, so the skill's file is never read.
    if (answered.block === undefined && e.expansion_type === 'slash_command') {
      if (e.command_name === TREE_COMMAND) {
        const block = (await openTree($)) ? 'The Page tree is open.' : 'No pane can be shown here.'

        return { ...answered, block, suppressOriginalPrompt: true }
      }
      if (e.command_name === REVIEW_COMMAND) {
        return { ...answered, block: await setReview($, e.command_args.trim().toLowerCase()), suppressOriginalPrompt: true }
      }
    }
    if (CAPTURE_COMMANDS.includes(e.command_name) && answered.block !== undefined) {
      const known = parseCapture(answered.block)
      if (known !== null) {
        await setCapture($, known)
        // The answer goes on the card whose button asked, else on a new one.
        const isOnCard =
          (await read($, relayed)) === e.command_name ||
          (await $.ui.place({ id: `status-${Date.now().toString(36)}` })).isPlaced
        // The card shows every line the plugin answered, so the engine's
        // own row need not repeat them. It cannot be drawn or left out.
        if (isOnCard && known.fields !== undefined) {
          return { ...answered, block: STATUS_SHOWN }
        }
      }
    }

    return answered
  }).catch(($, e, next) => next(e))

  on('classic.SessionStart', async ($, e, next) => {
    const answered = await next(e)
    await readBriefing($, answered.additionalContext)

    return answered
  }).catch(($, e, next) => next(e))

  on('classic.UserPromptSubmit', async ($, e, next) => {
    const answered = await next(e)
    await readBriefing($, answered.additionalContext)

    return answered
  }).catch(($, e, next) => next(e))
}
