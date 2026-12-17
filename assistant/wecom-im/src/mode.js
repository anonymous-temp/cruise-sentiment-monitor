/**
 * 企业微信 `markdown` 模式：把 Satori 元素树渲染成企业微信智能机器人支持的 markdown 子集。
 *
 * 原生渲染：text p br b i u s span code pre h1-h6 ul ol li blockquote hr a table tr th td at，
 * img/audio/video/file 作为单独的媒体消息（先上传临时素材拿 media_id，再以 file/image/voice/video 消息发出）。
 * 其余标签走 im-core 的通用降级。超长正文按 20000 字节切成多条。
 */
import { defineMode, ElementRegistry, isPhrasingContainer, variantsOf } from '@deepseek-ai/cordis-plugin-im-core'
import { codeSpan, fence, markdownUrl, MAX_BYTES, renderTable, splitByBytes, utf8Length } from './markdown.js'

export const BLOCK = Object.freeze({ kind: 'block' })
const isBlock = n => typeof n === 'object' && n?.kind === 'block'
const isVerbatim = n => typeof n === 'object' && n?.kind === 'verbatim'
const verbatim = text => ({ kind: 'verbatim', text })
const trimNewlines = t => t.replace(/^\n+|\n+$/g, '')
const collapse = t => t.replace(/\n{3,}/g, '\n\n')

/** 对连续文字段做变换；结构节点原样通过并打断文字段。sep 定义时块边界并入文字段。 */
function mapRuns(nodes, fn, sep) {
  const out = []
  let run
  let index = 0
  const flush = () => { if (run) { const t = run.join(''); run = undefined; out.push(fn(t, index++)) } }
  for (const node of nodes) {
    if (typeof node === 'string') (run ??= []).push(node)
    else if (isBlock(node) && sep !== undefined) (run ??= []).push(sep)
    else { flush(); out.push(node) }
  }
  flush()
  return out
}

/** 节点 → 行（代码块的行标记为 literal，不做任何折叠）。 */
function flattenRuns(nodes, format = t => t, sep = '\n') {
  const lines = []
  let run
  const flush = () => {
    if (!run) return
    const text = format(run.join(''))
    run = undefined
    for (const line of text.split('\n')) lines.push({ text: line, literal: false })
  }
  for (const node of nodes) {
    if (typeof node === 'string') (run ??= []).push(node)
    else if (isBlock(node)) (run ??= []).push(sep)
    else if (isVerbatim(node)) { flush(); for (const line of node.text.split('\n')) lines.push({ text: line, literal: true }) }
    else flush()
  }
  flush()
  while (lines.length && !lines[0].text.trim()) lines.shift()
  while (lines.length && !lines[lines.length - 1].text.trim()) lines.pop()
  return lines
}

function wrapInline(nodes, open, close) {
  return mapRuns(nodes, text => {
    const m = /^(\s*)([\s\S]*?)(\s*)$/.exec(text)
    return m[2] ? `${m[1]}${open}${m[2]}${close}${m[3]}` : text
  })
}

function block(nodes, fn) {
  const inner = fn ? mapRuns(nodes, (t, i) => fn(trimNewlines(collapse(t)), i), '\n') : nodes
  return [BLOCK, ...inner, BLOCK]
}

const MEDIA_KIND = { img: 'image', audio: 'audio', video: 'video', file: 'file' }
const MEDIA_LABEL = { img: '图片', audio: '语音', video: '视频', file: '文件' }

function mediaNode(el, ctx) {
  const a = el.attrs ?? {}
  const meta = {}
  if (a.name !== undefined) meta.name = a.name
  if (a.duration !== undefined) meta.duration = a.duration
  if (a.width !== undefined) meta.width = a.width
  if (a.height !== undefined) meta.height = a.height
  const caption = a.alt ?? a.name
  const node = { kind: 'media', tag: el.type, ref: ctx.resource(MEDIA_KIND[el.type], a.src, meta), label: `[${MEDIA_LABEL[el.type]}${caption ? `: ${caption}` : ''}]`, path: ctx.stableId(el) }
  const parent = ctx.ancestors[ctx.ancestors.length - 1]
  if (parent && isPhrasingContainer(parent.type)) ctx.report.moved.push({ tag: el.type, reason: 'wecom-media-split', path: node.path })
  return node
}

function list(el, ctx) {
  const out = [BLOCK]
  let n = el.type === 'ol' ? (el.attrs?.start ?? 1) : 1
  let first = true
  for (const child of el.children) {
    if (child.type !== 'li') continue
    const marker = el.type === 'ol' ? `${n++}. ` : '- '
    const indent = ' '.repeat(marker.length)
    const lines = flattenRuns(ctx.render([child]), t => trimNewlines(t.replace(/\n+/g, '\n')))
    if (!first) out.push('\n')
    first = false
    out.push(lines.map((l, i) => `${i === 0 ? marker : indent}${l.text}`).join('\n'))
  }
  out.push(BLOCK)
  return out
}

function heading(level) {
  return (el, ctx) => block(ctx.render(el.children), t => {
    const one = t.replace(/\n+/g, ' ')
    return level <= 3 ? `${'#'.repeat(level)} ${one}` : `**${one}**`
  })
}

function table(el, ctx) {
  const rows = []
  const aligns = []
  const walk = (node) => {
    for (const child of node.children ?? []) {
      if (child.type === 'tr') {
        const cells = child.children.filter(c => c.type === 'td' || c.type === 'th')
        if (!rows.length) cells.forEach((c, i) => { aligns[i] = c.attrs?.align })
        for (const c of cells) {
          // 企业微信表格单元格只能放一行文字：块级内容（多段、列表）压成一行，按 im-core 约定记一次降级
          if (c.type === 'td' && variantsOf(c, [el, child]).includes('block')) {
            ctx.report.degraded.push({ tag: 'td', variant: 'block', via: 'wecom-table-cell-text', path: ctx.stableId(c) })
          }
        }
        rows.push(cells.map(c => ctx.text(c.children)))
      } else if (child.children?.length) walk(child)
    }
  }
  walk(el)
  if (!rows.length) return []
  return [BLOCK, verbatim(renderTable(rows, aligns)), BLOCK]
}

/** 一段文字 → 正文：段落之间空一行，连续空行折叠。 */
function finishText(parts) {
  const paragraphs = []
  let current = ''
  let literal = false
  const push = () => {
    const raw = current, keep = literal
    current = ''; literal = false
    if (!raw.trim()) return
    paragraphs.push(keep ? trimNewlines(raw) : trimNewlines(collapse(raw)))
  }
  for (const part of parts) {
    if (typeof part === 'string') current += part
    else if (isVerbatim(part)) { current += part.text; literal = true }
    else push()
  }
  push()
  return paragraphs.length ? paragraphs.join('\n\n') : undefined
}

function assemble(nodes, _envelope, ctx) {
  const items = []
  let text = []
  const flush = () => { if (text.length) items.push({ text }); text = [] }
  for (const node of nodes) {
    if (typeof node === 'string' || isBlock(node) || isVerbatim(node)) text.push(node)
    else if (node?.kind === 'media') { flush(); items.push({ media: node }) }
  }
  flush()
  const drafts = []
  for (const item of items) {
    if (item.media) { drafts.push({ kind: 'media', tag: item.media.tag, ref: item.media.ref, label: item.media.label }); continue }
    const content = finishText(item.text)
    if (content === undefined) continue
    for (const piece of splitByBytes(content)) drafts.push({ kind: 'markdown', content: piece })
  }
  if (!drafts.length) drafts.push({ kind: 'markdown', content: ' ' })
  if (drafts.length > 1) ctx.report.split += drafts.length - 1
  return drafts
}

/** 媒体类型：图片 → image，mp4 视频 → video，amr 语音 → voice，其余一律按文件发（文件上限 20MB）。 */
export function wecomMediaType(tag, resolved) {
  const t = resolved?.extra?.type
  if (t) return t
  return tag === 'img' ? 'image' : 'file'
}

function serialize(prepared) {
  const d = prepared.draft
  if (d.kind === 'markdown') return { type: 'markdown', content: d.content }
  const r = prepared.resolved.get(d.ref)
  if (!r) throw new Error(`wecom: media ${d.ref?.kind} ${d.ref?.src} was not uploaded`)
  return { type: 'media', mediaType: wecomMediaType(d.tag, r), mediaId: r.key, label: d.label }
}

function check(draft) {
  if (draft.kind === 'markdown' && utf8Length(draft.content) > MAX_BYTES) {
    return [{ kind: 'size', key: 'limit.payload.bytes', limit: MAX_BYTES, actual: utf8Length(draft.content), message: 'wecom: markdown content over 20480 bytes' }]
  }
  return []
}

export function createMarkdownMode() {
  const plain = (el, ctx) => ctx.render(el.children)
  const elements = new ElementRegistry()
    .register('text', el => el.attrs.content)
    .register('p', (el, ctx) => block(ctx.render(el.children)))
    .register('br', () => '\n')
    .register('b', (el, ctx) => wrapInline(ctx.render(el.children), '**', '**'))
    .register('i', (el, ctx) => wrapInline(ctx.render(el.children), '*', '*'))
    .register('u', plain)
    .register('s', plain)
    .register('span', plain)
    .register('code', (el, ctx) => codeSpan(ctx.text(el.children)))
    .register('h1', heading(1)).register('h2', heading(2)).register('h3', heading(3))
    .register('h4', heading(4)).register('h5', heading(5)).register('h6', heading(6))
    .register('ul', list)
    .register('ol', list)
    .register('li', plain, { variants: ['nested'] })
    .register('blockquote', (el, ctx) => {
      const lines = flattenRuns(ctx.render(el.children), t => trimNewlines(t.replace(/\n{3,}/g, '\n\n')), '\n\n')
      return [BLOCK, lines.map(l => (l.literal || l.text.trim() ? `> ${l.text}` : '>')).join('\n'), BLOCK]
    })
    .register('pre', (el, ctx) => {
      const body = ctx.text(el.children)
      return body.trim() ? [BLOCK, verbatim(fence(body, el.attrs?.lang ?? '')), BLOCK] : []
    }, { variants: ['lang'] })
    .register('hr', () => [BLOCK, '---', BLOCK])
    .register('a', (el, ctx) => {
      const href = el.attrs.href
      const label = ctx.text(el.children).trim()
      if (!/^https?:\/\//i.test(href)) return label || href
      return `[${(label || href).replace(/[[\]]/g, '')}](${markdownUrl(href)})`
    })
    .register('at', el => (el.attrs.type === 'all' ? '@所有人' : `@${el.attrs.name ?? el.attrs.id ?? ''}`), { variants: ['user', 'all'] })
    .register('table', table, { variants: ['align'] })
    .register('tr', plain)
    .register('th', plain)
    .register('td', plain)
    .register('img', mediaNode, { variants: ['inline'] })
    .register('audio', mediaNode)
    .register('video', mediaNode)
    .register('file', mediaNode)
  return defineMode()({
    id: 'markdown',
    elements,
    limits: { 'limit.message.parts': 20, 'limit.payload.bytes': MAX_BYTES },
    assemble,
    serialize,
    check,
  })
}
