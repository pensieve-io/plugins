import { expect, test } from 'claude-code/testing'

import {
  parseCapture,
  imagesOf,
  parseContexts,
  parsePage,
  pngSize,
  parseRead,
  parseTree,
  pensieveTool,
  refsOfIdentifier,
  unwrap,
} from '../hooks/parse'
import { PNG_HEAD, BRANCH, CONTEXTS, DECISION, DOC_DATA, LONG_PAGE, SLACK_CONTENT, NEXT_WINDOW, PAGE, STATUS, TABLE, TREE, wrapped } from './fixtures'

test('a Pensieve tool is known under every name its server takes', () => {
  for (const server of ['plugin_pensieve_pensieve', 'claude_ai_Pensieve', 'claude_ai_pensieve', 'Pensieve', 'pensieve', 'mcp_pensieve_uk']) {
    expect(pensieveTool(`mcp__${server}__search`)).toEqual({ server, name: 'search' })
  }
  expect(pensieveTool('mcp__claude_ai_Notion__search')).toBeNull()
  expect(pensieveTool('Bash')).toBeNull()
})

test('a result is unwrapped from each form it arrives in', () => {
  expect(unwrap(wrapped(TREE))).toBe(TREE)
  expect(unwrap(JSON.stringify({ result: TREE }))).toBe(TREE)
  expect(unwrap([{ type: 'text', text: JSON.stringify({ result: TREE }) }])).toBe(TREE)
  expect(unwrap({ content: [{ type: 'text', text: TREE }] })).toBe(TREE)
  expect(unwrap(TREE)).toBe(TREE)
  expect(unwrap({ rows: 3 })).toBeNull()
  expect(unwrap(undefined)).toBeNull()
})

test('a tree outline is read with depth, counts and restriction', () => {
  const outline = parseTree(TREE)
  expect(outline?.map(node => [node.ref, node.depth, node.below])).toEqual([
    ['page:12', 0, 0],
    ['page:21', 1, 0],
    ['page:22', 1, 2],
    ['page:32', 2, 0],
    ['page:23', 1, 0],
  ])
  expect(outline?.[0]?.restricted).toBe('Company finances')
  expect(outline?.[1]?.restricted).toBeUndefined()
  expect(parseTree(BRANCH)).toHaveLength(3)
})

test('a tree that is not the known shape is not read', () => {
  expect(parseTree(TREE.replace('├── team-plan "Team plan" (page:21)', '* Team plan'))).toBeNull()
  expect(parseTree(TREE.replace('# Tree: `main`', 'Tree'))).toBeNull()
  expect(parseTree('')).toBeNull()
})

test('a read is named by its title and the link its head gives', () => {
  expect(parseRead(PAGE)).toEqual({
    ref: 'page:23',
    kind: 'page',
    title: 'Customer feedback',
    link: 'https://app.pensieve.uk/r/4242/page/23',
    contextId: 4242,
  })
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

test('a read is named only by what the call itself spelled', () => {
  expect(refsOfIdentifier('page:12')).toEqual([{ ref: 'page:12', kind: 'page', title: 'page:12' }])
  expect(refsOfIdentifier(['data:3', 'Pricing', 7])).toEqual([{ ref: 'data:3', kind: 'data', title: 'data:3' }])
  expect(refsOfIdentifier('https://app.pensieve.uk/r/4242/page/1')[0]).toMatchObject({ ref: 'page:1', contextId: 4242 })
})

test('a Page read is split into what a person reads, and its cursor kept', () => {
  const page = parsePage(LONG_PAGE)
  expect(page.title).toBe('Pricing and plans')
  expect(page.link).toBe('https://app.pensieve.uk/r/4242/page/12')
  expect(page.contextId).toBe(4242)
  expect(page.breadcrumb).toEqual([
    { title: 'Harbour Analytics', link: 'https://app.pensieve.uk/r/4242/page/1' },
    { title: 'Commercial', link: 'https://app.pensieve.uk/r/4242/page/11' },
  ])
  expect(page.purpose).toBe('How Harbour prices its plans.')
  // The prose keeps its citation links as written and ends before the lists.
  expect(page.body.startsWith('Pricing covers the Team')).toBe(true)
  expect(page.body).toContain('(https://app.pensieve.uk/r/4242/data/8841)')
  expect(page.body).not.toMatch(/Child pages|Linked from|edit_page|Continue with/)
  // None of the head's fields for an agent is prose.
  expect(page.body).not.toMatch(/\*\*(Path|Ref|Tree|Revision|Locks|Evidence|Synthesis|Purpose):/)
  expect(page.kind).toBe('page')
  expect(page.children.map(child => child.link)).toEqual([
    'https://app.pensieve.uk/r/4242/page/21',
    'https://app.pensieve.uk/r/4242/page/23',
  ])
  expect(page.cursor).toBe('30000.a1b2c3d4')
})

test('a later window, and a read in an unknown form, are all body', () => {
  const next = parsePage(NEXT_WINDOW)
  expect(next.title).toBeUndefined()
  expect(next.body).toBe(NEXT_WINDOW)
  expect(next.cursor).toBeNull()
  const odd = parsePage('Something the server has not said before.')
  expect(odd).toEqual({ kind: 'other', breadcrumb: [], facts: [], body: 'Something the server has not said before.', children: [], cursor: null })
  // A source is no Page: it has no path, and nothing of it is left out.
  expect(parsePage(TABLE).body).toContain('| Fixture account 2 |')
})

test("a result beside an image is read past the engine's note, never as raw JSON", () => {
  const text = unwrap(SLACK_CONTENT) ?? ''
  expect(text.startsWith('# Renewal reminder.md')).toBe(true)
  expect(text).not.toMatch(/\[Image: source|"blocks"|\\n/)
  expect(imagesOf(SLACK_CONTENT)).toEqual(['/tmp/tool-results/mcp-pensieve-blob-1.png'])
  // The note and the envelope in one text are read the same.
  const joined = [{ type: 'text', text: SLACK_CONTENT.map(block => block.text).join('\n') }]
  expect(unwrap(joined)?.trim()).toBe(text.trim())
  expect(imagesOf(joined)).toHaveLength(1)
})

test('a source is shown as a person reads it, with nothing written for an agent', () => {
  const source = parsePage(unwrap(SLACK_CONTENT) ?? '')
  expect(source).toMatchObject({
    kind: 'data',
    title: 'Renewal reminder.md',
    link: 'https://app.pensieve.uk/r/4242/data/8950',
    purpose: 'A Slack conversation in the harbour-sales channel where Priya Nair shares a draft reminder.',
    native: { title: 'open in Slack', link: 'https://harbour-analytics.slack.com/archives/C0EXAMPLE01/p1793700001000100' },
  })
  expect(source.facts[0]).toBe('Slack · #harbour-sales')
  expect(source.facts[1]).toMatch(/^modified 4 Nov 2026$/)
  expect(source.body).not.toMatch(/Content hash|Replaced an earlier|Source Metadata|Source Provenance|go deeper|Manifest Anchors|changeset:|«image|\[1793|Slack conversation in/)
  // Each message is its author and a local time over its words; a reply is marked.
  expect(source.body).toMatch(/^\*\*Priya Nair\*\* · \d{1,2} Nov 2026,? (at )?\d\d:\d\d\n\nRenewal reminder draft\n\n\[▣ image\.png\]\(https:\/\/app\.pensieve\.uk\/r\/4242\/file\/images\/4242\/0a1b2c3d\)/)
  expect(source.body).toMatch(/↳ \*\*Tom\*\* · \d{1,2} Nov 2026,? (at )?\d\d:\d\d\n\nlooks good, send it on Monday$/)
  expect(source.body).toContain('[example.com/reminder](https://example.com/reminder)')

  const doc = parsePage(DOC_DATA)
  expect(doc.facts[0]).toBe('Notion')
  expect(doc.native?.title).toBe('open in Notion')
  expect(doc.body).toBe('# Decision\n\nThe Team plan costs £49 per user per month.')
})

test('a Decision is known by its statement, without the fields of its assessment', () => {
  const decision = parsePage(DECISION)
  expect(decision.kind).toBe('decision')
  expect(decision.title).toBe('Harbour Analytics raised the Team plan to £49 per user per month, keeping £39 for existing customers until renewal.')
  // Its standing and date identify it; its number is said only where they are missing.
  expect(decision.facts[0]).toBe('active')
  expect(decision.facts[1]).toMatch(/^decided 3 Nov 2026 by Priya, Tom$/)
  expect(parsePage(DECISION.replace(/^\*\*(Standing|Decided):\*\*.*\n/gm, '')).facts).toEqual(['Decision 301'])
  // The statement opens the body as prose, then why.
  expect(decision.body.startsWith('Harbour Analytics raised the Team plan')).toBe(true)
  expect(decision.body).toContain('\n\n**Why:** Costs rose, and renewal is the fair moment')
  expect(decision.body).toContain('> The Team plan costs £49')
  expect(decision.body).not.toMatch(/Source assessment|Assessed source hash|\*\*(Ref|Revision|Standing|Recorded):/)
})

test("a PNG's size is read from its head", () => {
  expect(pngSize(PNG_HEAD)).toEqual({ width: 96, height: 96 })
  expect(pngSize('bm90IGEgcG5nIGF0IGFsbCwgbm90IGV2ZW4gY2xvc2U=')).toBeNull()
})

test('a read that says it is restricted names its topics', () => {
  const note = '**Restricted to:** Company finances, People & hiring — only members holding these sensitive topics can read this Page; it carries the topics of the passages it quotes.'
  expect(parsePage(LONG_PAGE.replace('**Path:**', `${note}\n**Path:**`)).restricted).toBe('Company finances, People & hiring')
  expect(parsePage(DOC_DATA.replace('**Type:**', `${note}\n**Type:**`)).restricted).toBe('Company finances, People & hiring')
  expect(parsePage(LONG_PAGE).restricted).toBeUndefined()
})
