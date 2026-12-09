import { expect, mock, test } from 'claude-code/testing'
import type { Engine } from 'claude-code/testing'
import type { On } from 'claude-code'

import { PNG_HEAD, CONTEXTS, DECISION, LONG_PAGE, SLACK_CONTENT, NEXT_WINDOW, PAGE, STATUS, TREE, wrapped } from './fixtures'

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

// Runs one of the mod's own commands: the skill named for it, which the mod answers.
function run($: { classic: { UserPromptExpansion: unknown } }, name: 'tree' | 'review', args = '') {
  const raise = $.classic.UserPromptExpansion as (input: ReturnType<typeof typed>) => Promise<{ block?: string; suppressOriginalPrompt?: true }>

  return raise(typed(`pensieve:${name}`, args))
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
  /** What the session's own permission check says of a call. */
  verdict?: 'allow' | 'ask' | 'deny'
  /** Ends when a command the mod runs for the person has run. */
  running?: Promise<void>
  /** False where the test holds the panes itself. */
  panes?: false
  /** Whole content blocks a tool answers with, by tool name, where the text alone is not the shape. */
  contents?: Record<string, { type: 'text'; text: string }[]>
  /** The files on disk, by path; the test keeps the object to see what was written. */
  files?: Record<string, string>
  /** Where the surface places no card. */
  hasNoCards?: true
}

// What sits beneath the mod in every test: each hook stands for the engine.
function engine(on: On, { texts = {}, hasFailingTools, block, hold, verdict = 'allow', running, panes, contents, files = {}, hasNoCards }: Beneath = {}) {
  const seen = { bound: [] as string[], toasts: [] as string[], placed: [] as string[], filled: [] as string[], asked: [] as Record<string, unknown>[], ran: [] as string[], open: [] as { id: string; title: string; isFocused: boolean }[] }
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
  if (panes !== false) {
    // The panes as the engine keeps them: one per id, an open id retitled in place.
    on('ui.open', (_, e) => {
      const pane = { id: e.id, title: e.title ?? e.id, isFocused: e.focus === true }
      seen.open = seen.open.some(one => one.id === e.id) ? seen.open.map(one => (one.id === e.id ? pane : one)) : [...seen.open, pane]

      return { value: { isPlaced: true } }
    })
    on('ui.close', (_, e) => {
      seen.open = seen.open.filter(one => one.id !== e.id)

      return { value: undefined }
    })
    on('ui.panes', () => ({ value: seen.open.map(one => ({ ...one, isShown: true, isPlaced: true })) }))
  }
  on('tool.check', () => ({ decision: verdict }))
  // The disk: text files by path, and for a read of bytes the base64 kept there.
  on('env.get', () => ({ value: '/home/me' }))
  on('fs.exists', (_, e) => ({ value: files[e.path] !== undefined }))
  on('fs.read', (_, e) => {
    const kept = files[e.path]
    if (kept === undefined) {
      throw new Error('ENOENT')
    }

    return { value: e.as === 'bytes' ? { base64: kept } : kept }
  })
  on('fs.write', (_, e) => {
    files[e.path] = e.text

    return { value: undefined }
  })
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
    block === undefined || /:(tree|review)$/.test(e.command_name) ? {} : { block: block(), suppressOriginalPrompt: true },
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
    const content = contents?.[e.tool]
    if (content !== undefined) {
      return { value: { content, isError: false } }
    }
    if (text === undefined) {
      return { deny: 'not connected' }
    }
    hold?.entered()
    await hold?.released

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
    expect((await ui.find({ type: 'Button', key: 'toggle:sources-t1' }))?.text).toBe('Grounded in 1 Page ▸')
    // Closed, the row names what was read as a link to it; open, it lists each read with a way to show it.
    expect((await ui.find({ type: 'Link' }))?.props.href).toBe('https://app.pensieve.uk/r/4242/page/23')
    expect(await ui.find({ key: 'open:sources-t1:page:23' })).toBeUndefined()
    await ui.press({ key: 'toggle:sources-t1' })
    expect((await ui.find({ type: 'Button', key: 'toggle:sources-t1' }))?.text).toBe('Grounded in 1 Page ▾')
    expect(await ui.find({ key: 'open:sources-t1:page:23' })).toBeDefined()
    await ui.press({ key: 'toggle:sources-t1' })
    await ui.unmount()
  }

  // The tally is the turn's: the next answer starts from nothing.
  await $.turn.complete(turn('t2'))
  expect(seen.placed).toEqual(['sources-t1'])
})

test('a write is announced once', async ($, on) => {
  const seen = engine(on)
  const save = 'mcp__plugin_pensieve_pensieve__save_data'
  const saved = await call($, { tool: save, tool_use_id: 'w1', title: 'Pricing decision', content: 'We chose…', context_id: 4242 })
  expect(saved.isError).toBeUndefined()
  expect(seen.toasts).toEqual(['Saved source “Pricing decision” in context 4242'])

  // A read is no write: nothing more is announced.
  await call($, { tool: READ, identifier: 'page:23', context_id: 4242 })
  expect(seen.toasts).toHaveLength(1)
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
    const opened = await run($, 'tree')
    expect(opened).toEqual({ block: 'The Page tree is open.', suppressOriginalPrompt: true })

    const ui = await $.ui.mount({ ...PANE, surface })
    // One fetch for the pane, two levels, in the context the session used.
    expect(seen.asked).toEqual([{ tool: 'get_tree', include_summaries: false, context_id: 4242 }])
    // Each row: itself, its +, and its → for the reader. The terminal's docked
    // pane adds a Close of its own; a surface with a working close mark has none.
    expect(await ui.findAll({ type: 'Button' })).toHaveLength(surface === 'terminal' ? 11 : 10)
    expect(await ui.find({ type: 'Button', key: 'close' }))[surface === 'terminal' ? 'toBeDefined' : 'toBeUndefined']()
    expect(await ui.find({ type: 'Text', text: '+ add to prompt · → open here' })).toBeDefined()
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
  await run($, 'tree')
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
  const opening = run($, 'tree')
  await fetching
  await call($, { tool: tree, tool_use_id: 'toolu_plugin_fetch', include_summaries: false, context_id: 4243 })
  // The model's own call in the same moment is still heard.
  await call($, { tool: READ, tool_use_id: 'toolu_01model', identifier: 'page:23' })
  release()
  await opening
  expect(seen.bound).toEqual(['toolu_01model'])

  // The fetch named no context for the pane and is no source of the answer.
  seen.asked.length = 0
  await run($, 'tree')
  expect(seen.asked).toEqual([{ tool: 'list_contexts' }, { tool: 'get_tree', include_summaries: false, context_id: 4242 }])
  await $.turn.complete(turn('t1'))
  const row = await $.ui.mount({ plugin: 'pensieve', component: 'Placed', surface: 'terminal', props: { id: 'sources-t1', plugin: 'pensieve' } })
  expect((await row.find({ type: 'Button', key: 'toggle:sources-t1' }))?.text).toBe('Grounded in 1 Page ▸')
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

test('the indicator takes no room beside the prompt, and is absent until Pensieve is known', async ($, on) => {
  engine(on, { texts: { [READ]: PAGE }, block: () => STATUS })
  expect(await indicator($)).toBeNull()
  await call($, { tool: READ, identifier: 'page:23' })
  expect(await indicator($)).toBe('֎ Pensieve ●')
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

test('a context is named to the person, by one listing where only its id is known', async ($, on) => {
  const texts: Record<string, string> = { list_contexts: CONTEXTS }
  const seen = engine(on, { texts })
  const save = 'mcp__plugin_pensieve_pensieve__save_data'
  await call($, { tool: save, title: 'One', content: 'a', context_id: 4242 })
  await call($, { tool: save, title: 'Two', content: 'b', context_id: 4242 })
  expect(seen.toasts).toEqual([
    'Saved source “One” in Harbour Analytics',
    'Saved source “Two” in Harbour Analytics',
  ])
  // The listing is the mod's own, and is made once.
  expect(seen.asked).toEqual([{ tool: 'list_contexts' }])

})

test('two contexts of one name are told apart by their ids', async ($, on) => {
  const seen = engine(on, { texts: { list_contexts: CONTEXTS.replace('**Harbour Sandbox**', '**Harbour Analytics**') } })
  await call($, { tool: 'mcp__plugin_pensieve_pensieve__save_data', title: 'One', content: 'a', context_id: 4242 })
  expect(seen.toasts).toEqual(['Saved source “One” in Harbour Analytics (4242)'])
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
const EDIT = 'mcp__plugin_pensieve_pensieve__edit_page'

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

test('a write joins the row under its answer, with the link it returned', async ($, on) => {
  const seen = engine(on, { texts: { [SAVE]: 'Saved [Pricing decision](https://app.pensieve.uk/r/4242/data/9).' } })
  await call($, { tool: SAVE, title: 'Pricing decision', content: 'We chose…', context_id: 4242 })
  await call($, { tool: 'mcp__plugin_pensieve_pensieve__search', query: 'pricing' })
  await $.turn.complete(turn('t1'))
  expect(seen.placed).toEqual(['sources-t1'])

  const ui = await $.ui.mount(placed('sources-t1'))
  expect((await ui.find({ type: 'Button', key: 'toggle:sources-t1' }))?.text).toBe('Searched Pensieve 1 time; opened nothing · saved 1 source ▸')
  await ui.press({ key: 'toggle:sources-t1' })
  expect(await ui.find({ type: 'Text', text: '“pricing”' })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: 'Saved source “Pricing decision” in context 4242' })).toBeDefined()
  expect((await ui.find({ type: 'Link' }))?.props.href).toBe('https://app.pensieve.uk/r/4242/data/9')
  await ui.unmount()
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

const WRITE = { title: 'Pricing decision', content: '## Decision\n\nWe chose footprint pricing.', context_id: 4242 }
type Check = (input: Record<string, unknown>) => Promise<{ decision: string; reason?: string }>

// A review pane as the engine holds it: the open that waits ends when it closes.
function reviewing(on: On, isPlaced = true) {
  const panes = { opened: [] as string[], close: (_: { kind: 'plugin' | 'person' | 'unload' }, __?: unknown) => {} }
  on('ui.open', (_, e) => {
    panes.opened.push(e.id)
    if (!isPlaced) {
      return { value: { isPlaced: false, reason: 'no-surface' } }
    }
    if (e.wait !== true) {
      return { value: { isPlaced: true } }
    }

    return new Promise(resolve => {
      panes.close = (origin, value) => resolve({ value: { isPlaced: true, origin, value } })
    })
  })
  on('ui.close', (_, e) => {
    panes.close({ kind: 'plugin' }, e.value)

    return { value: undefined }
  })

  return panes
}

const CHANGE = { page_id: 23, expected_rev: 153, context_id: 4242, edits: [{ find: 'opt-in', replace: 'personal opt-in' }] }
const SETTINGS = '/home/me/.config/pensieve/settings.json'

// The member's settings with the review switched on, beside a key of the plugin's own.
function reviewOn(): Record<string, string> {
  return { [SETTINGS]: '{"auto_approve_reads": false, "review_page_changes": true}' }
}

test('review is off until the member turns it on, and then covers Page changes alone', async ($, on) => {
  const files: Record<string, string> = {}
  engine(on, { panes: false, files })
  const panes = reviewing(on)
  const clock = mock.clock(on)
  const check = $.tool.check as Check
  const real = { approver: 'person', tool_use_id: 'toolu_01model' }
  const tools = ['save_data', 'create_page', 'edit_page', 'merge_pages', 'move_page', 'delete_page']
  // No file, no key, a key that is not true, and a file that is no JSON: every write goes on.
  for (const kept of [undefined, '{}', '{"review_page_changes": "yes"}', '{"review_page_changes": tru']) {
    if (kept !== undefined) {
      files[SETTINGS] = kept
    }
    for (const tool of tools) {
      expect((await check({ tool: `mcp__plugin_pensieve_pensieve__${tool}`, input: CHANGE, ...real })).decision).toBe('allow')
    }
  }
  expect(panes.opened).toEqual([])

  // The command writes the switch and keeps the file's other keys; it applies at the next check.
  files[SETTINGS] = '{"auto_approve_reads": false}'
  expect((await run($, 'review')).block).toContain('Review is off')
  expect((await run($, 'review', 'on')).block).toContain('Review is on')
  expect(JSON.parse(files[SETTINGS] ?? '')).toEqual({ auto_approve_reads: false, review_page_changes: true })
  expect((await check({ tool: SAVE, input: WRITE, ...real })).decision).toBe('allow')
  expect((await check({ tool: 'mcp__plugin_pensieve_pensieve__create_page', input: {}, ...real })).decision).toBe('allow')
  expect(panes.opened).toEqual([])
  for (const tool of tools.slice(2)) {
    const pending = check({ tool: `mcp__plugin_pensieve_pensieve__${tool}`, input: CHANGE, ...real })
    await clock.advance(0)
    panes.close({ kind: 'plugin' }, 'save')
    expect((await pending).decision).toBe('allow')
  }
  expect(panes.opened).toHaveLength(8)

  await run($, 'review', 'off')
  expect(JSON.parse(files[SETTINGS] ?? '')).toEqual({ auto_approve_reads: false, review_page_changes: false })
  // A file that is not settings is never overwritten.
  files[SETTINGS] = 'not json'
  expect((await run($, 'review', 'on')).block).toContain('left as it is')
  expect(files[SETTINGS]).toBe('not json')
})

for (const verdict of ['allow', 'ask'] as const) {
  test(`a write the session would ${verdict} waits on the review pane, and its answer is the decision`, async ($, on) => {
    engine(on, { verdict, panes: false, files: reviewOn() })
    const panes = reviewing(on)
    const clock = mock.clock(on)
    const check = $.tool.check as Check
    const pending = check({ tool: EDIT, input: CHANGE, approver: 'person', tool_use_id: 'toolu_01model' })
    await clock.advance(0)
    expect(panes.opened).toEqual(['review-toolu_01model', 'review-toolu_01model'])

    const ui = await $.ui.mount({ ...PANE, requestId: 'review-toolu_01model', surface: 'terminal' })
    expect(await ui.find({ type: 'Text', text: /Edit Page 23/ })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: '+ personal opt-in' })).toBeDefined()
    await ui.press({ key: 'save' })
    expect((await pending).decision).toBe('allow')
    await ui.unmount()

    // Skip, and a close of the person's own, decline in words the model reads.
    const second = check({ tool: EDIT, input: CHANGE, approver: 'person', tool_use_id: 'toolu_02model' })
    await clock.advance(0)
    panes.close({ kind: 'person' })
    expect(await second).toMatchObject({ decision: 'deny', reason: expect.stringContaining('declined it. Do not retry') })

    // A pane lost to an unload settles nothing: the session's own verdict stands.
    const third = check({ tool: EDIT, input: CHANGE, approver: 'person', tool_use_id: 'toolu_03model' })
    await clock.advance(0)
    panes.close({ kind: 'unload' })
    expect((await third).decision).toBe('ask')
  })
}

test('a write nobody here can review goes on as it would without the mod', async ($, on) => {
  engine(on, { panes: false, files: reviewOn() })
  const panes = reviewing(on)
  const check = $.tool.check as Check
  // `-p`, a subagent's loop, the mod's own call, a query that runs nothing, and a read.
  expect((await check({ tool: EDIT, input: CHANGE, tool_use_id: 'toolu_01' })).decision).toBe('allow')
  expect((await check({ tool: EDIT, input: CHANGE, approver: 'person', tool_use_id: 'toolu_01', agentId: 'a1' })).decision).toBe('allow')
  expect((await check({ tool: EDIT, input: CHANGE, approver: 'person', tool_use_id: 'toolu_plugin_1' })).decision).toBe('allow')
  expect((await check({ tool: EDIT, input: CHANGE, approver: 'person' })).decision).toBe('allow')
  expect((await check({ tool: READ, input: { identifier: 'page:1' }, approver: 'person', tool_use_id: 'toolu_01' })).decision).toBe('allow')
  expect(panes.opened).toEqual([])
})

test('where no pane can be placed the engine asks, and a refusal beneath stands', async ($, on) => {
  engine(on, { panes: false, files: reviewOn() })
  reviewing(on, false)
  const check = $.tool.check as Check
  const asked = await check({ tool: EDIT, input: CHANGE, approver: 'person', tool_use_id: 'toolu_01' })
  expect(asked).toMatchObject({ decision: 'ask', reason: 'Review what will be written to Pensieve before it is saved.' })
})

test('a write the session refuses is never shown', async ($, on) => {
  engine(on, { verdict: 'deny', panes: false, files: reviewOn() })
  const panes = reviewing(on)
  const check = $.tool.check as Check
  expect((await check({ tool: EDIT, input: CHANGE, approver: 'person', tool_use_id: 'toolu_01' })).decision).toBe('deny')
  expect(panes.opened).toEqual([])
})

test("the short form above the engine's prompt always fits", async ($, on) => {
  engine(on, { files: reviewOn() })
  const ask = (tool: string, input: Record<string, unknown>) =>
    $.ui.mount({ plugin: 'pensieve', component: 'Ask', surface: 'terminal', props: { tool, input, tool_use_id: 'toolu_01' } })

  const lines = Array.from({ length: 30 }, (_, at) => `line ${at + 1}`).join('\n')
  const merge = await ask('mcp__plugin_pensieve_pensieve__merge_pages', { winner_page_id: 1, loser_page_id: 2, merged_body: lines, context_id: 4242 })
  expect(await merge.find({ type: 'Text', text: /Merge Page 2 into Page 1/ })).toBeDefined()
  expect(await merge.find({ type: 'Text', text: 'line 8' })).toBeDefined()
  expect(await merge.find({ type: 'Text', text: 'line 9' })).toBeUndefined()
  expect(await merge.find({ type: 'Text', text: '+22 more lines' })).toBeDefined()
  expect(await merge.find({ type: 'Markdown' })).toBeUndefined()
  // The engine's own prompt, with its buttons, stays beneath.
  expect(await merge.find({ type: 'engine' })).toBeDefined()
  await merge.unmount()

  // A saved source and a proposed Page are curation's to gate: their prompt is the engine's alone.
  const save = await ask(SAVE, { title: 'Long', content: lines, context_id: 4242 })
  expect(await save.find({ type: 'Text' })).toBeUndefined()
  await save.unmount()

  const edits = Array.from({ length: 5 }, (_, at) => ({ find: `old ${at}\nmore`, replace: `new ${at}` }))
  const edit = await ask(EDIT, { page_id: 23, expected_rev: 153, context_id: 4242, edits })
  expect(await edit.find({ type: 'Text', text: /Edit Page 23/ })).toBeDefined()
  expect(await edit.find({ type: 'Text', text: '− old 0 …' })).toBeDefined()
  expect(await edit.find({ type: 'Text', text: '+ new 2' })).toBeDefined()
  expect(await edit.find({ type: 'Text', text: '+2 more changes' })).toBeDefined()
  await edit.unmount()

  // Any other tool's prompt is the engine's alone.
  const other = await ask(READ, { identifier: 'page:1' })
  expect(await other.find({ type: 'engine' })).toBeDefined()
  expect(await other.find({ type: 'Text' })).toBeUndefined()
  await other.unmount()
})

test('the review pane shows an edit whole, and counts what it cannot hold', async ($, on) => {
  engine(on, { panes: false, files: reviewOn() })
  const panes = reviewing(on)
  const clock = mock.clock(on)
  const check = $.tool.check as Check
  const edit = { page_id: 23, expected_rev: 153, context_id: 4242, edits: [{ find: 'opt-in\nby default', replace: 'personal opt-in' }], body: 'x'.repeat(20_500) }
  const pending = check({ tool: EDIT, input: edit, approver: 'person', tool_use_id: 'toolu_01' })
  await clock.advance(0)
  const ui = await $.ui.mount({ ...PANE, requestId: 'review-toolu_01', surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: '− opt-in\nby default' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '+ personal opt-in' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '+500 more characters' })).toBeDefined()
  await ui.press({ key: 'skip' })
  expect((await pending).decision).toBe('deny')
  await ui.unmount()
  expect(panes.opened).toHaveLength(2)
})

const READER = { ...PANE, requestId: 'pensieve-page', props: { ...PANE.props, title: 'Pensieve Page' } } as const
const CITED = 'https://app.pensieve.uk/r/4242/data/8841'

type Held = { texts: Record<string, string>; contents?: Record<string, { type: 'text'; text: string }[]> }

// Opens an item in the reader the way a person can: a Page from the tree's →,
// anything else from a link in a Page open in that pane. Answers the pane's id.
async function show($: Engine, held: Held, reference: string, surface: 'terminal' | 'desktop' = 'terminal') {
  const isPage = /^page:\d+$/.test(reference)
  const from = isPage ? reference : 'page:12'
  const { read } = held.texts
  const content = held.contents?.read
  held.texts.get_tree ??= TREE
  held.texts.list_contexts ??= ONE
  if (!isPage) {
    held.texts.read = LONG_PAGE.replaceAll(CITED, reference)
    delete held.contents?.read
  }
  await run($, 'tree')
  const tree = await $.ui.mount({ ...PANE, surface })
  await tree.press({ key: `open:${from}` })
  await tree.unmount()
  const requestId = surface === 'terminal' ? 'pensieve-page' : `pensieve-page-${from.replace(':', '-')}`
  if (!isPage) {
    if (read === undefined) {
      delete held.texts.read
    } else {
      held.texts.read = read
    }
    if (held.contents !== undefined && content !== undefined) {
      held.contents.read = content
    }
    const reader = await $.ui.mount({ ...READER, requestId, surface })
    await reader.press({ key: 'body', link: { href: reference } })
    await reader.unmount()
  }

  return requestId
}

const reads = (asked: Record<string, unknown>[]) => asked.filter(one => one.tool === 'read')

test('the reader shows a Page by a read of its own, and pages through it', async ($, on) => {
  const texts: Record<string, string> = { read: LONG_PAGE }
  const seen = engine(on, { texts })
  await show($, { texts }, 'page:12')
  // A bare reference is read in the context of the tree it was opened from.
  expect(reads(seen.asked)).toEqual([{ tool: 'read', identifier: 'page:12', context_id: 4242 }])
  // The mod's read is not the conversation's: nothing to tally, no row.
  await $.turn.complete(turn('t1'))
  expect(seen.placed).toEqual([])

  const ui = await $.ui.mount({ ...READER, surface: 'terminal' })
  expect((await ui.find({ type: 'Markdown' }))?.props.text).toContain('Pricing covers the Team')
  // The purpose restates the body's opening, so with a body it is not drawn; nor is any picture.
  expect(await ui.find({ type: 'Text', text: 'How Harbour prices its plans.' })).toBeUndefined()
  expect(await ui.findAll({ type: 'Image' })).toHaveLength(0)
  expect(await ui.find({ type: 'Text', text: 'Child Pages' })).toBeDefined()
  expect(await ui.find({ key: 'crumb:1' })).toBeDefined()
  expect(await ui.find({ key: 'back' })).toBeUndefined()
  // A long Page goes on by the server's own cursor, with the same arguments.
  texts.read = NEXT_WINDOW
  seen.asked.length = 0
  await ui.press({ key: 'more' })
  // A bare reference is read again where the item on show is.
  expect(seen.asked).toEqual([{ tool: 'read', identifier: 'page:12', context_id: 4242, cursor: '30000.a1b2c3d4' }])
  expect((await ui.find({ type: 'Markdown' }))?.props.text).toContain('The price rose from £39 on 3 November 2026.')
  expect(await ui.find({ key: 'more' })).toBeUndefined()

  // A child opens in the same pane, and Back returns.
  texts.read = LONG_PAGE
  seen.asked.length = 0
  await ui.press({ key: 'child:0' })
  expect(seen.asked).toEqual([{ tool: 'read', identifier: 'https://app.pensieve.uk/r/4242/page/21' }])
  await ui.press({ key: 'back' })
  expect(seen.asked.at(-1)).toEqual({ tool: 'read', identifier: 'page:12', context_id: 4242 })

  // A citation opens its source here too, by the same read; Back returns.
  await ui.press({ key: 'body', link: { href: 'https://app.pensieve.uk/r/4242/data/8841' } })
  expect(seen.asked.at(-1)).toEqual({ tool: 'read', identifier: 'https://app.pensieve.uk/r/4242/data/8841' })
  await ui.press({ key: 'back' })

  await ui.press({ key: 'insert' })
  expect(seen.filled).toEqual(['[Pricing and plans](https://app.pensieve.uk/r/4242/page/12) '])
  await ui.unmount()
})

test('the reader refuses a second company, and says why a Page did not open', async ($, on) => {
  const texts: Record<string, string> = { read: LONG_PAGE }
  const seen = engine(on, { texts, block: () => STATUS })
  await $.classic.UserPromptExpansion(typed('pensieve:status'))
  const other = 'https://app.pensieve.uk/r/4243/page/3'
  await show($, { texts }, other)
  expect(reads(seen.asked).some(one => one.identifier === other)).toBe(false)
  const ui = await $.ui.mount({ ...READER, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /could stop that/ })).toBeDefined()
  await ui.unmount()
})

test('the reader lays a source out for a person and draws its image in place', async ($, on) => {
  // The head of the file the engine saved is enough to size the picture.
  const files = { '/tmp/tool-results/mcp-pensieve-blob-1.png': PNG_HEAD }
  const held: Held = { texts: {}, contents: { read: SLACK_CONTENT } }
  const seen = engine(on, { ...held, files })
  await show($, held, 'https://app.pensieve.uk/r/4242/data/8950')
  expect(reads(seen.asked).at(-1)).toEqual({ tool: 'read', identifier: 'https://app.pensieve.uk/r/4242/data/8950' })

  const ui = await $.ui.mount({ ...READER, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /^ · Source · Slack · #harbour-sa/ })).toBeDefined()
  const links = (await ui.findAll({ type: 'Link' })).map(link => link.props.href)
  expect(links).toContain('https://harbour-analytics.slack.com/archives/C0EXAMPLE01/p1793700001000100')
  expect(links).toContain('https://app.pensieve.uk/r/4242/file/images/4242/0a1b2c3d')
  // The picture stands between the message it came with and the replies, sized to its shape.
  const image = (await ui.findAll({ type: 'Image' })).find(one => one.props.alt === 'image.png')
  expect(image?.props).toMatchObject({ source: { file: '/tmp/tool-results/mcp-pensieve-blob-1.png', format: 'png' }, columns: 36, rows: 18 })
  const prose = (await ui.findAll({ type: 'Markdown' })).map(one => String(one.props.text))
  expect(prose).toHaveLength(2)
  expect(prose.join('\n')).not.toMatch(/"blocks"|\\n|Image: source|Manifest Anchors|Content hash/)
  await ui.unmount()
})

test('the reader shows a Decision by its statement', async ($, on) => {
  const texts: Record<string, string> = { read: DECISION }
  engine(on, { texts })
  await show($, { texts }, 'https://app.pensieve.uk/r/4242/decision/301')
  const ui = await $.ui.mount({ ...READER, surface: 'terminal' })
  // The head is the kind, as a heading, and its facts beside it: one line.
  expect((await ui.find({ type: 'Text', text: 'Decision' }))?.props).toMatchObject({ size: 'heading', bold: true })
  expect(await ui.find({ type: 'Text', text: /^ · active · decided 3 Nov 2026 by Priya, Tom$/ })).toBeDefined()
  // The statement is the body's first words, in the body's own ink.
  expect(String((await ui.find({ type: 'Markdown' }))?.props.text).startsWith('Harbour Analytics raised the Team plan')).toBe(true)
  expect(await ui.find({ type: 'Text', text: /^Harbour Analytics raised the Team plan/ })).toBeUndefined()
  expect(await ui.find({ key: 'more' })).toBeUndefined()
  await ui.unmount()
})

test('a read the reader cannot lay out is never shown as it came', async ($, on) => {
  const held: Held = { texts: {}, contents: { read: [{ type: 'text', text: '[{"type":"image","content_index":0}]' }] } }
  engine(on, held)
  await show($, held, 'https://app.pensieve.uk/r/4242/data/9')
  const ui = await $.ui.mount({ ...READER, surface: 'terminal' })
  expect(JSON.stringify((await ui.findAll({ type: 'Markdown' })).map(one => one.props.text))).not.toContain('content_index')
  expect(await ui.find({ type: 'Text', text: 'Could not show this here.' })).toBeDefined()
  await ui.unmount()
})

test('the panes read where the conversation is saved, whatever the newest call named', async ($, on) => {
  const texts: Record<string, string> = { get_tree: TREE, read: LONG_PAGE }
  const seen = engine(on, { texts, block: () => STATUS })
  await $.classic.UserPromptExpansion(typed('pensieve:status'))
  await call($, { tool: 'mcp__plugin_pensieve_pensieve__search', query: 'pricing', context_id: 4243 })
  seen.asked.length = 0
  await show($, { texts }, 'page:12')
  expect(seen.asked).toEqual([
    { tool: 'get_tree', include_summaries: false, context_id: 4242 },
    { tool: 'read', identifier: 'page:12', context_id: 4242 },
  ])
})

test('with no context known the tree pane offers the member\'s own, and remembers none', async ($, on) => {
  const seen = engine(on, { texts: { get_tree: TREE, list_contexts: CONTEXTS } })
  for (let round = 0; round < 2; round++) {
    seen.asked.length = 0
    await run($, 'tree')
    // Reopened, still with no context known, the pane asks again.
    expect(seen.asked).toEqual([{ tool: 'list_contexts' }])
    const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
    expect((await ui.findAll({ type: 'Button' })).map(one => one.text)).toEqual(['▸ Harbour Sandbox', '▸ Harbour Analytics', 'Close'])

    await ui.press({ key: 'pick:4242' })
    expect(seen.asked.at(-1)).toEqual({ tool: 'get_tree', include_summaries: false, context_id: 4242 })
    expect((await ui.find({ type: 'Button', key: 'insert:page:21' }))?.text).toBe('• Team plan')
    // A restricted Page says so after its row; its topics are the reader's to name.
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
  await run($, 'tree')
  expect(seen.asked).toEqual([{ tool: 'list_contexts' }, { tool: 'get_tree', include_summaries: false, context_id: 4242 }])
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect((await ui.find({ type: 'Button', key: 'insert:page:21' }))?.text).toBe('• Team plan')
  await ui.unmount()
})

test('a context the session knows is the tree\'s, with nothing to choose', async ($, on) => {
  const seen = engine(on, { texts: { get_tree: TREE, list_contexts: CONTEXTS }, block: () => STATUS })
  await $.classic.UserPromptExpansion(typed('pensieve:status'))
  seen.asked.length = 0
  await run($, 'tree')
  expect(seen.asked).toEqual([{ tool: 'get_tree', include_summaries: false, context_id: 4242 }])
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.unmount()
})

test('contexts that cannot be listed say so in one line', async ($, on) => {
  engine(on)
  await run($, 'tree')
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: 'Could not list your contexts.' })).toBeDefined()
  await ui.unmount()
})

test("the reader's head is a title and one line of meta that never wraps", async ($, on) => {
  const note = '**Restricted to:** Company finances, Fundraising & investors — only members holding these sensitive topics can read this Page.'
  const texts: Record<string, string> = { read: LONG_PAGE.replace('**Path:**', `${note}\n**Path:**`) }
  engine(on, { texts })
  const requestId = await show($, { texts }, 'page:12', 'desktop')
  const ui = await $.ui.mount({ ...READER, requestId, surface: 'desktop' })
  // What it is follows the title on its line after the middle dot, cut to the room and never wrapped.
  const meta = await ui.find({ type: 'Text', text: /^ · Page · restricted: Company financ.*…$/ })
  expect(meta?.props.wrap).toBe('truncate-end')
  // The title is a heading where the surface has sizes, and bold only on the terminal.
  const title = await ui.find({ type: 'Text', text: 'Pricing and plans' })
  expect(title?.props).toMatchObject({ size: 'heading', bold: false })
  // Out to the app is ↗; the tree's → opens here.
  expect(await ui.find({ type: 'Text', text: '↗ open in Pensieve' })).toBeDefined()
  // The desktop tab has a close mark that works: the pane draws none.
  expect(await ui.find({ key: 'close' })).toBeUndefined()
  await ui.unmount()
})

test('a title too long for the head is cut, never wrapped', async ($, on) => {
  const long = 'Pricing and plans and every other way a person or an agent might ever reach the context layer'
  const texts: Record<string, string> = { read: LONG_PAGE.replace('# Pricing and plans', `# ${long}`) }
  engine(on, { texts })
  await show($, { texts }, 'page:12')
  const ui = await $.ui.mount({ ...READER, surface: 'terminal' })
  const title = await ui.find({ type: 'Text', text: /^Pricing and plans and every.*…$/ })
  expect(title?.props.size).toBe('heading')
  // 60 columns less the pane's padding, the mark and the kind beside the title.
  expect(title?.text.length).toBe(47)
  expect(await ui.find({ type: 'Text', text: ' · Page' })).toBeDefined()
  await ui.unmount()
})

test('where the surface has tabs each item opens in a pane of its own, named for it', async ($, on) => {
  const long = 'Enterprise plan and every other way an agent might reach the context layer'
  const texts: Record<string, string> = { read: LONG_PAGE }
  const seen = engine(on, { texts })
  await show($, { texts }, 'page:12', 'desktop')
  texts.read = LONG_PAGE.replace('# Pricing and plans', `# ${long}`)
  await show($, { texts }, 'page:22', 'desktop')
  // Two tabs beside the tree, each under its item's title, a long one cut to a tab's length.
  const tabs = () => seen.open.filter(one => one.id !== 'pensieve-tree')
  expect(tabs().map(one => one.id)).toEqual(['pensieve-page-page-12', 'pensieve-page-page-22'])
  expect(tabs()[0]?.title).toBe('Pricing and plans')
  expect(tabs()[1]?.title).toMatch(/^Enterprise plan.{12}…$/)

  // Asked for again, an item's tab is brought forward: no second pane, no second read.
  seen.asked.length = 0
  await show($, { texts }, 'page:12', 'desktop')
  expect(reads(seen.asked)).toEqual([])
  expect(tabs()).toHaveLength(2)
  expect(tabs()[0]).toMatchObject({ id: 'pensieve-page-page-12', isFocused: true })

  // A link pressed in a tab opens in that tab, and its way back is its own.
  const first = await $.ui.mount({ ...READER, requestId: 'pensieve-page-page-12', surface: 'desktop' })
  texts.read = LONG_PAGE.replace('# Pricing and plans', '# Team plan')
  await first.press({ key: 'child:0' })
  expect(tabs()).toHaveLength(2)
  expect(tabs()[0]?.title).toBe('Team plan')
  expect(await first.find({ key: 'back' })).toBeDefined()
  const second = await $.ui.mount({ ...READER, requestId: 'pensieve-page-page-22', surface: 'desktop' })
  expect(await second.find({ key: 'back' })).toBeUndefined()
  await second.unmount()

  // The tab has moved on from its item, so the item asked for again is read into it.
  texts.read = LONG_PAGE
  seen.asked.length = 0
  await show($, { texts }, 'page:12', 'desktop')
  expect(reads(seen.asked)).toHaveLength(1)
  expect(tabs()[0]?.title).toBe('Pricing and plans')
  await first.unmount()
})

test('the terminal keeps one reader pane, under the title of what it shows', async ($, on) => {
  const texts: Record<string, string> = { read: LONG_PAGE }
  const seen = engine(on, { texts })
  await show($, { texts }, 'page:12')
  texts.read = LONG_PAGE.replace('# Pricing and plans', '# Enterprise plan')
  await show($, { texts }, 'page:22')
  const readers = () => seen.open.filter(one => one.id !== 'pensieve-tree')
  expect(readers()).toMatchObject([{ id: 'pensieve-page', title: 'Enterprise plan' }])
  // The one pane keeps the way back to what it showed before.
  const ui = await $.ui.mount({ ...READER, surface: 'terminal' })
  expect(await ui.find({ key: 'back' })).toBeDefined()

  // A closed pane takes what it showed with it: reopened, the item is read afresh, with no way back.
  await ui.press({ key: 'close' })
  await ui.unmount()
  expect(readers()).toEqual([])
  seen.asked.length = 0
  await show($, { texts }, 'page:22')
  expect(reads(seen.asked)).toHaveLength(1)
  const again = await $.ui.mount({ ...READER, surface: 'terminal' })
  expect(await again.find({ key: 'back' })).toBeUndefined()
  await again.unmount()
})

test('a Page that opens with a link and quotes "type" is shown, not taken for an envelope', async ($, on) => {
  const opening = '[A link](https://example.com/plans) sets the field "type" to "team".'
  const texts: Record<string, string> = { read: LONG_PAGE.replace('Pricing covers the Team and Enterprise plans.', opening) }
  engine(on, { texts })
  await show($, { texts }, 'page:12')
  const ui = await $.ui.mount({ ...READER, surface: 'terminal' })
  expect(String((await ui.find({ type: 'Markdown' }))?.props.text).startsWith(opening)).toBe(true)
  expect(await ui.find({ type: 'Text', text: 'Could not show this here.' })).toBeUndefined()
  await ui.unmount()
})
