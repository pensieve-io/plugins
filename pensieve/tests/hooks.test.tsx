import { expect, mock, test } from 'claude-code/testing'
import type { On } from 'claude-code'

import { CONTEXTS, PAGE, STATUS, TREE, wrapped } from './fixtures'

const SURFACES = ['terminal', 'desktop', 'vscode'] as const
const READ = 'mcp__plugin_pensieve_pensieve__read'
const PANE = {
  plugin: 'pensieve',
  component: 'Pane',
  requestId: 'pensieve-tree',
  props: {
    title: 'Pensieve tree',
    isFocused: true,
    bodyColumns: 60,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 30 },
    view: {},
  },
} as const

// A tool call as the model makes it. The kit types `$.tool.call` by every
// connected tool's own arguments, which the compiler cannot finish for an MCP
// name (TS2589); a call here needs only the name and its arguments.
function call($: { tool: { call: unknown } }, input: { tool: string } & Record<string, unknown>) {
  const raise = $.tool.call as (input: Record<string, unknown>) => Promise<{ isError?: true; text?: string; deny?: string }>

  return raise(input)
}

// The person's own run of one of the plugin's skills, as the engine raises it.
function typed(name: string, args = '') {
  return { expansion_type: 'slash_command', command_name: name, command_args: args, prompt: '' } as const
}

// Runs the mod's own command: the skill named for it, which the mod answers.
function openTree($: { classic: { UserPromptExpansion: unknown } }) {
  const raise = $.classic.UserPromptExpansion as (input: ReturnType<typeof typed>) => Promise<{ block?: string; suppressOriginalPrompt?: true }>

  return raise(typed('pensieve:tree'))
}

function turn(turnId: string) {
  return { turnId, reason: 'answer', answer: 'Done.', durationMs: 1200, isAborted: false } as const
}

type Beneath = {
  /** What each Pensieve tool answers, by tool name (`mcp.call`) or full name (`tool.call`). */
  texts?: Record<string, string>
  hasFailingTools?: true
  /** What the plugin's capture hook answers a command with. */
  block?: () => string
  /** Holds each of the mod's own fetches open: `entered` is told one began, and it ends with `released`. */
  hold?: { entered: () => void; released: Promise<void> }
  /** Holds one fetch open, by the context it names, until its promise ends. */
  holds?: Record<number, Promise<void>>
  /** Ends when a command the mod runs for the person has run. */
  running?: Promise<void>
  /** Where the surface places no card. */
  hasNoCards?: true
}

// What sits beneath the mod in every test: each hook stands for the engine.
function engine(on: On, { texts = {}, hasFailingTools, block, hold, holds, running, hasNoCards }: Beneath = {}) {
  const seen = { bound: [] as string[], toasts: [] as string[], placed: [] as string[], filled: [] as string[], asked: [] as Record<string, unknown>[], ran: [] as string[] }
  on('ui.toast', (_, e) => {
    seen.toasts.push(e.text)

    return { value: undefined }
  })
  on('ui.place', (_, e) => {
    if (hasNoCards) {
      return { value: { isPlaced: false, reason: 'no-surface' } }
    }
    seen.placed.push(e.id)

    return { value: { isPlaced: true, requestId: e.id } }
  })
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('ui.close', () => ({ value: undefined }))
  on('command.run', async (_, e) => {
    seen.ran.push(e.command)
    await running

    return {}
  })
  on('prompt.fill', (_, e) => {
    seen.filled.push(e.text)

    return { isFilled: true, text: e.text, cursor: e.text.length }
  })
  on('turn.complete', () => ({ text: 'done' }))
  // The plugin's capture hook answers its own commands and any other; the mod's skills it leaves alone.
  on('classic.UserPromptExpansion', (_, e) =>
    block === undefined || e.command_name === 'pensieve:tree' ? {} : { block: block(), suppressOriginalPrompt: true },
  )
  on('tool.call', (_, e) =>
    hasFailingTools
      ? { isError: true, result: 'not found', text: 'not found' }
      : {
          result: {},
          text: wrapped(texts[String(e.tool)] ?? texts[String(e.tool).split('__').at(-1) ?? ''] ?? ''),
        },
  )
  // The Pensieve plugin's command hook, which binds each call it hears.
  on('classic.PreToolUse', (_, e) => {
    seen.bound.push(e.tool_use_id)

    return {}
  })
  on('mcp.call', async (_, e) => {
    seen.asked.push({ tool: e.tool, ...e.args })
    const text = texts[e.tool]
    if (text === undefined) {
      return { deny: 'not connected' }
    }
    hold?.entered()
    await hold?.released
    await holds?.[Number(e.args.context_id)]

    return {
      value: {
        content: [{ type: 'text', text: JSON.stringify({ result: text }) }],
        isError: false,
      },
    }
  })
  on('ui.render', ($, e) => {
    const { Text } = $.ui.resolve(e)

    return <Text>engine</Text>
  })

  return seen
}

test('a row or a pane that is not the mod\'s is left to the engine', async ($, on) => {
  engine(on)
  for (const surface of SURFACES) {
    const placed = await $.ui.mount({ plugin: 'other', component: 'Placed', surface, props: { id: 'sources-t1', plugin: 'other' } })
    expect((await placed.find({ type: 'Text' }))?.text).toBe('engine')
    await placed.unmount()
    const pane = await $.ui.mount({ ...PANE, requestId: 'someone-elses', surface })
    expect((await pane.find({ type: 'Text' }))?.text).toBe('engine')
    await pane.unmount()
  }
})

test('a failed read leaves no trail', async ($, on) => {
  const seen = engine(on, { hasFailingTools: true })
  await call($, { tool: READ, identifier: 'page:23' })
  await $.turn.complete(turn('t1'))
  expect(seen.placed).toEqual([])
})

test('an answer that read Pensieve gets one sources row, and only then', async ($, on) => {
  const seen = engine(on, { texts: { [READ]: PAGE } })
  await $.turn.complete(turn('t0'))
  expect(seen.placed).toEqual([])

  await call($, { tool: READ, identifier: 'page:23' })
  await call($, { tool: 'mcp__plugin_pensieve_pensieve__search', query: 'capture' })
  await $.turn.complete(turn('t1'))
  expect(seen.placed).toEqual(['sources-t1'])

  for (const surface of SURFACES) {
    const ui = await $.ui.mount({ plugin: 'pensieve', component: 'Placed', surface, props: { id: 'sources-t1', plugin: 'pensieve' } })
    expect((await ui.find({ type: 'Button', key: 'toggle:sources-t1' }))?.text).toBe('Read 1 Page ▸')
    // Closed or open, the row names what was read as a link to it in Pensieve, exactly as the read gave it.
    expect((await ui.find({ type: 'Link' }))?.props.href).toBe('https://app.pensieve.uk/r/4242/page/23')
    await ui.press({ key: 'toggle:sources-t1' })
    expect((await ui.find({ type: 'Button', key: 'toggle:sources-t1' }))?.text).toBe('Read 1 Page ▾')
    expect((await ui.findAll({ type: 'Link' })).map(link => link.props.href)).toEqual(['https://app.pensieve.uk/r/4242/page/23'])
    await ui.press({ key: 'toggle:sources-t1' })
    await ui.unmount()
  }

  // The tally is the turn's: the next answer starts from nothing.
  await $.turn.complete(turn('t2'))
  expect(seen.placed).toEqual(['sources-t1'])
})

test("the indicator follows the plugin's own answers", async ($, on) => {
  let answer = STATUS
  engine(on, { block: () => answer })
  const kept = await $.classic.UserPromptExpansion(typed('pensieve:status'))
  // The card drawn for it holds every line, so the engine's own row is one.
  expect(kept).toEqual({ block: 'Shown in the Pensieve status card above.', suppressOriginalPrompt: true })
  expect((await indicator($))?.trimEnd()).toBe('֎ Harbour Analytics ● saving')

  answer = 'Pensieve: saving is paused for this conversation. Nothing from here on is saved.'
  await $.classic.UserPromptExpansion(typed('pensieve:pause'))
  expect((await indicator($))?.trimEnd()).toBe('֎ Harbour Analytics ● paused')

  // Another command's block, or words the mod does not know, change nothing.
  await $.classic.UserPromptExpansion(typed('deploy'))
  answer = 'Pensieve: something new.'
  await $.classic.UserPromptExpansion(typed('pensieve:resume'))
  expect((await indicator($))?.trimEnd()).toBe('֎ Harbour Analytics ● paused')
})

test('the tree pane fetches lazily and inserts a Page', async ($, on) => {
  const seen = engine(on, { texts: { get_tree: TREE, [READ]: PAGE } })
  await call($, { tool: READ, identifier: 'page:23', context_id: 4242 })
  for (const surface of SURFACES) {
    seen.asked.length = 0
    seen.filled.length = 0
    const opened = await openTree($)
    expect(opened).toEqual({ block: 'The Page tree is open.', suppressOriginalPrompt: true })

    const ui = await $.ui.mount({ ...PANE, surface })
    // One fetch for the pane, two levels, in the context the session used.
    expect(seen.asked).toEqual([{ tool: 'get_tree', include_summaries: false, context_id: 4242 }])
    // The terminal's docked pane has a Close of its own; a surface with a working close mark has none.
    expect(await ui.find({ type: 'Button', key: 'close' }))[surface === 'terminal' ? 'toBeDefined' : 'toBeUndefined']()
    expect(await ui.find({ type: 'Text', text: '+ add to prompt · ↗ open in Pensieve' })).toBeDefined()
    // Each row links to its Page in the app, in the context the tree is of.
    expect((await ui.findAll({ type: 'Link' })).map(link => link.props.href)).toContain('https://app.pensieve.uk/r/4242/page/21')
    // The connectors are drawn only where every character is one width.
    const rules = (await ui.findAll({ type: 'Text' })).map(one => one.text)
    expect(rules.includes('╰ ')).toBe(surface === 'terminal')
    expect(rules.some(rule => /[│├╰]/.test(rule))).toBe(surface === 'terminal')
    expect(rules.includes('  ')).toBe(surface !== 'terminal')
    // One row carries the accent: the Page read this session.
    expect(await readMarks(ui)).toBe(1)

    // A Page read this session goes in by the link its read returned.
    await ui.press({ key: 'insert:page:23' })
    // One not read goes in by the reference the tree itself gave.
    await ui.press({ key: 'insert:page:21' })
    expect(seen.filled).toEqual([
      '[Customer feedback](https://app.pensieve.uk/r/4242/page/23) ',
      '“Team plan” (page:21, context_id 4242) ',
    ])

    seen.asked.length = 0
    await ui.press({ key: 'toggle:page:22' })
    expect(seen.asked).toEqual([{ tool: 'get_tree', include_summaries: false, context_id: 4242, parent: 'page:22' }])
    await ui.unmount()
  }
})

test('a pane whose fetch fails says so and draws no tree', async ($, on) => {
  engine(on, { texts: { get_tree: 'Something that is not a tree', list_contexts: ONE } })
  await openTree($)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: 'Could not read the Page tree.' })).toBeDefined()
  // No row of a tree, and on the desktop no Close of the pane's own.
  expect(await ui.findAll({ type: 'Button' })).toHaveLength(0)
  await ui.unmount()
})

test("the mod's own fetches bind nothing and are not the conversation's", async ($, on) => {
  const tree = 'mcp__plugin_pensieve_pensieve__get_tree'
  let release = () => {}
  let entered = () => {}
  const fetching = new Promise<void>(resolve => {
    entered = resolve
  })
  const released = new Promise<void>(resolve => {
    release = resolve
  })
  const seen = engine(on, { texts: { get_tree: TREE, [READ]: PAGE, list_contexts: ONE }, hold: { entered, released } })

  // While the pane's fetch is in flight, a session raises it as a tool call under a mod's id.
  const opening = openTree($)
  await fetching
  await call($, { tool: tree, tool_use_id: 'toolu_plugin_fetch', include_summaries: false, context_id: 4243 })
  // The model's own call in the same moment is still heard.
  await call($, { tool: READ, tool_use_id: 'toolu_01model', identifier: 'page:23' })
  release()
  await opening
  expect(seen.bound).toEqual(['toolu_01model'])

  // The fetch named no context for the pane and is no source of the answer.
  seen.asked.length = 0
  await openTree($)
  expect(seen.asked).toEqual([{ tool: 'list_contexts' }, { tool: 'get_tree', include_summaries: false, context_id: 4242 }])
  await $.turn.complete(turn('t1'))
  const row = await $.ui.mount({ plugin: 'pensieve', component: 'Placed', surface: 'terminal', props: { id: 'sources-t1', plugin: 'pensieve' } })
  expect((await row.find({ type: 'Button', key: 'toggle:sources-t1' }))?.text).toBe('Read 1 Page ▸')
  await row.unmount()

  // With no fetch in flight, a call under a mod's id is another mod's: heard as any call.
  await call($, { tool: tree, tool_use_id: 'toolu_plugin_other', context_id: 4242 })
  expect(seen.bound).toEqual(['toolu_01model', 'toolu_plugin_other'])
})

// What the cell beside the prompt says, or null where the mod draws none.
async function indicator($: { ui: { mount: unknown } }, floatColumns = 160) {
  const mount = $.ui.mount as (drawing: Record<string, unknown>) => Promise<{ findAll: (query: { type: string }) => Promise<{ text?: string }[]>; unmount: () => Promise<void> }>
  const ui = await mount({
    plugin: 'pensieve',
    component: 'BesidePrompt',
    surface: 'terminal',
    props: { maxColumns: 0, floatRows: 0, floatColumns, isWorking: false, view: {} },
  })
  const texts = await ui.findAll({ type: 'Text' })
  await ui.unmount()

  const said = texts.slice(0, 4).map(text => text.text ?? '').join('')

  return said.startsWith('֎ ') ? said.replace(/engine$/, '') : null
}

test('the indicator takes no room beside the prompt, and is drawn before a context is known', async ($, on) => {
  engine(on, { texts: { [READ]: PAGE }, block: () => STATUS })
  expect(await indicator($)).toBe('֎ no context yet ●')
  await call($, { tool: READ, identifier: 'page:23' })
  expect(await indicator($)).toBe('֎ no context yet ●')
  await $.classic.UserPromptExpansion(typed('pensieve:status'))
  expect(await indicator($)).toBe('֎ Harbour Analytics ● saving')
  // Where the footer's row is short it is the two marks, and the words are /pensieve:status's.
  expect(await indicator($, 20)).toBe('֎ ●')

  // The cell itself is no columns wide: what shows floats from it, with no ground of its own.
  const ui = await $.ui.mount({ plugin: 'pensieve', component: 'BesidePrompt', surface: 'terminal', props: { maxColumns: 0, floatRows: 0, floatColumns: 160, isWorking: false, view: {} } })
  const boxes = await ui.findAll({ type: 'Box' })
  expect(boxes.some(box => box.props.width === 0)).toBe(true)
  expect(boxes.some(box => box.props.position === 'absolute' && box.props.right === 0)).toBe(true)
  expect(boxes.some(box => 'backgroundColor' in box.props || 'borderStyle' in box.props)).toBe(false)
  await ui.unmount()
})

test('the briefing names the context the conversation is saved to', async ($, on) => {
  engine(on)
  const id = 'session-1'
  on('session.id', () => ({ value: id }))
  const note = `Context: 4242. This conversation works in this company: pass context_id=4242 on Pensieve tools.\nContext name: Harbour Analytics\nThis conversation is being saved to Pensieve as https://app.pensieve.uk/r/4242/conversation/${id}`
  on('classic.UserPromptSubmit', () => ({ additionalContext: [note] }))
  await $.classic.UserPromptSubmit({ prompt: 'hello' })
  expect((await indicator($))?.trimEnd()).toBe('֎ Harbour Analytics ● saving')
})

const SAVE = 'mcp__plugin_pensieve_pensieve__save_data'

const BRAND = '#A78BFA'
// The listing of a member with one context: the tree pane has nothing to ask.
const ONE = CONTEXTS.split('\n').filter(line => !line.includes('(id: `4243`')).join('\n').replace('2 context(s)', '1 context(s)')

// How many rows of a tree carry the accent: the Pages read this session.
async function readMarks(ui: { findAll: (query: { type: 'Text' }) => Promise<{ text: string; props: Record<string, unknown> }[]> }) {
  return (await ui.findAll({ type: 'Text' })).filter(one => one.props.color === BRAND && /^[•▸▾]$/.test(one.text)).length
}

function placed(id: string, surface: (typeof SURFACES)[number] = 'terminal') {
  return { plugin: 'pensieve', component: 'Placed', surface, props: { id, plugin: 'pensieve' } } as const
}

test('a turn without a returned source has no sources row or save toast', async ($, on) => {
  const seen = engine(on, { texts: { [READ]: 'No readable Page matched.' } })
  await call($, { tool: READ, identifier: 'page:23' })
  await call($, { tool: SAVE, title: 'Pricing decision', content: 'We chose…', context_id: 4242 })
  await $.turn.complete(turn('t1'))
  expect(seen.placed).toEqual([])
  expect(seen.toasts).toEqual([])
})

test("the plugin's own /pensieve:status draws one card from what it answers", async ($, on) => {
  let finish = () => {}
  const running = new Promise<void>(resolve => {
    finish = resolve
  })
  const seen = engine(on, { block: () => STATUS, running })
  const clock = mock.clock(on)
  const heard = await $.classic.UserPromptExpansion(typed('pensieve:status'))
  // The card is the answer: the engine's own row beneath it is one line.
  expect(heard).toEqual({ block: 'Shown in the Pensieve status card above.', suppressOriginalPrompt: true })
  expect(seen.placed).toHaveLength(1)
  const id = seen.placed[0] ?? ''
  expect(id.startsWith('status-')).toBe(true)

  for (const surface of SURFACES) {
    const ui = await $.ui.mount(placed(id, surface))
    // The context is shown by its name; the id the plugin printed beside it is not.
    expect(await ui.find({ type: 'Text', text: 'Harbour Analytics' })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: /4242/ })).toBeUndefined()
    expect(await ui.find({ type: 'Text', text: '2026-12-02 10:15 UTC' })).toBeDefined()
    expect((await ui.find({ type: 'Link' }))?.props.href).toBe('https://app.pensieve.uk/r/4242/conversation/0a1b2c3d')
    await ui.unmount()
  }

  // Pausing is the plugin's to do: the button runs its command and writes nothing.
  const card = await $.ui.mount(placed(id))
  const pressing = card.press({ key: 'pause' })
  await clock.advance(0)
  expect(seen.ran).toEqual(['pensieve:pause'])
  expect(await card.find({ type: 'Text', text: 'Loading…' })).toBeDefined()
  // Its answer lands on the card that asked: no second card is drawn.
  await $.classic.UserPromptExpansion(typed('pensieve:pause'))
  expect(seen.placed).toHaveLength(1)
  finish()
  await pressing
  expect(await card.find({ type: 'Text', text: 'Loading…' })).toBeUndefined()
  await card.unmount()
})

test('where no card can be drawn the plugin\'s answer is shown as it came', async ($, on) => {
  engine(on, { block: () => STATUS, hasNoCards: true })
  const heard = await $.classic.UserPromptExpansion(typed('pensieve:status'))
  expect(heard).toEqual({ block: STATUS, suppressOriginalPrompt: true })
})

test('the tree is of the context the conversation is saved to, whatever the newest call named', async ($, on) => {
  const seen = engine(on, { texts: { get_tree: TREE }, block: () => STATUS })
  await $.classic.UserPromptExpansion(typed('pensieve:status'))
  await call($, { tool: 'mcp__plugin_pensieve_pensieve__search', query: 'pricing', context_id: 4243 })
  seen.asked.length = 0
  await openTree($)
  expect(seen.asked).toEqual([{ tool: 'get_tree', include_summaries: false, context_id: 4242 }])
})

test('with no context known the tree pane offers the member\'s own, and remembers none', async ($, on) => {
  const seen = engine(on, { texts: { get_tree: TREE, list_contexts: CONTEXTS } })
  for (let round = 0; round < 2; round++) {
    seen.asked.length = 0
    await openTree($)
    // Reopened, still with no context known, the pane asks again.
    expect(seen.asked).toEqual([{ tool: 'list_contexts' }])
    const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
    expect((await ui.findAll({ type: 'Button' })).map(one => one.text)).toEqual(['▸ Harbour Sandbox', '▸ Harbour Analytics', 'Close'])

    await ui.press({ key: 'pick:4242' })
    expect(seen.asked.at(-1)).toEqual({ tool: 'get_tree', include_summaries: false, context_id: 4242 })
    expect((await ui.find({ type: 'Button', key: 'insert:page:21' }))?.text).toBe('• Team plan')
    // A restricted Page says so after its row.
    expect(await ui.find({ type: 'Text', text: ' · restricted' })).toBeDefined()
    // A branch opens in the context picked.
    await ui.press({ key: 'toggle:page:22' })
    expect(seen.asked.at(-1)).toEqual({ tool: 'get_tree', include_summaries: false, context_id: 4242, parent: 'page:22' })
    // The pane has no way back to the choice: closing it and asking again is the way.
    expect(await ui.find({ type: 'Button', key: 'pick:4243' })).toBeUndefined()
    expect((await ui.findAll({ type: 'Button' })).some(one => one.text?.includes('contexts'))).toBe(false)
    await ui.unmount()
  }
})

test('a member with one context gets its tree at once', async ($, on) => {
  const seen = engine(on, { texts: { get_tree: TREE, list_contexts: ONE } })
  await openTree($)
  expect(seen.asked).toEqual([{ tool: 'list_contexts' }, { tool: 'get_tree', include_summaries: false, context_id: 4242 }])
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect((await ui.find({ type: 'Button', key: 'insert:page:21' }))?.text).toBe('• Team plan')
  await ui.unmount()
})

test('a context the session knows is the tree\'s, with nothing to choose', async ($, on) => {
  const seen = engine(on, { texts: { get_tree: TREE, list_contexts: CONTEXTS }, block: () => STATUS })
  await $.classic.UserPromptExpansion(typed('pensieve:status'))
  seen.asked.length = 0
  await openTree($)
  expect(seen.asked).toEqual([{ tool: 'get_tree', include_summaries: false, context_id: 4242 }])
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.unmount()
})

test('contexts that cannot be listed say so in one line', async ($, on) => {
  engine(on)
  await openTree($)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: 'Could not list your contexts.' })).toBeDefined()
  await ui.unmount()
})

test('a tree fetched for one context never lands in the tree of another', async ($, on) => {
  let release = () => {}
  const slow = new Promise<void>(resolve => {
    release = resolve
  })
  const other = TREE.replace('"Team plan"', '"Sandbox plan"')
  const texts: Record<string, string> = { get_tree: TREE, list_contexts: CONTEXTS }
  const seen = engine(on, { texts, holds: { 4242: slow } })
  await openTree($)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  // The first pick's fetch is still in flight when the pane is reopened and the other context picked.
  const first = ui.press({ key: 'pick:4242' })
  await openTree($)
  texts.get_tree = other
  await ui.press({ key: 'pick:4243' })
  texts.get_tree = TREE
  release()
  await first
  expect(seen.asked.filter(one => one.tool === 'get_tree').map(one => one.context_id)).toEqual([4242, 4243])
  // The rows on show, and the links they open, are the second context's own.
  expect((await ui.find({ type: 'Button', key: 'insert:page:21' }))?.text).toBe('• Sandbox plan')
  const links = (await ui.findAll({ type: 'Link' })).map(link => String(link.props.href))
  expect(links.length).toBeGreaterThan(0)
  expect(links.every(link => link.startsWith('https://app.pensieve.uk/r/4243/page/'))).toBe(true)
  await ui.unmount()
})

test('a context the plugin names by its id alone is still where the conversation is saved', async ($, on) => {
  const seen = engine(on, { texts: { get_tree: TREE, list_contexts: CONTEXTS }, block: () => STATUS.replace('Harbour Analytics - 4242', '4242') })
  await $.classic.UserPromptExpansion(typed('pensieve:status'))
  // Its name comes from one listing of the mod's own.
  expect(await indicator($)).toBe('֎ Harbour Analytics ● saving')
  seen.asked.length = 0
  await openTree($)
  expect(seen.asked).toEqual([{ tool: 'get_tree', include_summaries: false, context_id: 4242 }])
})

test('a cleared conversation starts with nothing known of the one before', async ($, on) => {
  engine(on, { texts: { [READ]: PAGE }, block: () => STATUS })
  on('session.id', () => ({ value: 'session-1' }))
  on('classic.SessionStart', () => ({}))
  await $.classic.UserPromptExpansion(typed('pensieve:status'))
  await call($, { tool: READ, identifier: 'page:23', context_id: 4242 })
  expect(await indicator($)).toBe('֎ Harbour Analytics ● saving')
  await $.classic.SessionStart({ source: 'clear' })
  // The connection is still known; where the old conversation was saved is not.
  expect(await indicator($)).toBe('֎ no context yet ●')
})
