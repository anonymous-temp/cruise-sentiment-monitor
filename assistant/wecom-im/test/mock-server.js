/**
 * 测试用的企业微信长连接模拟服务（无依赖的最小 RFC 6455 实现 + 文档 101463 的帧语义）。
 *
 *   aibot_subscribe       bot_id/secret 对 → errcode 0；不对 → errcode 40058 并关闭
 *   ping                  → errcode 0（silentPing=true 时不回，用来测心跳超时）
 *   aibot_respond_msg / aibot_respond_welcome_msg / aibot_send_msg → 记录并回 errcode 0（可用 failNext 注入错误码）
 *   aibot_upload_media_init/chunk/finish → upload_id / media_id
 *   pushText(...)         向客户端推 aibot_msg_callback；kick() 推 disconnected_event 后关闭
 */
import { createServer } from 'node:http'
import { createHash, randomBytes } from 'node:crypto'
import { EventEmitter } from 'node:events'

const GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'

function encodeFrame(text, opcode = 1) {
  const payload = Buffer.from(text)
  let header
  if (payload.length < 126) header = Buffer.from([0x80 | opcode, payload.length])
  else if (payload.length < 65536) { header = Buffer.alloc(4); header[0] = 0x80 | opcode; header[1] = 126; header.writeUInt16BE(payload.length, 2) }
  else { header = Buffer.alloc(10); header[0] = 0x80 | opcode; header[1] = 127; header.writeBigUInt64BE(BigInt(payload.length), 2) }
  return Buffer.concat([header, payload])
}

class Peer extends EventEmitter {
  constructor(socket) {
    super()
    this.socket = socket
    this.buf = Buffer.alloc(0)
    this.closed = false
    socket.on('data', d => { this.buf = Buffer.concat([this.buf, d]); this.parse() })
    socket.on('close', () => { this.closed = true; this.emit('close') })
    socket.on('error', () => {})
  }

  parse() {
    for (;;) {
      if (this.buf.length < 2) return
      const b0 = this.buf[0], b1 = this.buf[1]
      const opcode = b0 & 0x0f
      let len = b1 & 0x7f, off = 2
      if (len === 126) { if (this.buf.length < 4) return; len = this.buf.readUInt16BE(2); off = 4 }
      else if (len === 127) { if (this.buf.length < 10) return; len = Number(this.buf.readBigUInt64BE(2)); off = 10 }
      const masked = (b1 & 0x80) !== 0
      const need = off + (masked ? 4 : 0) + len
      if (this.buf.length < need) return
      let payload = this.buf.subarray(off + (masked ? 4 : 0), need)
      if (masked) {
        const mask = this.buf.subarray(off, off + 4)
        payload = Buffer.from(payload.map((x, i) => x ^ mask[i % 4]))
      }
      this.buf = this.buf.subarray(need)
      if (opcode === 1) this.emit('text', payload.toString('utf8'))
      else if (opcode === 8) { this.close(1000); return }
      else if (opcode === 9) this.socket.write(encodeFrame(payload.toString(), 10))
    }
  }

  send(obj) {
    if (!this.closed) this.socket.write(encodeFrame(JSON.stringify(obj)))
  }

  close(code = 1000) {
    if (this.closed) return
    const b = Buffer.alloc(2); b.writeUInt16BE(code)
    try { this.socket.write(Buffer.concat([Buffer.from([0x88, 2]), b])) } catch {}
    this.socket.end()
    this.closed = true
  }
}

export class MockWecom extends EventEmitter {
  constructor({ botId = 'bot-test', secret = 'secret-test' } = {}) {
    super()
    this.botId = botId
    this.secret = secret
    this.frames = []           // 客户端发来的所有帧
    this.peers = []
    this.silentPing = false
    this.failNext = new Map()  // cmd → errcode
    this.uploads = new Map()
    this.subscribes = 0
    this.server = createServer((_, res) => { res.writeHead(404); res.end() })
    this.server.on('upgrade', (req, socket) => {
      const key = req.headers['sec-websocket-key']
      const accept = createHash('sha1').update(key + GUID).digest('base64')
      socket.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${accept}\r\n\r\n`)
      const peer = new Peer(socket)
      this.peers.push(peer)
      peer.on('text', t => this.onFrame(peer, JSON.parse(t)))
      peer.on('close', () => this.emit('peer-closed', peer))
      this.emit('connection', peer)
    })
  }

  async listen(port = 0) {
    await new Promise(r => this.server.listen(port, '127.0.0.1', r))
    this.url = `ws://127.0.0.1:${this.server.address().port}`
    return this.url
  }

  async close() {
    for (const p of this.peers) p.close()
    await new Promise(r => this.server.close(r))
  }

  get live() {
    return this.peers.filter(p => !p.closed && p.authed)
  }

  ack(peer, frame, extra = {}) {
    peer.send({ headers: { req_id: frame.headers.req_id }, errcode: 0, errmsg: 'ok', ...extra })
  }

  onFrame(peer, frame) {
    this.frames.push(frame)
    this.emit('frame', frame)
    const cmd = frame.cmd
    const fail = this.failNext.get(cmd)
    if (fail !== undefined && cmd !== 'aibot_subscribe') {
      this.failNext.delete(cmd)
      peer.send({ headers: { req_id: frame.headers.req_id }, errcode: fail, errmsg: 'injected error' })
      return
    }
    switch (cmd) {
      case 'aibot_subscribe': {
        this.subscribes++
        const ok = frame.body?.bot_id === this.botId && frame.body?.secret === this.secret
        if (ok) {
          // 官方行为：新连接建立后，旧连接收到 disconnected_event 并被断开
          for (const other of this.live) this.kickPeer(other)
          peer.authed = true
          this.ack(peer, frame)
          this.emit('subscribed', peer)
        } else {
          peer.send({ headers: { req_id: frame.headers.req_id }, errcode: 40058, errmsg: 'invalid bot_id or secret' })
          setTimeout(() => peer.close(1000), 10)
        }
        return
      }
      case 'ping':
        if (!this.silentPing) this.ack(peer, frame)
        return
      case 'aibot_upload_media_init': {
        const id = 'up_' + randomBytes(4).toString('hex')
        this.uploads.set(id, { init: frame.body, chunks: [] })
        this.ack(peer, frame, { body: { upload_id: id } })
        return
      }
      case 'aibot_upload_media_chunk':
        this.uploads.get(frame.body.upload_id)?.chunks.push(frame.body.chunk_index)
        this.ack(peer, frame)
        return
      case 'aibot_upload_media_finish':
        this.ack(peer, frame, { body: { type: this.uploads.get(frame.body.upload_id)?.init?.type, media_id: 'media_' + frame.body.upload_id, created_at: '1700000000' } })
        return
      default:
        if (!peer.authed) return
        this.ack(peer, frame)
    }
  }

  kickPeer(peer) {
    peer.send({ cmd: 'aibot_event_callback', headers: { req_id: 'evt_' + Date.now() }, body: { msgid: 'm', msgtype: 'event', event: { eventtype: 'disconnected_event' } } })
    setTimeout(() => peer.close(1000), 20)
  }

  /** 推一条文本消息回调；group 时带 chatid。返回 req_id。 */
  pushText({ text, userid = 'zhangsan', group = false, chatid = 'wrGROUP1', msgid } = {}) {
    const reqId = 'cb_' + randomBytes(4).toString('hex')
    const body = {
      msgid: msgid ?? 'msg_' + randomBytes(4).toString('hex'), aibotid: this.botId, chattype: group ? 'group' : 'single',
      from: { userid }, msgtype: 'text', text: { content: text }, create_time: Math.floor(Date.now() / 1000),
      ...(group ? { chatid } : {}),
    }
    for (const p of this.live) p.send({ cmd: 'aibot_msg_callback', headers: { req_id: reqId }, body })
    return reqId
  }

  /** 等到满足条件的帧出现。 */
  waitFrame(pred, timeoutMs = 3000) {
    const hit = this.frames.find(pred)
    if (hit) return Promise.resolve(hit)
    return new Promise((resolve, reject) => {
      const t = setTimeout(() => { this.off('frame', on); reject(new Error('waitFrame timeout')) }, timeoutMs)
      const on = f => { if (pred(f)) { clearTimeout(t); this.off('frame', on); resolve(f) } }
      this.on('frame', on)
    })
  }
}
