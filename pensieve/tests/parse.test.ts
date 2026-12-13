import { expect, test } from 'claude-code/testing'

import { parseCapture, parseContexts, parseRead, pensieveTool, refOfLink, unwrap } from '../hooks/parse'
import { CONTEXTS, PAGE, SLACK_CONTENT, STATUS, TABLE, wrapped } from './fixtures'

test('a Pensieve tool is known under every name its server takes', () => {
  for (const server of ['plugin_pensieve_pensieve', 'claude_ai_Pensieve', 'claude_ai_pensieve', 'Pensieve', 'pensieve', 'mcp_pensieve_uk']) {
    expect(pensieveTool(`mcp__${server}__search`)).toEqual({ server, name: 'search' })
  }
  expect(pensieveTool('mcp__claude_ai_Notion__search')).toBeNull()
  expect(pensieveTool('Bash')).toBeNull()
})

test('a result is unwrapped from each form it arrives in', () => {
  expect(unwrap(wrapped(PAGE))).toBe(PAGE)
  expect(unwrap(JSON.stringify({ result: PAGE }))).toBe(PAGE)
  expect(unwrap([{ type: 'text', text: JSON.stringify({ result: PAGE }) }])).toBe(PAGE)
  expect(unwrap({ content: [{ type: 'text', text: PAGE }] })).toBe(PAGE)
  expect(unwrap(PAGE)).toBe(PAGE)
  expect(unwrap({ rows: 3 })).toBeNull()
  expect(unwrap(undefined)).toBeNull()
})

test('a read is named by its title and the link its head gives', () => {
  expect(parseRead(PAGE)).toEqual({
    ref: 'page:23',
    kind: 'page',
    title: 'Customer feedback',
    link: 'https://app.pensieve.uk/r/4242/page/23',
    contextId: 4242,
  })
  expect(parseRead('**Recorded:** 2026-12-09\n\n# Plugin survey\n\n**Ref:** [Transcript 12](https://app.pensieve.uk/r/7/transcript/12)')?.kind).toBe('transcript')
  expect(parseRead(TABLE)?.kind).toBe('data')
})

test('a read without a title or its own link is named by the call alone', () => {
  expect(parseRead(PAGE.replace('# Customer', 'Customer'))).toBeNull()
  expect(parseRead(PAGE.replace('**Ref:**', '**Reference:**'))).toBeNull()
  expect(parseRead('Read 3 items:\n- page:1')).toBeNull()
})

test('contexts are read only when every one stated is found', () => {
  expect(parseContexts(CONTEXTS)).toEqual([
    { id: 4243, name: 'Harbour Sandbox' },
    { id: 4242, name: 'Harbour Analytics' },
  ])
  expect(parseContexts(CONTEXTS.replace('2 context(s)', '3 context(s)'))).toBeNull()
  expect(parseContexts('You have no contexts.')).toBeNull()
})

test("the plugin's own capture answers are read, and nothing else", () => {
  const known = parseCapture(STATUS)
  expect(known).toMatchObject({ saving: 'on', context: 'Harbour Analytics - 4242' })
  // Every line the plugin answered is kept, in its order, for the card.
  expect(known?.fields?.map(([name]) => name)).toEqual(['Hooks', 'Signed in', 'Company context', 'Saving', 'Context', 'Last saved', 'Transcript'])
  // The title an earlier release of the plugin printed is read too.
  expect(parseCapture(STATUS.replace('Pensieve status', 'Pensieve transcript status'))?.saving).toBe('on')
  expect(parseCapture(STATUS.replace('Saving: on', 'Saving: paused for this conversation'))?.saving).toBe('paused')
  expect(parseCapture('Pensieve: saving is paused for this conversation. Nothing from here on is saved.')).toEqual({ saving: 'paused' })
  expect(parseCapture('Pensieve: saving is back on for this conversation, from your next message.')).toEqual({ saving: 'on' })
  expect(parseCapture('Pensieve: saving was not paused for this conversation.')).toBeNull()
  expect(parseCapture('Pensieve transcript status\nSaving: perhaps')).toBeNull()
})

test("a result beside an image is read past the engine's note, never as raw JSON", () => {
  const text = unwrap(SLACK_CONTENT) ?? ''
  expect(text.startsWith('# Renewal reminder.md')).toBe(true)
  expect(text).not.toMatch(/\[Image: source|"blocks"|\\n/)
  // The note and the envelope in one text are read the same.
  const joined = [{ type: 'text', text: SLACK_CONTENT.map(block => block.text).join('\n') }]
  expect(unwrap(joined)?.trim()).toBe(text.trim())
})

test("only a link to Pensieve's own app is one of its references", () => {
  expect(refOfLink('https://app.pensieve.uk/r/4242/data/8841', 'Memo')).toMatchObject({ ref: 'data:8841', contextId: 4242 })
  expect(refOfLink('https://evil.example/r/4242/page/1', 'Memo')).toBeNull()
  expect(refOfLink('https://evil.example/?next=https://app.pensieve.uk/r/4242/page/1', 'Memo')).toBeNull()
  expect(refOfLink('http://app.pensieve.uk/r/4242/page/1', 'Memo')).toBeNull()
  // A read whose head links elsewhere is no source of the answer.
  expect(parseRead(PAGE.replaceAll('https://app.pensieve.uk/r/', 'https://app.pensieve.uk.evil.example/r/'))).toBeNull()
})
