import { expect, mock, test } from 'claude-code/testing'
import type { On } from 'claude-code'

import { CONTEXTS, PAGE, STATUS, wrapped } from './fixtures'

const SURFACES = ['terminal', 'desktop', 'vscode'] as const
const READ = 'mcp__plugin_pensieve_pensieve__read'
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

function finished(tool_name: string, tool_use_id: string) {
  return { tool_name, tool_use_id, tool_input: {}, tool_response: '' }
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
  /** Ends when a command the mod runs for the person has run. */
  running?: Promise<void>
  /** Where the surface places no card. */
  hasNoCards?: true
}

// What sits beneath the mod in every test: each hook stands for the engine.
function engine(on: On, { texts = {}, hasFailingTools, block, hold, running, hasNoCards }: Beneath = {}) {
  const seen = { bound: [] as string[], toasts: [] as string[], placed: [] as string[], asked: [] as Record<string, unknown>[], ran: [] as string[] }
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
  on('command.run', async (_, e) => {
    seen.ran.push(e.command)
    await running

    return {}
  })
  on('prompt.fill', (_, e) => {
    return { isFilled: true, text: e.text, cursor: e.text.length }
  })
  on('turn.complete', () => ({ text: 'done' }))
  // The plugin's capture hook answers its own commands and any other.
  on('classic.UserPromptExpansion', () => (block === undefined ? {} : { block: block(), suppressOriginalPrompt: true }))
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

test('a row that is not the mod\'s is left to the engine', async ($, on) => {
  engine(on)
  for (const surface of SURFACES) {
    const placed = await $.ui.mount({ plugin: 'other', component: 'Placed', surface, props: { id: 'sources-t1', plugin: 'other' } })
    expect((await placed.find({ type: 'Text' }))?.text).toBe('engine')
    await placed.unmount()
  }
})

test('a failed read leaves no sources row', async ($, on) => {
  const seen = engine(on, { hasFailingTools: true })
  await call($, { tool: READ, identifier: 'page:23' })
  await $.turn.complete(turn('t1'))
  expect(seen.placed).toEqual([])
})

test('every label of an open sources row stands clear of its title', async ($, on) => {
  const transcript = '# Plugin survey\n\n**Ref:** [Transcript 12](https://app.pensieve.uk/r/4242/transcript/12)'
  engine(on, { texts: { [READ]: transcript } })
  await call($, { tool: READ, identifier: 'transcript:12' })
  await $.turn.complete(turn('t1'))

  for (const surface of SURFACES) {
    const ui = await $.ui.mount({ plugin: 'pensieve', component: 'Placed', surface, props: { id: 'sources-t1', plugin: 'pensieve' } })
    await ui.press({ key: 'toggle:sources-t1' })
    // The label is the kind alone, unpadded, in a column that holds it, with the gap beside it.
    expect(await ui.find({ type: 'Text', text: 'Transcript' })).toBeDefined()
    const boxes = await ui.findAll({ type: 'Box' })
    expect(boxes.find(box => box.props.width === 'Transcript'.length)?.text).toBe('Transcript')
    expect(boxes.find(box => box.props.columnGap === 2)?.text).toMatch(/^Transcript.*Plugin survey$/)
    await ui.press({ key: 'toggle:sources-t1' })
    await ui.unmount()
  }
})

test('a closed sources row gives up only its names, each cut to the room it has', async ($, on) => {
  const texts: Record<string, string> = {}
  engine(on, { texts })
  const titles = ['Audience Permissions Design '.repeat(4).trim(), 'Build Notes', 'Access Audit', 'Hiring plan']
  for (const [i, title] of titles.entries()) {
    texts[READ] = `# ${title}\n\n**Ref:** [${title}](https://app.pensieve.uk/r/4242/page/${i + 1})`
    await call($, { tool: READ, identifier: `page:${i + 1}` })
  }
  await $.turn.complete(turn('t1'))

  for (const surface of [...SURFACES, 'mobile'] as const) {
    const ui = await $.ui.mount({ plugin: 'pensieve', component: 'Placed', surface, props: { id: 'sources-t1', plugin: 'pensieve' } })
    // The whole title goes to the surface, which cuts it; the mod guesses no width.
    const cut = (await ui.findAll({ type: 'Text' })).filter(text => text.props.wrap === 'truncate-end')
    // The test kit reads a link's address before its words.
    expect(cut.map(text => text.text.replace(/^https:\S+\/page\/\d/, ''))).toEqual(titles.slice(0, 3))
    // A phone wraps the cut all the same unless it is held to one row.
    expect(cut.every(text => text.props.maxLines === (surface === 'mobile' ? 1 : undefined))).toBe(true)
    const boxes = await ui.findAll({ type: 'Box' })
    expect(boxes.filter(box => box.props.minWidth === 0).map(box => box.props.flexShrink)).toEqual([1, 1, 1])
    // The count, the separators and "+1 more" keep their width.
    const kept = boxes.filter(box => box.props.flexShrink === 0).map(box => box.text.trim())
    expect(kept).toEqual(['֎ Read 4 Pages ▸', '·', '·', '·', '· +1 more'])
    await ui.unmount()
  }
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
  expect(seen.placed.filter(id => id.startsWith('sources-'))).toEqual(['sources-t1'])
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

test("the mod's own fetches bind nothing and are not the conversation's", async ($, on) => {
  const listing = 'mcp__plugin_pensieve_pensieve__list_contexts'
  let release = () => {}
  let entered = () => {}
  const fetching = new Promise<void>(resolve => {
    entered = resolve
  })
  const released = new Promise<void>(resolve => {
    release = resolve
  })
  const seen = engine(on, {
    texts: { [READ]: PAGE, list_contexts: ONE },
    block: () => STATUS.replace('Harbour Analytics - 4242', '4242'),
    hold: { entered, released },
  })

  const followed: string[] = []
  on('classic.PostToolUse', (_, e) => {
    followed.push(e.tool_use_id)

    return {}
  })

  // The plugin names the context by id alone, so the mod lists the member's
  // own for its name. While that fetch is in flight, a session raises it as a
  // tool call under a mod's id.
  const asking = $.classic.UserPromptExpansion(typed('pensieve:status'))
  await fetching
  await call($, { tool: listing, tool_use_id: 'toolu_plugin_fetch' })
  // The model's own call in the same moment is still heard.
  await call($, { tool: READ, tool_use_id: 'toolu_01model', identifier: 'page:23' })
  // Nor may the fetch take the briefing the plugin delivers after a call.
  await $.classic.PostToolUse(finished(listing, 'toolu_plugin_fetch'))
  await $.classic.PostToolUse(finished(READ, 'toolu_01model'))
  release()
  await asking
  expect(followed).toEqual(['toolu_01model'])
  expect(seen.bound).toEqual(['toolu_01model'])
  expect(seen.asked).toEqual([{ tool: 'list_contexts' }])

  // The fetch is no source of the answer.
  await $.turn.complete(turn('t1'))
  const row = await $.ui.mount({ plugin: 'pensieve', component: 'Placed', surface: 'terminal', props: { id: 'sources-t1', plugin: 'pensieve' } })
  expect((await row.find({ type: 'Button', key: 'toggle:sources-t1' }))?.text).toBe('Read 1 Page ▸')
  await row.unmount()

  // A read under a mod's id is some mod's, never the conversation's: no row for it.
  await call($, { tool: READ, tool_use_id: 'toolu_plugin_read', identifier: 'page:23' })
  await $.turn.complete(turn('t2'))
  expect(seen.placed.filter(id => id.startsWith('sources-'))).toEqual(['sources-t1'])

  // With no fetch in flight, a call under a mod's id is another mod's: heard as any call.
  await call($, { tool: listing, tool_use_id: 'toolu_plugin_other' })
  expect(seen.bound).toEqual(['toolu_01model', 'toolu_plugin_read', 'toolu_plugin_other'])
})

test('a briefing that follows a call names the company at once', async ($, on) => {
  engine(on)
  on('session.id', () => ({ value: 'session-1' }))
  const note = 'Context: 4242. This conversation works in this company: pass context_id=4242 on Pensieve tools.\nContext name: Harbour Analytics'
  on('classic.PostToolUse', () => ({ additionalContext: [note] }))

  // Another tool's context is not Pensieve's word.
  await $.classic.PostToolUse(finished('Bash', 'toolu_01bash'))
  expect(await indicator($)).not.toContain('Harbour Analytics')
  await $.classic.PostToolUse(finished(READ, 'toolu_01model'))
  expect(await indicator($)).toContain('Harbour Analytics')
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

// The listing of a member with one context.
const ONE = CONTEXTS.split('\n').filter(line => !line.includes('(id: `4243`')).join('\n').replace('2 context(s)', '1 context(s)')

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

test('a context the plugin names by its id alone is still where the conversation is saved', async ($, on) => {
  const seen = engine(on, { texts: { list_contexts: CONTEXTS }, block: () => STATUS.replace('Harbour Analytics - 4242', '4242') })
  await $.classic.UserPromptExpansion(typed('pensieve:status'))
  // Its name comes from one listing of the mod's own.
  expect(await indicator($)).toBe('֎ Harbour Analytics ● saving')
  expect(seen.asked).toEqual([{ tool: 'list_contexts' }])
})

test('a cleared conversation starts with nothing known of the one before', async ($, on) => {
  const seen = engine(on, { texts: { [READ]: PAGE }, block: () => STATUS })
  on('session.id', () => ({ value: 'session-1' }))
  on('classic.SessionStart', () => ({}))
  await $.classic.UserPromptExpansion(typed('pensieve:status'))
  await call($, { tool: READ, identifier: 'page:23' })
  expect(await indicator($)).toBe('֎ Harbour Analytics ● saving')
  await $.classic.SessionStart({ source: 'clear' })
  // The connection is still known; where the old conversation was saved is not.
  expect(await indicator($)).toBe('֎ no context yet ●')
  // Nor is what it read: the new conversation's first answer has no sources row.
  await $.turn.complete(turn('t1'))
  expect(seen.placed.filter(id => id.startsWith('sources-'))).toEqual([])
})
