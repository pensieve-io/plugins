import { atom, read, update } from 'claude-code'
import type {
  EngineInterface,
  Register,
} from 'claude-code'

import type { PensieveCapture, PensieveContext, PensieveRef, PensieveTree, PensieveTreeNode } from '../types'
import { parseCapture, parseContexts, parseRead, parseTree, pensieveTool, unwrap } from './parse'
import type { PensieveTool } from './parse'
import { drawIndicator, drawPane, drawSources, drawStatus, contextName, fold, foldAt, seatOf } from './views'

const PANE = 'pensieve-tree'
const TRAIL_KEPT = 500
const BANDS_KEPT = 50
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
// What this mod fetches for itself, for a context's name and the tree pane.
const FETCHED = ['list_contexts', 'get_tree']
// What stands in the engine's own row once the status card shows the plugin's answer.
const STATUS_SHOWN = 'Shown in the Pensieve status card above.'
// The pane paints nothing under its body, so the terminal's own
// background shows through in place of the engine's pane surface.
const PANE_LOOK = { closeOnEscape: true, backgroundColor: 'transparent' } as const
const CAPTURE_COMMANDS = ['pensieve:status', 'pensieve:pause', 'pensieve:resume']
// The plugin's own skill this module answers. A command's name takes no
// colon (2.1.340), so a skill is what gives it the plugin's prefix; where
// the module is not loaded the skill's file says so in its place.
const TREE_COMMAND = 'pensieve:tree'
const NO_TREE: PensieveTree = { generation: 0, contextId: null, nodes: [], busy: null, error: null, choices: [] }
// The server's own words for a conversation whose saving it stopped.
const CAPTURE_STOPPED = 'Transcript saving is off for the rest of this conversation'

const trail = atom({ plugin: 'pensieve', key: 'trail' } as const, [], { shape: 'trail-1' })
// The context the conversation's newest Pensieve call named, where one did.
const lastContext = atom({ plugin: 'pensieve', key: 'lastContext' } as const, null)
const pending = atom(
  { plugin: 'pensieve', key: 'pending' } as const,
  [],
  { shape: 'sources-4' },
)
const bands = atom({ plugin: 'pensieve', key: 'bands' } as const, {}, { shape: 'bands-4' })
const server = atom({ plugin: 'pensieve', key: 'server' } as const, null)
const NO_CAPTURE: PensieveCapture = { saving: 'unknown', fields: [] }
const capture = atom(
  { plugin: 'pensieve', key: 'capture' } as const,
  NO_CAPTURE,
  { shape: 'capture-2' },
)
const tree = atom(
  { plugin: 'pensieve', key: 'tree' } as const,
  NO_TREE,
  { shape: 'tree-4' },
)
const fetches = atom({ plugin: 'pensieve', key: 'fetches' } as const, 0)
const expanded = atom({ plugin: 'pensieve', key: 'expanded' } as const, [])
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
    const contexts = parseContexts(await callPensieve($, 'list_contexts', {}))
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

function merge(list: readonly PensieveRef[], refs: readonly PensieveRef[]): PensieveRef[] {
  const isSame = (a: PensieveRef, b: PensieveRef) => a.ref === b.ref && a.contextId === b.contextId

  return [...list.filter(old => !refs.some(ref => isSame(old, ref))), ...refs].slice(-TRAIL_KEPT)
}

// Calls a Pensieve tool on the session's own connection for the mod itself,
// and answers its text. The count of fetches in flight is how the
// `classic.PreToolUse` hook knows a call is the mod's own and not the
// conversation's.
async function callPensieve($: EngineInterface, tool: string, args: Record<string, unknown>): Promise<string> {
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

      return text
    }
  } finally {
    await update($, fetches, count => Math.max(0, count - 1))
  }
  throw failure
}

async function setCapture($: EngineInterface, known: Partial<PensieveCapture>): Promise<void> {
  // The plugin names a context "Name - id", or by its id alone where it holds
  // no name: the id is kept either way, and the name shown where there is one.
  const stated = /^(?:(.+) - )?(\d+)$/.exec(known.context ?? '')
  if (stated?.[2] === undefined) {
    await update($, capture, old => ({ ...old, ...known }))

    return
  }
  const [, name, id] = stated
  const { context: _, ...rest } = known
  await update($, capture, old => ({ ...old, ...rest, ...(name ? { context: name } : {}), contextId: Number(id) }))
  if (name) {
    await update($, names, old => (old[id] === undefined ? { ...old, [id]: name } : old))
  } else {
    await resolveName($, Number(id))
  }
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
  const named = call.input.context_id
  if (typeof named === 'number') {
    await update($, lastContext, () => named)
  }
  if (tool.name !== 'read') return
  const ref = parseRead(text)
  if (ref === null) return
  await update($, trail, list => merge(list, [ref]))
  if (call.isMain) await update($, pending, list => merge(list, [ref]))
}

// Only place a row when the answer has references the member can open.
async function closeTurn($: EngineInterface, turnId: string, hasAnswered: boolean): Promise<void> {
  const sources = await read($, pending)
  if (sources.length === 0) {
    return
  }
  await update($, pending, () => ([]))
  if (!hasAnswered) {
    return
  }
  const id = `sources-${turnId.replace(/[^\w-]/g, '')}`
  await update($, bands, all =>
    Object.fromEntries([...Object.entries(all), [id, sources] as const].slice(-BANDS_KEPT)),
  )
  await $.ui.place({ id })
}

// The context the tree pane shows: the one this conversation is saved to, so
// the pane's own fetch is never its second company. Where that is not known,
// the one the session's newest Pensieve call named, else none.
async function treeContext($: EngineInterface): Promise<number | null> {
  const saved = (await read($, capture)).contextId
  if (saved !== undefined) {
    return saved
  }

  return read($, lastContext)
}

// Changes the tree only while it is still the one `generation` names. Each
// opening of the pane and each context picked starts a new generation, so a
// fetch that lands late never writes one company's rows into another's tree.
function changeTree($: EngineInterface, generation: number, change: (old: PensieveTree) => PensieveTree): Promise<unknown> {
  return update($, tree, old => (old.generation === generation ? change(old) : old))
}

// Fetches one branch, two levels as the server returns them, and splices it
// in under its parent. Nothing walks the tree: a branch is fetched when asked.
async function loadBranch($: EngineInterface, parent: PensieveTreeNode | null): Promise<void> {
  const { generation, contextId } = await read($, tree)
  if (contextId === null) {
    return
  }
  await changeTree($, generation, old => ({ ...old, busy: parent?.ref ?? 'root', error: null }))
  try {
    const fetched = await callPensieve($, 'get_tree', {
      include_summaries: false,
      context_id: contextId,
      ...(parent === null ? {} : { parent: parent.ref }),
    })
    const whole = parseTree(fetched)
    if (whole === null) {
      throw new Error('Could not read the Page tree.')
    }
    // One level at a time: the levels beneath open when their own branch is opened.
    const outline = foldAt(whole, 1)
    await changeTree($, generation, old => {
      if (parent === null) {
        return { ...old, nodes: outline, busy: null }
      }
      const at = old.nodes.findIndex(node => node.ref === parent.ref)
      const held = old.nodes[at]
      // The row went while its branch was fetched: there is nowhere to put it.
      if (held === undefined) {
        return { ...old, busy: null }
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
    await changeTree($, generation, old => ({ ...old, busy: null, error: message(error) }))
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
  const filled = await $.prompt.fill({ text: `${text} `, mode: 'insert' })
  if (!filled.isFilled) {
    $.ui.toast('Could not add to the prompt.')
  }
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

// Opens the tree pane at the whole tree of the conversation's context. Where
// the session knows no context the pane offers the member's own: the one
// picked is the pane's alone, held until it is next opened, and told to
// nothing else. A member with one context has nothing to pick.
async function openTree($: EngineInterface): Promise<boolean> {
  const opened = await $.ui.open({ ...PANE_LOOK, id: PANE, title: 'Page tree', focus: true })
  const known = await treeContext($)
  const { generation } = await update($, tree, old => ({ ...NO_TREE, generation: old.generation + 1, contextId: known }))
  if (known === null) {
    const contexts = await callPensieve($, 'list_contexts', {}).then(parseContexts, () => null)
    if (contexts === null) {
      await changeTree($, generation, old => ({ ...old, error: 'Could not list your contexts.' }))

      return opened.isPlaced
    }
    await learnNames($, contexts)
    const only = contexts.length === 1 ? contexts[0] : undefined
    await changeTree($, generation, old => (only === undefined ? { ...old, choices: contexts } : { ...old, contextId: only.id }))
  }
  await loadBranch($, null)

  return opened.isPlaced
}

// Shows the tree of the context picked in the pane.
async function pickTree($: EngineInterface, chosen: number): Promise<void> {
  await update($, tree, old => ({ ...NO_TREE, generation: old.generation + 1, contextId: chosen }))
  await loadBranch($, null)
}

// A new conversation in the same session (`/clear`) is saved, and may work,
// somewhere else: what was known of the old one is not carried into it.
async function forgetConversation($: EngineInterface): Promise<void> {
  await update($, capture, () => NO_CAPTURE)
  await update($, lastContext, () => null)
  await update($, pending, () => [])
  await update($, trail, () => [])
  await update($, tree, old => ({ ...NO_TREE, generation: old.generation + 1 }))
}

// The engine's own close mark does nothing on a pane docked in the terminal
// (2.1.340), so a pane draws a Close of its own there and nowhere else.
function hasOwnClose(e: { surface: string; props: { placement?: string } }): boolean {
  return e.surface === 'terminal' && e.props.placement !== 'inline'
}

export const register: Register = on => {
  // Every tool call passes here, since a matcher on the tool's name is more
  // than the compiler can narrow (TS2589 with MCP tools connected). Any call
  // but Pensieve's goes straight on.
  on('tool.call', async ($, e, next) => {
    const tool = pensieveTool(String(e.tool))
    if (tool === null) {
      return next(e)
    }
    const ran = await next(e)
    // A call a mod raised is not the conversation's: it joins no trail, no
    // sources row, and names no context for the tree pane.
    if (e.tool_use_id.startsWith(MOD_CALL) || ran.deny !== undefined || ran.isError === true) {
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

    return drawSources(ui, id, sources, (await read($, expanded)).includes(id), () =>
      update($, expanded, open => (open.includes(id) ? open.filter(one => one !== id) : [...open, id])),
    )
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) =>
    drawPane($.ui.resolve(e), await read($, tree), await read($, trail), await read($, names), seatOf(e.props, e.surface), {
      onToggle: (node, isOpen) => (isOpen ? closeBranch($, node) : loadBranch($, node)),
      onInsert: node => insertPage($, node),
      onPick: chosen => pickTree($, chosen),
      ...(hasOwnClose(e) ? { onClose: () => $.ui.close({ id: PANE }) } : {}),
    }),
  )

  on('classic.UserPromptExpansion', async ($, e, next) => {
    const answered = await next(e)
    // The module's own command: answered here, so the skill's file is never read.
    if (answered.block === undefined && e.expansion_type === 'slash_command' && e.command_name === TREE_COMMAND) {
      const block = (await openTree($)) ? 'The Page tree is open.' : 'No pane can be shown here.'

      return { ...answered, block, suppressOriginalPrompt: true }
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
    if (e.source === 'clear') {
      await forgetConversation($)
    }
    await readBriefing($, answered.additionalContext)

    return answered
  }).catch(($, e, next) => next(e))

  on('classic.UserPromptSubmit', async ($, e, next) => {
    const answered = await next(e)
    await readBriefing($, answered.additionalContext)

    return answered
  }).catch(($, e, next) => next(e))
}
