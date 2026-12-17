// 纯函数：入站解析、会话 id、白名单、markdown 切分/表格。无需 im-core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync, utimesSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { chatRefOf, decodeMessage, parseChatId, readReferrer, referrerOf, stripMention } from '../src/decode.js'
import { AccessList } from '../src/access.js'
import { fence, renderTable, splitByBytes, utf8Length } from '../src/markdown.js'

test('decode single text', () => {
  const m = decodeMessage({ headers: { req_id: 'R1' }, body: { msgid: 'M1', chattype: 'single', from: { userid: 'zs' }, msgtype: 'text', text: { content: ' 你好 ' }, create_time: 1700000000 } })
  assert.equal(m.text, '你好')
  assert.deepEqual(m.chat, { id: 'user:zs', type: 'direct', raw: 'zs' })
  assert.equal(m.reqId, 'R1')
  assert.equal(m.time, 1700000000000)
})

test('decode group @mention, mixed and quote', () => {
  const g = decodeMessage({ headers: { req_id: 'R2' }, body: { msgid: 'M2', chattype: 'group', chatid: 'wrG', from: { userid: 'ls' }, msgtype: 'text', text: { content: '@舆情助手 最近有负面吗' } } }, { botName: '舆情助手' })
  assert.equal(g.text, '最近有负面吗')
  assert.equal(g.chat.id, 'group:wrG')
  const g2 = decodeMessage({ headers: { req_id: 'R3' }, body: { msgid: 'M3', chattype: 'group', chatid: 'wrG', from: { userid: 'ls' }, msgtype: 'text', text: { content: '@RobotA hello robot' } } })
  assert.equal(g2.text, 'hello robot')
  const mixed = decodeMessage({ headers: { req_id: 'R4' }, body: { msgid: 'M4', chattype: 'single', from: { userid: 'a' }, msgtype: 'mixed', mixed: { msg_item: [{ msgtype: 'text', text: { content: '看这个' } }, { msgtype: 'image', image: { url: 'u', aeskey: 'k' } }] }, quote: { msgtype: 'text', text: { content: '上一条' } } } })
  assert.equal(mixed.text, '看这个')
  assert.deepEqual(mixed.attachments, [{ kind: 'image', label: '[图片]' }])
  assert.equal(mixed.quote, '上一条')
  assert.equal(decodeMessage({ body: { chattype: 'single' } }), undefined)
})

test('chat ids and referrer round-trip through JSON', () => {
  assert.deepEqual(parseChatId('group:wrX'), { chatid: 'wrX', chat_type: 2 })
  assert.deepEqual(parseChatId('user:zs'), { chatid: 'zs', chat_type: 1 })
  assert.equal(chatRefOf({ chattype: 'single' }), undefined)
  const m = decodeMessage({ headers: { req_id: 'R' }, body: { msgid: 'M', chattype: 'single', from: { userid: 'zs' }, msgtype: 'voice', voice: { content: '语音转文字' } } })
  assert.equal(m.text, '语音转文字')
  const ref = JSON.parse(JSON.stringify(referrerOf(m, 123)))
  assert.deepEqual(readReferrer(ref), { wecom: 1, reqId: 'R', msgid: 'M', chatId: 'user:zs', chatType: 'direct', receivedAt: 123 })
  assert.equal(readReferrer({ reqId: 'R' }), undefined)
  assert.equal(stripMention('@a b', { group: false }), '@a b')
})

test('access list: missing file denies; users/chats; hot reload', () => {
  const dir = mkdtempSync(join(tmpdir(), 'wecom-acl-'))
  const p = join(dir, 'acl.json')
  const acl = new AccessList(p)
  const dm = { userId: 'zs', chat: { type: 'direct', raw: 'zs' } }
  const grp = { userId: 'other', chat: { type: 'group', raw: 'wrG' } }
  assert.equal(acl.admits(dm), false)
  writeFileSync(p, JSON.stringify({ users: ['zs'], chats: ['wrG'] }))
  assert.equal(acl.admits(dm), true)
  assert.equal(acl.admits(grp), true)
  assert.equal(acl.admits({ userId: 'other', chat: { type: 'direct', raw: 'other' } }), false)
  writeFileSync(p, '{bad json')
  utimesSync(p, new Date(), new Date(Date.now() + 5000))
  assert.equal(acl.admits(dm), false)
})

test('markdown split keeps every piece under the byte cap and closes fences', () => {
  const para = '这是一段测试文字。'.repeat(200)          // ~5400 bytes
  const text = Array.from({ length: 10 }, () => para).join('\n\n') + '\n\n' + fence('x = 1\n'.repeat(3000), 'python')
  const parts = splitByBytes(text, 20000)
  assert.ok(parts.length >= 3)
  for (const p of parts) {
    assert.ok(utf8Length(p) <= 20000 + 8, `piece ${utf8Length(p)} bytes`)
    assert.equal((p.match(/^```/gm) ?? []).length % 2, 0, 'fences balanced')
  }
  assert.equal(parts.join('').replace(/\s|`|python/g, '').length > 0, true)
})

test('table rendering', () => {
  const t = renderTable([['品牌', '负面'], ['世纪', '3'], ['长江|探索', '2']], [undefined, 'right'])
  assert.equal(t, '| 品牌 | 负面 |\n| --- | ---: |\n| 世纪 | 3 |\n| 长江\\|探索 | 2 |')
})
