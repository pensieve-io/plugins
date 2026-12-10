// Pure readers of what the Pensieve MCP server returns. Its results are text
// written for a model, so every reader is conservative: it answers `null`
// when the text is not the shape it knows, and the caller then shows nothing
// of its own for it.

import type {
  PensieveCapture,
  PensieveContext,
  PensieveRef,
  PensieveTreeNode,
} from '../types'

export type PensieveTool = { server: string; name: string }

// The same server under each name a session can know it by: the plugin's own,
// the claude.ai connector (either case) and a user-configured one.
const TOOL = /^mcp__(plugin_pensieve_pensieve|claude_ai_pensieve|pensieve|mcp_pensieve_uk)__([a-z_]+)$/i

export function pensieveTool(tool: string): PensieveTool | null {
  const found = TOOL.exec(tool)

  return found?.[1] && found[2] ? { server: found[1], name: found[2] } : null
}

// The note the engine puts in an image block's place. It is no part of the
// result, and the file it names is never opened.
const IMAGE_NOTE = /^\[Image: source: [^\]\n]*\]$/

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

// Pensieve's own app, the one host whose links are Pensieve's.
const APP = 'https://app.pensieve.uk'
const APP_LINK = /^https:\/\/app\.pensieve\.uk\/r\/(\d+)\/([a-z]+)\/([\w-]+)/

// A Pensieve link names its context, kind and id in its path. Reading them is
// not rebuilding the link: the link itself is always kept as returned. A link
// to any other host is not Pensieve's, whatever its path says.
export function refOfLink(link: string, title: string): PensieveRef | null {
  const found = APP_LINK.exec(link)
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

// Where a person opens a Page of the tree in the app. The outline gives a
// Page's id and no link, so this one is built, in the form of the server's
// own links, for the pane's "open in Pensieve" alone: nothing the model reads
// or cites is ever given a built link.
export function pageLink(contextId: number, ref: string): string | undefined {
  const id = /^page:(\d+)$/.exec(ref)?.[1]

  return id === undefined ? undefined : `${APP}/r/${contextId}/page/${id}`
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
  const title = /^(?:\*\*Recorded:\*\* [^\n]+\n\n)?# ([^\n]+)/.exec(text)?.[1]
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
