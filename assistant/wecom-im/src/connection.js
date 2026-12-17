/**
 * 企业微信「智能机器人」长连接客户端（无第三方依赖，用 Node 自带的 WebSocket）。
 *
 * 协议（官方文档 https://developer.work.weixin.qq.com/document/path/101463 ，与官方 SDK @wecom/aibot-node-sdk 1.0.7 一致）：
 *   连接   wss://openws.work.weixin.qq.com
 *   订阅   {"cmd":"aibot_subscribe","headers":{"req_id":R},"body":{"bot_id":B,"secret":S}}  → {"headers":{"req_id":R},"errcode":0,"errmsg":"ok"}
 *   心跳   {"cmd":"ping","headers":{"req_id":R}}（建议 30s 一次）                          → 同样的 errcode 回执
 *   回调   {"cmd":"aibot_msg_callback"|"aibot_event_callback","headers":{"req_id":R},"body":{...}}
 *   回复   {"cmd":"aibot_respond_msg","headers":{"req_id":<回调的 R>},"body":{...}}         → 回执 req_id 相同
 *   主动   {"cmd":"aibot_send_msg","headers":{"req_id":R},"body":{"chatid":..,"chat_type":1|2,"msgtype":..}}
 *   上传   aibot_upload_media_init → aibot_upload_media_chunk × N → aibot_upload_media_finish（回执 body 带 upload_id / media_id）
 *   被踢   同一机器人同一时间只能有一条长连接；新连接建立后旧连接收到 aibot_event_callback（eventtype=disconnected_event）后被关闭。
 *
 * 行为约定：
 *   - 同一 req_id 的回复串行发送（等上一条回执再发下一条），与官方 SDK 一致，流式消息不会乱序。
 *   - 断线后指数退避重连（1s→…→60s）；订阅失败连续 maxAuthFailures 次后停在 auth-failed，不再刷订阅接口（官方说明订阅有频率保护）。
 *   - 被踢（disconnected_event）后停在 kicked，默认不自动抢回连接，避免两个进程互相踢。
 */
import { EventEmitter } from 'node:events'
import { randomBytes } from 'node:crypto'

export const DEFAULT_WS_URL = 'wss://openws.work.weixin.qq.com'

export const Cmd = Object.freeze({
  SUBSCRIBE: 'aibot_subscribe',
  PING: 'ping',
  RESPOND: 'aibot_respond_msg',
  RESPOND_WELCOME: 'aibot_respond_welcome_msg',
  RESPOND_UPDATE: 'aibot_respond_update_msg',
  SEND: 'aibot_send_msg',
  UPLOAD_INIT: 'aibot_upload_media_init',
  UPLOAD_CHUNK: 'aibot_upload_media_chunk',
  UPLOAD_FINISH: 'aibot_upload_media_finish',
  MSG_CALLBACK: 'aibot_msg_callback',
  EVENT_CALLBACK: 'aibot_event_callback',
})

/** `<prefix>_<毫秒>_<8位随机hex>`，与官方 SDK 的 generateReqId 同形。 */
export function newReqId(prefix = 'req') {
  return `${prefix}_${Date.now()}_${randomBytes(4).toString('hex')}`
}

/** 企业微信回执里 errcode≠0，或连接问题导致请求没有得到回执。 */
export class WecomError extends Error {
  /**
   * @param {string} message
   * @param {{ code?: number|string, kind?: 'platform'|'timeout'|'closed'|'offline', frame?: unknown }} [init]
   */
  constructor(message, init = {}) {
    super(message)
    this.name = 'WecomError'
    this.code = init.code
    this.kind = init.kind ?? 'platform'
    this.frame = init.frame
  }
}

const noopLogger = { debug() {}, info() {}, warn() {}, error() {} }

/**
 * @typedef {object} ConnectionOptions
 * @property {string} botId
 * @property {string} secret
 * @property {string} [url]
 * @property {number} [heartbeatMs]        心跳间隔，默认 30000
 * @property {number} [ackTimeoutMs]       单个请求等回执的时间，默认 10000
 * @property {number} [backoffBaseMs]      重连起始间隔，默认 1000
 * @property {number} [backoffMaxMs]       重连最大间隔，默认 60000
 * @property {number} [maxAuthFailures]    订阅连续失败多少次后放弃，默认 5
 * @property {number} [kickedRetryMs]      被踢后多久重试；0=不重试（默认）
 * @property {typeof WebSocket} [WebSocketImpl]
 * @property {{debug:Function,info:Function,warn:Function,error:Function}} [logger]
 */

export class WecomConnection extends EventEmitter {
  /** @param {ConnectionOptions} options */
  constructor(options) {
    super()
    if (!options?.botId || !options?.secret) throw new Error('wecom: botId and secret are required')
    this.botId = options.botId
    this.secret = options.secret
    this.url = options.url || DEFAULT_WS_URL
    this.heartbeatMs = options.heartbeatMs ?? 30_000
    this.ackTimeoutMs = options.ackTimeoutMs ?? 10_000
    this.backoffBaseMs = options.backoffBaseMs ?? 1_000
    this.backoffMaxMs = options.backoffMaxMs ?? 60_000
    this.maxAuthFailures = options.maxAuthFailures ?? 5
    this.kickedRetryMs = options.kickedRetryMs ?? 0
    this.WebSocketImpl = options.WebSocketImpl ?? globalThis.WebSocket
    this.logger = options.logger ?? noopLogger
    /** @type {'idle'|'connecting'|'authenticating'|'online'|'backoff'|'kicked'|'auth-failed'|'stopped'} */
    this.state = 'idle'
    /** @type {Error|undefined} */
    this.lastError = undefined
    this.socket = undefined
    this.attempt = 0
    this.authFailures = 0
    this.missedPongs = 0
    this.pending = new Map()      // req_id → { resolve, reject, timer }
    this.queues = new Map()       // req_id → Promise 链（同一 req_id 串行）
    this.timers = new Set()
    this.heartbeat = undefined
    this.subscribeReqId = undefined
    this.stopped = true
    this.onlineWaiters = []
  }

  get online() {
    return this.state === 'online'
  }

  /** 开始连接（立即返回；用 waitOnline() 等认证完成）。 */
  start() {
    if (!this.stopped) return
    this.stopped = false
    this.attempt = 0
    this.authFailures = 0
    this.connect()
  }

  /** 关闭连接、取消重连，所有等待中的请求以 closed 失败。 */
  async stop() {
    this.stopped = true
    this.setState('stopped')
    for (const t of this.timers) clearTimeout(t)
    this.timers.clear()
    this.stopHeartbeat()
    const s = this.socket
    this.socket = undefined
    if (s) try { s.close(1000, 'stopped') } catch {}
    this.failPending(new WecomError('wecom: connection stopped', { kind: 'closed' }))
    for (const w of this.onlineWaiters.splice(0)) w.reject(new WecomError('wecom: connection stopped', { kind: 'closed' }))
  }

  /** 等到认证成功；超时或进入 auth-failed/kicked/stopped 时失败。 */
  waitOnline(timeoutMs = 15_000) {
    if (this.online) return Promise.resolve()
    if (['auth-failed', 'kicked', 'stopped'].includes(this.state)) {
      return Promise.reject(this.lastError ?? new WecomError(`wecom: connection is ${this.state}`, { kind: 'offline' }))
    }
    return new Promise((resolve, reject) => {
      const waiter = { resolve, reject }
      const timer = setTimeout(() => {
        this.timers.delete(timer)
        this.onlineWaiters = this.onlineWaiters.filter(w => w !== waiter)
        reject(this.lastError ?? new WecomError('wecom: not connected', { kind: 'offline' }))
      }, timeoutMs)
      this.timers.add(timer)
      waiter.resolve = () => { clearTimeout(timer); this.timers.delete(timer); resolve() }
      waiter.reject = (e) => { clearTimeout(timer); this.timers.delete(timer); reject(e) }
      this.onlineWaiters.push(waiter)
    })
  }

  /**
   * 发一帧并等回执。同一 req_id 的请求串行。
   * @param {string} cmd
   * @param {object|undefined} body
   * @param {{ reqId?: string, timeoutMs?: number, waitOnlineMs?: number }} [opts]
   * @returns {Promise<any>} 回执帧（errcode==0）
   */
  request(cmd, body, opts = {}) {
    const reqId = opts.reqId ?? newReqId(cmd)
    const prev = this.queues.get(reqId) ?? Promise.resolve()
    const run = prev.catch(() => {}).then(() => this.requestNow(cmd, body, reqId, opts))
    const tail = run.catch(() => {})
    this.queues.set(reqId, tail)
    void tail.then(() => { if (this.queues.get(reqId) === tail) this.queues.delete(reqId) })
    return run
  }

  async requestNow(cmd, body, reqId, opts) {
    if (!this.online) await this.waitOnline(opts.waitOnlineMs ?? 10_000)
    return await new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(reqId)
        reject(new WecomError(`wecom: ${cmd} got no ack within ${opts.timeoutMs ?? this.ackTimeoutMs}ms`, { kind: 'timeout' }))
      }, opts.timeoutMs ?? this.ackTimeoutMs)
      this.pending.set(reqId, { resolve, reject, timer, cmd })
      try {
        this.sendFrame({ cmd, headers: { req_id: reqId }, ...(body === undefined ? {} : { body }) })
      } catch (error) {
        clearTimeout(timer)
        this.pending.delete(reqId)
        reject(new WecomError(`wecom: send failed: ${error?.message ?? error}`, { kind: 'closed' }))
      }
    })
  }

  // ---------------------------------------------------------------- internals
  setState(state, error) {
    if (error) this.lastError = error
    if (this.state === state) return
    this.state = state
    this.emit('state', state, error)
  }

  sendFrame(frame) {
    const s = this.socket
    if (!s || s.readyState !== 1) throw new Error('socket not open')
    s.send(JSON.stringify(frame))
  }

  later(ms, fn) {
    const t = setTimeout(() => { this.timers.delete(t); fn() }, ms)
    this.timers.add(t)
    return t
  }

  connect() {
    if (this.stopped) return
    this.setState('connecting')
    let socket
    try {
      socket = new this.WebSocketImpl(this.url)
    } catch (error) {
      this.scheduleReconnect(error instanceof Error ? error : new Error(String(error)))
      return
    }
    this.socket = socket
    let closed = false
    const onClose = (reason) => {
      if (closed) return
      closed = true
      if (this.socket === socket) this.socket = undefined
      this.stopHeartbeat()
      this.failPending(new WecomError(`wecom: connection closed (${reason})`, { kind: 'closed' }))
      if (this.stopped) return
      if (this.state === 'kicked') {
        this.emit('offline', this.lastError)
        if (this.kickedRetryMs > 0) this.later(this.kickedRetryMs, () => { this.attempt = 0; this.connect() })
        return
      }
      if (this.state === 'auth-failed') {
        this.emit('offline', this.lastError)
        return
      }
      const wasOnline = this.state === 'online'
      const error = new WecomError(`wecom: connection closed (${reason})`, { kind: 'closed' })
      if (wasOnline) this.emit('offline', error)
      this.scheduleReconnect(error)
    }
    socket.addEventListener('open', () => {
      if (this.stopped || this.socket !== socket) { try { socket.close(1000) } catch {} ; return }
      this.setState('authenticating')
      this.subscribeReqId = newReqId(Cmd.SUBSCRIBE)
      try {
        this.sendFrame({ cmd: Cmd.SUBSCRIBE, headers: { req_id: this.subscribeReqId }, body: { bot_id: this.botId, secret: this.secret } })
      } catch (error) {
        this.logger.warn('wecom: subscribe send failed: %s', error?.message)
      }
      // 订阅迟迟没有回执：当作连接坏了
      const t = this.later(this.ackTimeoutMs, () => {
        if (this.socket === socket && this.state === 'authenticating') this.forceClose(socket, 'subscribe timeout')
      })
      this.once('state', () => { clearTimeout(t); this.timers.delete(t) })
    })
    socket.addEventListener('message', (event) => {
      if (this.socket !== socket) return
      this.onData(socket, event.data)
    })
    socket.addEventListener('close', (event) => onClose(`code ${event?.code ?? '?'}`))
    socket.addEventListener('error', (event) => {
      this.logger.debug('wecom: socket error %s', event?.message ?? '')
      // undici 在出错后会再发 close；个别情况下不发，这里兜底
      this.later(1_000, () => { if (this.socket === socket && socket.readyState !== 1) onClose('error') })
    })
  }

  forceClose(socket, reason) {
    try { socket.close(4000, reason) } catch {}
    // 不等对端的 close 握手：立即按断线处理
    socket.dispatchEvent?.(Object.assign(new Event('close'), { code: 4000 }))
  }

  onData(socket, data) {
    let frame
    try {
      frame = JSON.parse(typeof data === 'string' ? data : Buffer.from(data).toString('utf8'))
    } catch {
      this.logger.warn('wecom: non-JSON frame ignored')
      return
    }
    const cmd = frame.cmd || ''
    const reqId = frame.headers?.req_id || ''
    if (cmd === Cmd.MSG_CALLBACK) {
      this.emit('message', frame)
      return
    }
    if (cmd === Cmd.EVENT_CALLBACK) {
      if (frame.body?.event?.eventtype === 'disconnected_event') {
        const error = new WecomError('wecom: another connection took over this bot (disconnected_event)', { kind: 'offline', code: 'kicked' })
        this.logger.warn(error.message)
        this.setState('kicked', error)
        this.emit('kicked', frame)
        return
      }
      this.emit('event', frame)
      return
    }
    if (cmd) {
      this.logger.debug('wecom: unhandled cmd %s', cmd)
      return
    }
    // 无 cmd：订阅/心跳/请求的回执
    if (reqId && reqId === this.subscribeReqId) {
      if (frame.errcode === 0) {
        this.authFailures = 0
        this.attempt = 0
        this.lastError = undefined
        this.setState('online')
        this.startHeartbeat(socket)
        for (const w of this.onlineWaiters.splice(0)) w.resolve()
        this.emit('online')
      } else {
        this.authFailures++
        const error = new WecomError(`wecom: subscribe failed: ${frame.errmsg ?? ''} (errcode ${frame.errcode})`, { code: frame.errcode, frame })
        this.logger.error(error.message)
        if (this.authFailures >= this.maxAuthFailures) {
          this.setState('auth-failed', error)
          for (const w of this.onlineWaiters.splice(0)) w.reject(error)
        } else {
          this.lastError = error
        }
        this.forceClose(socket, 'subscribe failed')
      }
      return
    }
    if (reqId.startsWith(`${Cmd.PING}_`)) {
      this.missedPongs = 0
      return
    }
    const p = this.pending.get(reqId)
    if (!p) {
      this.logger.debug('wecom: ack for unknown req_id %s', reqId)
      return
    }
    clearTimeout(p.timer)
    this.pending.delete(reqId)
    if (frame.errcode === 0 || frame.errcode === undefined) p.resolve(frame)
    else p.reject(new WecomError(`wecom: ${p.cmd} failed: ${frame.errmsg ?? ''} (errcode ${frame.errcode})`, { code: frame.errcode, frame }))
  }

  startHeartbeat(socket) {
    this.stopHeartbeat()
    this.missedPongs = 0
    this.heartbeat = setInterval(() => {
      if (this.socket !== socket) return this.stopHeartbeat()
      if (this.missedPongs >= 2) {
        this.logger.warn('wecom: 2 heartbeats without ack, reconnecting')
        this.stopHeartbeat()
        this.forceClose(socket, 'heartbeat timeout')
        return
      }
      this.missedPongs++
      try { this.sendFrame({ cmd: Cmd.PING, headers: { req_id: newReqId(Cmd.PING) } }) } catch {}
    }, this.heartbeatMs)
    this.heartbeat.unref?.()
  }

  stopHeartbeat() {
    if (this.heartbeat) clearInterval(this.heartbeat)
    this.heartbeat = undefined
  }

  failPending(error) {
    for (const [id, p] of this.pending) {
      clearTimeout(p.timer)
      p.reject(error)
      this.pending.delete(id)
    }
  }

  scheduleReconnect(error) {
    if (this.stopped || this.state === 'auth-failed' || this.state === 'kicked') return
    const delay = Math.min(this.backoffMaxMs, this.backoffBaseMs * 2 ** Math.min(this.attempt, 16))
    this.attempt++
    this.setState('backoff', error)
    this.logger.warn('wecom: reconnect in %dms (%s)', delay, error?.message ?? '')
    this.later(delay, () => this.connect())
  }
}
