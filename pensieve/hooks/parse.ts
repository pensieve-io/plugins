// Pure readers of what the Pensieve MCP server returns. Its results are text
// written for a model, so every reader is conservative: it answers `null`
// when the text is not the shape it knows, and the caller then shows nothing
// of its own for it.

import type {
  PensieveCapture,
  PensieveContext,
  PensieveLinked,
  PensieveRef,
  PensieveTreeNode,
} from '../types'

export type PensieveTool = { server: string; name: string }

// The same server under each name a session can know it by: the plugin's own,
// the claude.ai connector (either case) and a user-configured one.
const TOOL = /^mcp__(plugin_pensieve_pensieve|claude_ai_pensieve|pensieve|mcp_pensieve_uk)__([a-z_]+)$/i

export const WRITE_TOOLS = ['save_data', 'create_page', 'edit_page', 'merge_pages', 'move_page', 'delete_page']

export function pensieveTool(tool: string): PensieveTool | null {
  const found = TOOL.exec(tool)

  return found?.[1] && found[2] ? { server: found[1], name: found[2] } : null
}

// The note the engine puts in an image block's place: the file it saved the image to.
const IMAGE_NOTE = /^\[Image: source: ([^\]\n]*)\]$/

// The files the engine saved a result's images to, in the result's order.
export function imagesOf(content: unknown): string[] {
  const blocks = Array.isArray(content) ? content : []

  return blocks.flatMap(block =>
    isRecord(block) && typeof block.text === 'string'
      ? block.text.split('\n').flatMap(line => IMAGE_NOTE.exec(line.trim())?.[1] ?? [])
      : [],
  )
}

// The text of content blocks. Each text block is unwrapped on its own: beside
// an image the engine sends its own note of the image first, and the server's
// JSON after it, which read as one text is no JSON at all.
function textOf(blocks: unknown, depth: number): string | null {
  if (!Array.isArray(blocks)) {
    return null
  }
  const texts = blocks.flatMap(block => {
    const text = isRecord(block) && typeof block.text === 'string' ? unwrap(block.text, depth + 1) : null

    return text === null ? [] : [text]
  })

  return texts.length > 0 ? texts.join('\n') : null
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

// A result arrives as text, as content blocks, or as the JSON of the server's
// structured result (`{"result": "..."}` or `{"blocks": [...]}`) inside either.
export function unwrap(value: unknown, depth = 0): string | null {
  if (depth > 4) {
    return null
  }
  if (typeof value === 'string') {
    // The engine's note of an image, where it comes in the same text, is no part of the result.
    const said = value
      .split('\n')
      .filter(line => !IMAGE_NOTE.test(line.trim()))
      .join('\n')
    const trimmed = said.trim()
    if (trimmed.startsWith('{')) {
      try {
        const inner = unwrap(JSON.parse(trimmed), depth + 1)
        if (inner !== null) {
          return inner
        }
      } catch {
        // Not JSON: the text itself is the result.
      }
    }

    return trimmed.length > 0 ? said : null
  }
  if (Array.isArray(value)) {
    return textOf(value, depth)
  }
  if (!isRecord(value)) {
    return null
  }
  for (const key of ['structuredContent', 'result', 'blocks', 'content', 'text']) {
    const inner = unwrap(value[key], depth + 1)
    if (inner !== null) {
      return inner
    }
  }

  return null
}

const KINDS = ['page', 'data', 'decision', 'transcript'] as const

const LINK = /\[((?:\\.|[^\]\\])+)\]\((https?:\/\/[^)\s]+)\)/

function plain(text: string): string {
  return text.replace(/\\(.)/g, '$1').trim()
}

// A Pensieve link names its context, kind and id in its path. Reading them is
// not rebuilding the link: the link itself is always kept as returned.
export function refOfLink(link: string, title: string): PensieveRef | null {
  const found = /\/r\/(\d+)\/([a-z]+)\/([\w-]+)/.exec(link)
  if (!found?.[1] || !found[2] || !found[3]) {
    return null
  }
  const kind = KINDS.find(one => one === found[2]) ?? 'other'

  return {
    ref: `${found[2]}:${found[3]}`,
    kind,
    title,
    link,
    contextId: Number(found[1]),
  }
}

const TREE_LINE = /^((?:[│ ] {3})*)(?:[├└]── )?\S+ "(.*)" \((page:\d+)\)(.*)$/

export function parseTree(text: string): PensieveTreeNode[] | null {
  const lines = text.split('\n')
  if (!/^# Tree: `[^`]+`/.test(lines[0] ?? '')) {
    return null
  }
  const nodes: PensieveTreeNode[] = []
  let line = 2
  for (; line < lines.length && lines[line] !== ''; line++) {
    const found = TREE_LINE.exec(lines[line] ?? '')
    if (!found?.[2] || !found[3]) {
      return null
    }
    const rest = found[4] ?? ''
    const isRoot = nodes.length === 0
    const restricted = /\[restricted: ([^\]]+)\]/.exec(rest)?.[1]
    nodes.push({
      ref: found[3],
      title: found[2],
      depth: isRoot ? 0 : (found[1] ?? '').length / 4 + 1,
      below: Number(/\(\+(\d+) below/.exec(rest)?.[1] ?? 0),
      ...(restricted ? { restricted } : {}),
    })
  }

  return lines[1] === '' && nodes.length > 0 ? nodes : null
}

// The Page, source or Decision a `read` result is of: its title and the link
// its head gives, exactly as sent. Null where the head names none.
export function parseRead(text: string): PensieveRef | null {
  const title = /^# (.+)$/.exec(text.split('\n')[0] ?? '')?.[1]
  if (title === undefined) {
    return null
  }
  for (const line of text.split('\n')) {
    if (line.startsWith('## ') || line === '---') {
      break
    }
    const link = /^\*\*(?:Ref|ID):\*\* ?(.*)$/.exec(line)?.[1]
    const found = link === undefined ? undefined : LINK.exec(link)?.[2]
    if (found !== undefined) {
      return refOfLink(found, plain(title))
    }
  }

  return null
}

export function parseContexts(text: string): PensieveContext[] | null {
  const contexts = text.split('\n').flatMap(line => {
    const found = /^- \*\*(.+)\*\* \(id: `(\d+)`, role: ([a-z]+)\) — /.exec(line)

    return found?.[1] && found[2] ? [{ id: Number(found[2]), name: found[1] }] : []
  })
  const stated = /^You have access to (\d+) context/.exec(text)?.[1]

  return contexts.length > 0 && (stated === undefined || Number(stated) === contexts.length)
    ? contexts
    : null
}

// The plugin's own answer to /pensieve:status, :pause and :resume, as its
// capture hook words it. Anything else leaves what is known unchanged.
export function parseCapture(answer: string): Partial<PensieveCapture> | null {
  if (/^Pensieve (transcript )?status\n/.test(answer)) {
    const fields: [string, string][] = []
    for (const line of answer.split('\n')) {
      const field = /^([A-Z][A-Za-z ]+): (.+)$/.exec(line)
      if (field?.[1] && field[2]) {
        fields.push([field[1], field[2]])
      }
    }
    const named = new Map(fields)
    const saving = named.get('Saving')
    const state =
      saving === 'on' ? 'on' : saving === 'off' ? 'off' : saving?.startsWith('paused') ? 'paused' : null
    if (state === null) {
      return null
    }
    const context = named.get('Context')
    const reason = named.get('Reason')

    return { saving: state, fields, ...(context ? { context } : {}), ...(reason ? { reason } : {}) }
  }
  if (answer.startsWith('Pensieve: saving is paused for this conversation')) {
    return { saving: 'paused' }
  }
  if (answer.startsWith('Pensieve: saving is back on for this conversation')) {
    return { saving: 'on' }
  }

  return null
}

const CONTINUES = /\n\n---\n\n\*[^\n]*Continue with `read\(([^\n]*)\)`\. [^\n]*\*\s*$/

function linked(line: string): PensieveLinked | null {
  const found = LINK.exec(line)
  if (!found?.[1] || !found[2]) {
    return null
  }

  return { title: plain(found[1]), link: found[2] }
}

type ReaderKind = 'page' | 'data' | 'decision' | 'other'

type PageWindow = {
  kind: ReaderKind
  title?: string
  link?: string
  contextId?: number
  breadcrumb: PensieveLinked[]
  /** A Page's purpose, a source's summary, a Decision's rationale. */
  purpose?: string
  /** What a person wants to know of a source or a Decision at a glance, in order. */
  facts: string[]
  /** The sensitive topics that restrict it, where the read says so. */
  restricted?: string
  /** Where a source lives in the tool it came from. */
  native?: PensieveLinked
  body: string
  children: PensieveLinked[]
  cursor: string | null
}

const DATE = { day: 'numeric', month: 'short', year: 'numeric' } as const

function day(iso: string): string {
  const date = new Date(iso)

  return Number.isNaN(date.getTime()) ? iso : date.toLocaleDateString('en-GB', DATE)
}

// A read's head: its `**Name:** value` lines, by name.
function fieldsOf(head: string): Map<string, string> {
  return new Map(
    head.split('\n').flatMap(line => {
      const field = /^\*\*([^*:]+):\*\* (.+)$/.exec(line)

      return field?.[1] && field[2] ? [[field[1], field[2]] as [string, string]] : []
    }),
  )
}

// Source text as a person reads it. An image the terminal cannot draw becomes
// a named link to its file, on a line of its own; a Slack message becomes its author and local time
// over its words, in place of the stored `- [epoch] Name: words`.
function readable(body: string): string {
  return body
    .replace(/ ?«image: [^»]*»/g, '')
    .replace(/!\[([^\]]*)\]\((https?:\/\/[^)\s]+)\)/g, (_, name: string, href: string) => `\n\n[▣ ${name || 'image'}](${href})\n\n`)
    .replace(/<(https?:\/\/[^|>\s]+)\|([^>]+)>/g, '[$2]($1)')
    .replace(/<(https?:\/\/[^|>\s]+)>/g, '$1')
    .replace(/^( *)- \[(\d{9,11})\.\d+\] ([^:\n]+): ?(.*)$/gm, (_, indent: string, epoch: string, name: string, words: string) => {
      const at = new Date(Number(epoch) * 1000).toLocaleString('en-GB', { ...DATE, hour: '2-digit', minute: '2-digit' })

      return `${indent === '' ? '' : '↳ '}**${name}** · ${at}\n\n${words}\n`
    })
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}

// The sections of a source read that are for an agent's routing, not a reader.
const MACHINE = /\n(?:---\n+)?## (?:Manifest Anchors|Source Metadata|Source Provenance|Where to go deeper|Replaced an earlier version)\n[\s\S]*$/
// The lines of a Decision's evidence that record how it was assessed.
const ASSESSED = /^ *(?:Source assessment|Assessed source hash): .*\n?/gm

// What the reader pane shows of one `read`: for a Page its title, where it
// sits, its purpose, prose and children; for a source its name, origin,
// summary and text; for a Decision its statement, standing and evidence. The
// fields and sections written for an agent are left out. A window that
// continues an earlier one opens with the server's note of where and has no
// heading: it, and a read in a form this does not know, is all body, read as
// `continued` says.
export function parsePage(text: string, continued?: ReaderKind): PageWindow {
  const cursor = /cursor="([^"]+)"/.exec(CONTINUES.exec(text)?.[1] ?? '')?.[1] ?? null
  const whole = text.replace(CONTINUES, '')
  const title = /^# (.+)\n/.exec(whole)?.[1]
  if (title === undefined) {
    const kind = continued ?? 'other'
    const body = kind === 'data' ? readable(whole.replace(MACHINE, '')) : whole.trim()

    return { kind, breadcrumb: [], facts: [], body, children: [], cursor }
  }
  const split = whole.indexOf('\n---\n')
  // With no rule beneath it the head is the heading and the fields under it.
  const headEnd = split === -1 ? (/\n\n(?!\*\*|\n)/.exec(whole)?.index ?? whole.length) : split
  const head = whole.slice(0, headEnd)
  let rest = whole.slice(split === -1 ? headEnd : split + 5)
  const fields = fieldsOf(head)
  const link = LINK.exec(fields.get('Ref') ?? fields.get('ID') ?? '')?.[2]
  const found = /\/r\/(\d+)\/(page|data|decision)\//.exec(link ?? '')
  const kind: ReaderKind = found?.[2] === 'page' || found?.[2] === 'data' || found?.[2] === 'decision' ? found[2] : 'other'
  const contextId = found?.[1] ? Number(found[1]) : undefined
  // "**Restricted to:** Topic, Topic — only members holding…"
  const restricted = fields.get('Restricted to')?.split(' — ')[0]?.trim()
  const known = {
    ...(link ? { link } : {}),
    ...(contextId ? { contextId } : {}),
    ...(restricted ? { restricted } : {}),
    cursor,
  }

  if (kind === 'data') {
    const origin = /^## Source Provenance\n[^\n]*\n- ([^—\n]+?) — .*? — (https?:\/\/\S+)$/m.exec(head)
    const channel = /^# Slack conversation in (#\S+)\n+/.exec(rest.trimStart())
    const modified = fields.get('Source modified')
    const summary = fields.get('Summary')
    const body = readable((channel ? rest.trimStart().slice(channel[0].length) : rest).replace(MACHINE, ''))

    return {
      kind,
      title: plain(title),
      ...known,
      breadcrumb: [],
      ...(summary ? { purpose: summary } : {}),
      facts: [
        [origin?.[1], channel?.[1]].filter(Boolean).join(' · ') || 'Source',
        ...(modified ? [`modified ${day(modified)}`] : []),
      ],
      ...(origin?.[1] && origin[2] ? { native: { title: `open in ${origin[1]}`, link: origin[2] } } : {}),
      body,
      children: [],
    }
  }
  if (kind === 'decision' || fields.has('Statement')) {
    const statement = fields.get('Statement')
    const decided = fields.get('Decided')
    const by = fields.get('Decided by')
    const rationale = fields.get('Rationale')
    const sections = whole.slice(headEnd).replace(ASSESSED, '').trim()
    const said = [
      ...(fields.has('Standing') ? [fields.get('Standing') ?? ''] : []),
      ...(decided ? [`decided ${day(decided)}${by ? ` by ${by}` : ''}`] : []),
    ]

    return {
      kind: 'decision',
      title: statement ?? plain(title),
      ...known,
      breadcrumb: [],
      // Its standing and date say which it is; its number does only where they are missing.
      facts: said.length > 0 ? said : [plain(title)],
      // The statement is prose, read first; the head names only what kind of thing this is.
      body: [statement ?? '', rationale ? `**Why:** ${rationale}` : '', sections].filter(Boolean).join('\n\n'),
      children: [],
    }
  }

  const breadcrumb = head.split('\n').flatMap(line => {
    const crumb = line.startsWith('  [') ? linked(line) : null

    return crumb ? [{ title: crumb.title, link: crumb.link }] : []
  })
  const purpose = fields.get('Purpose') ?? fields.get('Summary')
  const children: PensieveLinked[] = []
  const listed = /(?:^|\n)(?:---\n\n)?## Child pages\n\n((?:- [^\n]*\n?)+)/.exec(rest)
  if (listed?.[1]) {
    for (const line of listed[1].split('\n')) {
      const child = linked(line)
      if (child) {
        children.push(child)
      }
    }
    rest = rest.slice(0, listed.index)
  }
  // Beneath the prose the server lists inbound links and notes for an agent.
  const tail = /(?:^|\n)(?:---\n\n)?(?:## Linked from\n|\*Quoted evidence omitted|\*Wrong, stale or incomplete\?)/.exec(rest)

  return {
    kind,
    title: plain(title),
    ...known,
    breadcrumb,
    ...(purpose ? { purpose } : {}),
    facts: [],
    body: (tail ? rest.slice(0, tail.index) : rest).trim(),
    children,
  }
}

// What a read call names, when its result did not say: only references the
// call itself spelled (`page:12`, a Pensieve link), never one built from an id.
export function refsOfIdentifier(identifier: unknown): PensieveRef[] {
  const named = Array.isArray(identifier) ? identifier : [identifier]

  return named.flatMap(one => {
    if (typeof one !== 'string') {
      return []
    }
    const found = /^(page|data|decision|transcript):(\d+)$/.exec(one)
    const kind = KINDS.find(known => known === found?.[1])
    if (found && kind) {
      return [{ ref: one, kind, title: one }]
    }
    const linked = one.startsWith('http') ? refOfLink(one, one) : null

    return linked ? [linked] : []
  })
}

/** A line `readable` leaves for an image: its name and the link to its file. */
export const IMAGE_LINE = /^\[▣ ([^\]]*)\]\((https?:\/\/[^)\s]+)\)$/

// A PNG's pixel size, from the first 24 bytes of the file, base64.
export function pngSize(base64: string): { width: number; height: number } | null {
  let bytes
  try {
    bytes = atob(base64)
  } catch {
    return null
  }
  if (bytes.length < 24 || bytes.slice(1, 4) !== 'PNG') {
    return null
  }
  const word = (at: number) =>
    ((bytes.charCodeAt(at) << 24) | (bytes.charCodeAt(at + 1) << 16) | (bytes.charCodeAt(at + 2) << 8) | bytes.charCodeAt(at + 3)) >>> 0
  const size = { width: word(16), height: word(20) }

  return size.width > 0 && size.height > 0 ? size : null
}
