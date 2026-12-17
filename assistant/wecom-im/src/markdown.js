/**
 * 企业微信智能机器人 markdown 的纯文本工具（不依赖 im-core）。
 * 支持的语法（文档 101138 示例）：# ## ### 标题、**粗体**、*斜体*、- / 1. 列表、> 引用、[文字](链接)、`代码`、``` 代码块、---、表格。
 * 单条 content 上限 20480 字节（UTF-8）。
 */

export const MAX_BYTES = 20480
/** 留一点余量给流式消息尾部的提示语等。 */
export const SPLIT_BYTES = 20000

export const utf8Length = s => Buffer.byteLength(String(s), 'utf8')

/** 按 UTF-8 字节切成不超过 max 的若干段：优先在空行、其次换行、最后在字符边界切；不切断代码块围栏。 */
export function splitByBytes(text, max = SPLIT_BYTES) {
  const out = []
  let rest = String(text)
  while (utf8Length(rest) > max) {
    // 找到 max 字节内最长的前缀（按字符）
    let lo = 0, hi = rest.length
    while (lo < hi) {
      const mid = Math.ceil((lo + hi) / 2)
      if (utf8Length(rest.slice(0, mid)) <= max) lo = mid
      else hi = mid - 1
    }
    let cut = lo
    const head = rest.slice(0, cut)
    const para = head.lastIndexOf('\n\n')
    const line = head.lastIndexOf('\n')
    if (para > cut * 0.5) cut = para
    else if (line > cut * 0.5) cut = line
    let piece = rest.slice(0, cut)
    // 切点落在代码块内部：补上闭合围栏，下一段重新打开
    const fences = (piece.match(/^```/gm) ?? []).length
    let reopen = ''
    if (fences % 2 === 1) {
      const lang = /^```(\S*)/m.exec(piece.slice(piece.lastIndexOf('```')))?.[1] ?? ''
      piece += '\n```'
      reopen = '```' + lang + '\n'
    }
    out.push(piece.replace(/\s+$/, ''))
    rest = reopen + rest.slice(cut).replace(/^\n+/, '')
  }
  if (rest.trim()) out.push(rest)
  return out
}

/** 单元格文字：去换行、转义竖线。 */
export function cell(text) {
  return String(text ?? '').replace(/\s*\n\s*/g, ' ').replace(/\|/g, '\\|').trim()
}

/**
 * 表格 → GFM 表格。rows: string[][]，第一行作表头；aligns: ('left'|'center'|'right'|undefined)[]。
 */
export function renderTable(rows, aligns = []) {
  if (!rows.length) return ''
  const width = Math.max(...rows.map(r => r.length))
  const pad = r => [...r, ...Array(width - r.length).fill('')]
  const sep = Array.from({ length: width }, (_, i) => {
    const a = aligns[i]
    return a === 'center' ? ':---:' : a === 'right' ? '---:' : a === 'left' ? ':---' : '---'
  })
  const line = r => `| ${pad(r).map(cell).join(' | ')} |`
  return [line(rows[0]), `| ${sep.join(' | ')} |`, ...rows.slice(1).map(line)].join('\n')
}

/** 代码块：围栏比内容里最长的反引号串更长。 */
export function fence(body, lang = '') {
  const b = String(body).replace(/\n+$/, '')
  let longest = 0, run = 0
  for (const ch of b) { run = ch === '`' ? run + 1 : 0; longest = Math.max(longest, run) }
  const f = '`'.repeat(Math.max(3, longest + 1))
  return `${f}${String(lang).replace(/[^\w+#.-]/g, '')}\n${b}\n${f}`
}

export function codeSpan(text) {
  const body = String(text).replace(/\s*\n\s*/g, ' ')
  if (!body) return ''
  let longest = 0, run = 0
  for (const ch of body) { run = ch === '`' ? run + 1 : 0; longest = Math.max(longest, run) }
  const d = '`'.repeat(longest + 1)
  const pad = body.startsWith('`') || body.endsWith('`') ? ' ' : ''
  return `${d}${pad}${body}${pad}${d}`
}

export function markdownUrl(href) {
  return String(href).replace(/[\s()<>]/g, ch => encodeURIComponent(ch))
}
