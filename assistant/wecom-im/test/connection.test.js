// 长连接协议客户端 × 模拟服务：订阅、心跳、回执关联、同 req_id 串行、断线重连、被踢、订阅失败。无需 im-core。
import { test, before, after } from 'node:test'
import assert from 'node:assert/strict'
import { setTimeout as sleep } from 'node:timers/promises'
import { MockWecom } from './mock-server.js'
import { Cmd, WecomConnection, WecomError } from '../src/connection.js'

let mock
before(async () => { mock = new MockWecom(); await mock.listen() })
after(async () => { await mock.close() })

const conns = []
function connect(extra = {}) {
  const c = new WecomConnection({ botId: 'bot-test', secret: 'secret-test', url: mock.url, heartbeatMs: 60_000, ackTimeoutMs: 1000, backoffBaseMs: 20, backoffMaxMs: 100, ...extra })
  conns.push(c)
  c.start()
  return c
}
after(async () => { for (const c of conns) await c.stop() })

test('subscribe frame carries bot_id/secret and goes online', async () => {
  const c = connect()
  await c.waitOnline(2000)
  const sub = await mock.waitFrame(f => f.cmd === Cmd.SUBSCRIBE)
  assert.deepEqual(sub.body, { bot_id: 'bot-test', secret: 'secret-test' })
  assert.match(sub.headers.req_id, /^aibot_subscribe_\d+_[0-9a-f]{8}$/)
  assert.equal(c.state, 'online')
  await c.stop()
})

test('wrong secret → auth-failed after maxAuthFailures, no endless retry', async () => {
  const before = mock.subscribes
  const c = connect({ secret: 'wrong', maxAuthFailures: 2 })
  await assert.rejects(c.waitOnline(3000), err => err instanceof WecomError && err.code === 40058)
  await sleep(300)
  assert.equal(c.state, 'auth-failed')
  assert.equal(mock.subscribes - before, 2)
  await c.stop()
})

test('callback is emitted; respond acks are correlated and serialized per req_id', async () => {
  const c = connect()
  await c.waitOnline(2000)
  const got = new Promise(r => c.once('message', r))
  const reqId = mock.pushText({ text: '最近7天有几条负面？' })
  const frame = await got
  assert.equal(frame.cmd, Cmd.MSG_CALLBACK)
  assert.equal(frame.body.text.content, '最近7天有几条负面？')
  const n0 = mock.frames.length
  const p1 = c.request(Cmd.RESPOND, { msgtype: 'stream', stream: { id: 's1', finish: false, content: 'a' } }, { reqId })
  const p2 = c.request(Cmd.RESPOND, { msgtype: 'stream', stream: { id: 's1', finish: true, content: 'ab' } }, { reqId })
  const [a1, a2] = await Promise.all([p1, p2])
  assert.equal(a1.errcode, 0); assert.equal(a2.errcode, 0)
  const sent = mock.frames.slice(n0).filter(f => f.cmd === Cmd.RESPOND)
  assert.deepEqual(sent.map(f => f.body.stream.content), ['a', 'ab'])
  assert.ok(sent.every(f => f.headers.req_id === reqId))
  mock.failNext.set(Cmd.SEND, 45009)
  await assert.rejects(c.request(Cmd.SEND, { chatid: 'x', chat_type: 1, msgtype: 'markdown', markdown: { content: 'hi' } }), err => err.code === 45009)
  await c.stop()
})

test('heartbeat pings; missing acks force a reconnect', async () => {
  const c = connect({ heartbeatMs: 40 })
  await c.waitOnline(2000)
  await mock.waitFrame(f => f.cmd === Cmd.PING)
  const subs = mock.subscribes
  mock.silentPing = true
  try {
    await sleep(400)
    assert.ok(mock.subscribes > subs, 'reconnected after missed pongs')
  } finally { mock.silentPing = false }
  await c.waitOnline(2000)
  await c.stop()
})

test('server closes the socket → client reconnects and resubscribes', async () => {
  const c = connect()
  await c.waitOnline(2000)
  const subs = mock.subscribes
  for (const p of mock.live) p.close(1001)
  await sleep(300)
  await c.waitOnline(2000)
  assert.ok(mock.subscribes > subs)
  await c.stop()
})

test('a second connection kicks the first (disconnected_event) and the first stays down', async () => {
  const a = connect()
  await a.waitOnline(2000)
  const kicked = new Promise(r => a.once('kicked', r))
  const b = connect()
  await b.waitOnline(2000)
  await kicked
  await sleep(200)
  assert.equal(a.state, 'kicked')
  assert.equal(b.state, 'online')
  await assert.rejects(a.request(Cmd.SEND, {}), err => err instanceof WecomError)
  await a.stop(); await b.stop()
})
