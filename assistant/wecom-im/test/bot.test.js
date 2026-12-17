// 适配器 × 真实 im-core（cordis Context + Satori）× 模拟服务：入站成会话、白名单、占位流、回复路由、文件上传、模式一致性。
// 需要能解析 @deepseek-ai/cordis-plugin-im-core，所以在 dsh profile 的 node_modules 里跑（bin/test_wecom.sh）；解析不到则跳过。
import { test, before, after } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { setTimeout as sleep } from 'node:timers/promises'
import { MockWecom } from './mock-server.js'

let core, testing, WecomBot
try {
  core = await import('@deepseek-ai/cordis-plugin-im-core')
  testing = await import('@deepseek-ai/cordis-plugin-im-core/testing')
  ;({ WecomBot } = await import('../src/bot.js'))
} catch (error) {
  test('im-core integration', { skip: `im-core not resolvable here (${error.code ?? error.message})` }, () => {})
}

if (core) {
  const dir = mkdtempSync(join(tmpdir(), 'wecom-bot-'))
  const accessFile = join(dir, 'acl.json')
  writeFileSync(accessFile, JSON.stringify({ users: ['zhangsan'], chats: ['wrGROUP1'] }))
  let mock, ctx, bot
  const sessions = []

  before(async () => {
    mock = new MockWecom({ botId: 'bot-test', secret: 'secret-test' })
    await mock.listen()
    ctx = new core.Context()
    await ctx.plugin(core.default)
    ctx.on('message', session => { sessions.push(session) })
    await ctx.plugin(WecomBot, {
      botId: 'bot-test', secret: 'secret-test', url: mock.url, accessFile, botName: '舆情助手',
      thinkingText: '⏳ 正在查询…', backoffBaseMs: 20, ackTimeoutMs: 2000,
    })
    bot = ctx.bots.find(b => b instanceof WecomBot)
    for (let i = 0; i < 100 && bot.status !== core.Status.ONLINE; i++) await sleep(20)
  })
  after(async () => { await ctx?.fiber?.dispose?.(); await mock?.close() })

  test('bot registers as wecom:<BotID> and goes online', () => {
    assert.equal(bot.id, 'wecom:bot-test')
    assert.equal(bot.platform, 'wecom')
    assert.equal(bot.status, core.Status.ONLINE)
  })

  test('admitted single-chat text → placeholder stream + message session with JSON referrer', async () => {
    const n = sessions.length
    const reqId = mock.pushText({ text: '最近7天世纪游轮有几条负面？', userid: 'zhangsan' })
    const ph = await mock.waitFrame(f => f.cmd === 'aibot_respond_msg' && f.headers.req_id === reqId)
    assert.equal(ph.body.msgtype, 'stream')
    assert.equal(ph.body.stream.finish, false)
    for (let i = 0; i < 50 && sessions.length === n; i++) await sleep(20)
    const s = sessions.at(-1)
    const m = s.event.message
    assert.equal(m.chat.id, 'user:zhangsan')
    assert.equal(m.chat.type, 'direct')
    assert.equal(m.sender.id, 'zhangsan')
    assert.equal(m.mentions.self, true)
    assert.equal(core.toText ? core.toText(m.content.children) : m.content.children[0].attrs.content, '最近7天世纪游轮有几条负面？')
    assert.deepEqual(JSON.parse(JSON.stringify(m.referrer)).reqId, reqId)

    // 回答：替换占位（finish=true，同一个 stream.id，同一个 req_id）
    const res = await bot.send({ chat: m.chat, referrer: JSON.parse(JSON.stringify(m.referrer)) }, '**3 条**负面：\n\n- 小红书 1 条\n- 携程 1 条')
    assert.equal(res.handle.parts[0].kind, 'stream')
    const fin = await mock.waitFrame(f => f.cmd === 'aibot_respond_msg' && f.headers.req_id === reqId && f.body.stream?.finish === true)
    assert.equal(fin.body.stream.id, ph.body.stream.id)
    assert.match(fin.body.stream.content, /\*\*3 条\*\*负面/)
    assert.match(fin.body.stream.content, /- 小红书 1 条\n- 携程 1 条/)

    // 第二次回答同一条消息：占位已用掉 → 被动回复 markdown
    await bot.send({ chat: m.chat, referrer: m.referrer }, '补充：数据截至今天。')
    const md = await mock.waitFrame(f => f.cmd === 'aibot_respond_msg' && f.headers.req_id === reqId && f.body.msgtype === 'markdown')
    assert.equal(md.body.markdown.content, '补充：数据截至今天。')
  })

  test('group @mention from a non-listed member of a listed group is admitted; mention stripped', async () => {
    const n = sessions.length
    mock.pushText({ text: '@舆情助手 竞品对比', userid: 'wangwu', group: true, chatid: 'wrGROUP1' })
    for (let i = 0; i < 50 && sessions.length === n; i++) await sleep(20)
    const m = sessions.at(-1).event.message
    assert.equal(m.chat.id, 'group:wrGROUP1')
    assert.equal(m.content.children[0].attrs.content, '竞品对比')
    // Agent 用 im_send（不带引用）作答：仍然落进这个群里还在“查询中”的占位
    const ph = await mock.waitFrame(f => f.cmd === 'aibot_respond_msg' && f.body.stream?.finish === false && f.body.stream?.content === '⏳ 正在查询…' && f.headers.req_id === m.referrer.reqId)
    await bot.send({ chat: m.chat }, '世纪 3 条，长江探索 2 条')
    const fin = await mock.waitFrame(f => f.cmd === 'aibot_respond_msg' && f.body.stream?.finish === true && f.body.stream?.id === ph.body.stream.id)
    assert.equal(fin.body.stream.content, '世纪 3 条，长江探索 2 条')
  })

  test('non-admitted sender gets one hint with their id and no session', async () => {
    const n = sessions.length
    const reqId = mock.pushText({ text: '你好', userid: 'stranger' })
    const hint = await mock.waitFrame(f => f.cmd === 'aibot_respond_msg' && f.headers.req_id === reqId)
    assert.equal(hint.body.msgtype, 'markdown')
    assert.match(hint.body.markdown.content, /stranger/)
    await sleep(150)
    assert.equal(sessions.length, n)
  })

  test('no referrer → proactive aibot_send_msg with chat_type', async () => {
    await bot.send({ chat: { id: 'group:wrOTHER', type: 'group' } }, '晨报已生成')
    const f = await mock.waitFrame(x => x.cmd === 'aibot_send_msg' && x.body.markdown?.content === '晨报已生成')
    assert.equal(f.body.chatid, 'wrOTHER')
    assert.equal(f.body.chat_type, 2)
  })

  test('file element → chunked upload → file message', async () => {
    const big = Buffer.alloc(600 * 1024, 7)               // 2 个分片
    const src = 'data:application/octet-stream;base64,' + big.toString('base64')
    await bot.send({ chat: { id: 'user:zhangsan', type: 'direct' } }, core.h('message', {}, [core.h('file', { src, name: '周报.xlsx' })]))
    const init = await mock.waitFrame(f => f.cmd === 'aibot_upload_media_init')
    assert.equal(init.body.total_chunks, 2)
    assert.equal(init.body.type, 'file')
    const sent = await mock.waitFrame(f => f.cmd === 'aibot_send_msg' && f.body.msgtype === 'file')
    assert.match(sent.body.file.media_id, /^media_up_/)
  })

  test('platform error code is classified (rate limit) and surfaces after retries', async () => {
    mock.failNext.set('aibot_send_msg', 45009)
    // core 对 rate-limit 会重试；第二次成功
    await bot.send({ chat: { id: 'user:zhangsan', type: 'direct' } }, '重试测试')
    const f = await mock.waitFrame(x => x.cmd === 'aibot_send_msg' && x.body.markdown?.content === '重试测试')
    assert.ok(f)
    assert.equal(bot.classify(Object.assign(new Error('x'), { name: 'WecomError' })).kind, 'retryable')
  })

  test('markdown mode renders headings/tables/links and passes im-core conformance', async () => {
    const r = await bot.render({ chat: { id: 'user:zhangsan', type: 'direct' } },
      core.h('message', {}, [core.h('h2', {}, '本周负面'), core.h('table', {}, [
        core.h('tr', {}, [core.h('th', {}, '品牌'), core.h('th', {}, '条数')]),
        core.h('tr', {}, [core.h('td', {}, '世纪'), core.h('td', {}, '3')])]),
      core.h('p', {}, [core.h('a', { href: 'https://example.com/x' }, '原文')])]))
    assert.equal(r.mode, 'markdown')
    assert.equal(r.payloads[0].content, '## 本周负面\n\n| 品牌 | 条数 |\n| --- | --- |\n| 世纪 | 3 |\n\n[原文](https://example.com/x)')
    if (testing?.runConformance) {
      const c = await testing.runConformance(bot, 'markdown')
      assert.equal(c.ok, true, JSON.stringify(c.problems?.slice(0, 3)))
    }
  })
}
