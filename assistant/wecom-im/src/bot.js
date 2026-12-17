/**
 * 企业微信智能机器人的 Satori 适配器（dsh IM 用的 im-core `Adapter` 子类），bot id = `wecom:<BotID>`。
 *
 * 入站：长连接收到 aibot_msg_callback → 白名单判断 → 未放行的回一句提示；放行的先回一条“正在查询…”流式消息占位，
 *       再把消息作为 `message` 会话交给 dsh IM 宿主（IM 宿主按机器人设置的 Agent 分派）。
 * 出站：Agent 用 im_reply / im_send 作答 → 本适配器的 sendPayload：
 *       1) 有这条消息的占位流式消息且未超时（<9 分钟；官方限制 10 分钟内结束）→ 用 finish=true 把占位替换成答案；
 *       2) 否则在收到消息 24 小时内 → aibot_respond_msg 回复 markdown；
 *       3) 否则 → aibot_send_msg 主动发到该会话（要求对方先给机器人发过消息）。
 *       文件/图片：先 aibot_upload_media_* 分片上传拿 media_id（3 天有效），再按同样的路由发 file/image 消息。
 */
import { createHash } from 'node:crypto'
import { Adapter, PlatformError, Status, h } from '@deepseek-ai/cordis-plugin-im-core'
import { AccessList } from './access.js'
import { Cmd, newReqId, WecomConnection, WecomError } from './connection.js'
import { decodeMessage, parseChatId, readReferrer, referrerOf } from './decode.js'
import { createMarkdownMode } from './mode.js'

export const STREAM_MAX_MS = 9 * 60_000            // 官方：流式消息首次发送后 10 分钟内必须结束
export const REPLY_WINDOW_MS = 23.5 * 3600_000      // 官方：收到回调后 24 小时内可回复
const CHUNK = 512 * 1024
const MEDIA_LIMITS = { image: 10 << 20, video: 10 << 20, voice: 2 << 20, file: 20 << 20 }

/** 当前进程里在跑的适配器（platform.check 用它报告状态，而不另开连接——另开连接会把正在用的连接踢掉）。 */
export const running = new Map()

export class WecomBot extends Adapter {
  /**
   * @param {import('@deepseek-ai/cordis').Context} ctx
   * @param {{ botId: string, secret: string, url?: string, botName?: string, accessFile?: string,
   *           thinkingText?: string, timeoutText?: string, mergedText?: string, denyText?: string, logLevel?: string,
   *           heartbeatMs?: number, ackTimeoutMs?: number, backoffBaseMs?: number, WebSocketImpl?: any }} config
   */
  constructor(ctx, config) {
    super(ctx, config, { id: `wecom:${config.botId}`, platform: 'wecom', adapter: 'wecom' })
    this.modeOrder = ['markdown']
    this._modes = undefined
    this.selfId = config.botId
    this.user = { id: config.botId, name: config.botName || '企业微信智能机器人', isBot: true }
    const log = ctx.logger ? ctx.logger('wecom') : console
    this.log = log
    this.access = new AccessList(config.accessFile ?? '/srv/cruise-monitor/assistant-access.json', log)
    /** reqId → { streamId, chatId, startedAt, closed, timer } */
    this.placeholders = new Map()
    /** userId → 上次提示时间（未开通权限的提示，10 分钟最多一次） */
    this.denied = new Map()
    this.conn = new WecomConnection({
      botId: config.botId, secret: config.secret, url: config.url,
      heartbeatMs: config.heartbeatMs, ackTimeoutMs: config.ackTimeoutMs, backoffBaseMs: config.backoffBaseMs,
      WebSocketImpl: config.WebSocketImpl, logger: log,
    })
    this.conn.on('online', () => { this.online(); this.log.info?.('wecom %s online', config.botId) })
    this.conn.on('state', (state, error) => {
      if (state === 'backoff') this.status = Status.RECONNECT
      if (state === 'auth-failed' || state === 'kicked') this.offline(error)
    })
    this.conn.on('message', frame => { void this.onMessage(frame).catch(e => this.log.warn?.('wecom: inbound failed: %s', e?.stack ?? e)) })
    this.conn.on('event', frame => this.onEvent(frame))
    running.set(config.botId, this)
  }

  get modes() {
    return (this._modes ??= { markdown: createMarkdownMode() })
  }

  // ------------------------------------------------------------------ 生命周期
  async connect() {
    this.conn.start()
  }

  async disconnect() {
    for (const p of this.placeholders.values()) clearTimeout(p.timer)
    this.placeholders.clear()
    await this.conn.stop()
  }

  dispose() {
    if (running.get(this.config.botId) === this) running.delete(this.config.botId)
    void this.conn.stop()
    return super.dispose()
  }

  /** platform.check 用：当前连接状态。 */
  health() {
    return { state: this.conn.state, error: this.conn.lastError?.message }
  }

  // ------------------------------------------------------------------ 入站
  async onMessage(frame) {
    const now = this.now()
    const msg = decodeMessage(frame, { botName: this.config.botName, now })
    if (!msg) return
    if (!this.access.admits(msg)) {
      const last = this.denied.get(msg.userId) ?? 0
      this.log.info?.('wecom: not admitted user=%s chat=%s', msg.userId, msg.chat.id)
      if (now - last > 10 * 60_000) {
        this.denied.set(msg.userId, now)
        let text = (this.config.denyText || '你暂未开通「舆情助手」。请把下面这串编号发给管理员开通：\n\n`{userid}`')
          .replaceAll('{userid}', msg.userId).replaceAll('{chatid}', msg.chat.raw)
        if (msg.chat.type === 'group' && !text.includes(msg.chat.raw)) text += `\n\n（如需整个群开通，群编号：\`${msg.chat.raw}\`）`
        await this.respond(msg.reqId, { msgtype: 'markdown', markdown: { content: text } }).catch(e => this.log.warn?.('wecom: deny reply failed: %s', e.message))
      }
      return
    }
    if (!msg.text && !msg.attachments.length) return
    // 占位：先让用户看到机器人在处理
    if (this.config.thinkingText) await this.openPlaceholder(msg).catch(e => this.log.warn?.('wecom: placeholder failed: %s', e.message))
    const children = []
    if (msg.text) children.push(h.text(msg.text))
    for (const a of msg.attachments) children.push(h.text(`${msg.text ? ' ' : ''}${a.label}`))
    const message = {
      id: msg.msgid,
      chat: { id: msg.chat.id, type: msg.chat.type },
      sender: { id: msg.userId },
      content: h('message', {}, children),
      mentions: { self: true, all: false, users: [] },     // 群里只有 @机器人 的消息才会推过来
      time: msg.time,
      referrer: referrerOf(msg, now),
      raw: frame.body,
    }
    if (msg.quote) message.content = h('message', {}, [h.text(`（引用：${msg.quote.slice(0, 200)}）\n`), ...children])
    await this.receive(this.session({ type: 'message', id: msg.msgid, timestamp: msg.time, message, referrer: message.referrer }))
  }

  onEvent(frame) {
    const type = frame.body?.event?.eventtype
    this.log.debug?.('wecom: event %s', type)
    if (type === 'enter_chat' && this.config.welcomeText) {
      void this.conn.request(Cmd.RESPOND_WELCOME, { msgtype: 'text', text: { content: this.config.welcomeText } }, { reqId: frame.headers?.req_id })
        .catch(e => this.log.debug?.('wecom: welcome failed: %s', e.message))
    }
  }

  async openPlaceholder(msg) {
    const streamId = newReqId('stream')
    const entry = { streamId, chatId: msg.chat.id, startedAt: this.now(), closed: false, timer: undefined }
    this.placeholders.set(msg.reqId, entry)
    entry.timer = setTimeout(() => {
      void this.closePlaceholder(msg.reqId, this.config.timeoutText || '⌛ 这个问题处理得比较久，结果出来后会单独发给你。')
    }, STREAM_MAX_MS)
    entry.timer.unref?.()
    await this.respond(msg.reqId, { msgtype: 'stream', stream: { id: streamId, finish: false, content: this.config.thinkingText } })
  }

  async closePlaceholder(reqId, content) {
    const p = this.placeholders.get(reqId)
    if (!p || p.closed) return
    p.closed = true
    clearTimeout(p.timer)
    this.placeholders.delete(reqId)
    await this.respond(reqId, { msgtype: 'stream', stream: { id: p.streamId, finish: true, content } })
      .catch(e => this.log.debug?.('wecom: close placeholder failed: %s', e.message))
  }

  respond(reqId, body) {
    return this.conn.request(Cmd.RESPOND, body, { reqId })
  }

  // ------------------------------------------------------------------ 出站（im-core Adapter 契约）
  resourceScope() {
    return this.config.botId
  }

  async upload(ref, _scope, pctx) {
    const fetched = await pctx.fetch(ref.src, pctx.signal)
    const data = Buffer.from(fetched.data)
    const name = ref.meta?.name || fetched.name || `${ref.kind}-${Date.now()}`
    const mime = fetched.mime || ''
    let type = 'file'
    if (ref.kind === 'image' && /png|jpe?g|gif/i.test(mime + name) && data.length <= MEDIA_LIMITS.image) type = 'image'
    else if (ref.kind === 'video' && /mp4/i.test(mime + name) && data.length <= MEDIA_LIMITS.video) type = 'video'
    else if (ref.kind === 'audio' && /amr/i.test(mime + name) && data.length <= MEDIA_LIMITS.voice) type = 'voice'
    const id = await this.uploadMedia(data, type, name)
    return { key: id, expiresAt: this.now() + 3 * 24 * 3600_000 - 3600_000, extra: { type } }
  }

  /** 三步分片上传（官方文档 101463）：init → chunk × N（≤512KB/片，≤100 片）→ finish，返回 media_id。 */
  async uploadMedia(data, type, filename) {
    if (data.length < 5) throw new PlatformError('invalid', 'wecom: file smaller than 5 bytes')
    if (data.length > MEDIA_LIMITS[type]) throw new PlatformError('limit', `wecom: ${type} over ${MEDIA_LIMITS[type]} bytes`)
    const total = Math.ceil(data.length / CHUNK)
    const md5 = createHash('md5').update(data).digest('hex')
    const init = await this.conn.request(Cmd.UPLOAD_INIT, { type, filename: String(filename).slice(0, 120), total_size: data.length, total_chunks: total, md5 })
    const uploadId = init.body?.upload_id
    if (!uploadId) throw new PlatformError('fatal', 'wecom: upload init returned no upload_id')
    for (let i = 0; i < total; i++) {
      const chunk = data.subarray(i * CHUNK, Math.min((i + 1) * CHUNK, data.length))
      let lastErr
      for (let attempt = 0; attempt < 3; attempt++) {
        try {
          await this.conn.request(Cmd.UPLOAD_CHUNK, { upload_id: uploadId, chunk_index: i, base64_data: chunk.toString('base64') }, { timeoutMs: 30_000 })
          lastErr = undefined
          break
        } catch (e) { lastErr = e }
      }
      if (lastErr) throw lastErr
    }
    const fin = await this.conn.request(Cmd.UPLOAD_FINISH, { upload_id: uploadId }, { timeoutMs: 30_000 })
    const mediaId = fin.body?.media_id
    if (!mediaId) throw new PlatformError('fatal', 'wecom: upload finish returned no media_id')
    return mediaId
  }

  idempotentSend() {
    return false
  }

  /**
   * 发一条已序列化的消息（markdown 或媒体），按“占位流 → 被动回复 → 主动发送”路由。
   * @returns {Promise<import('@deepseek-ai/cordis-plugin-im-core').SentPart>}
   */
  async sendPayload(payload, target) {
    const now = this.now()
    const ref = readReferrer(target.referrer)
    const body = payload.type === 'markdown'
      ? { msgtype: 'markdown', markdown: { content: payload.content } }
      : { msgtype: payload.mediaType, [payload.mediaType]: { media_id: payload.mediaId } }
    // 1) 占位流式消息：答案直接替换“正在查询…”
    if (payload.type === 'markdown') {
      const placeholder = this.pickPlaceholder(ref, target.chat.id, now)
      if (placeholder) {
        const [reqId, p] = placeholder
        p.closed = true
        clearTimeout(p.timer)
        this.placeholders.delete(reqId)
        await this.respond(reqId, { msgtype: 'stream', stream: { id: p.streamId, finish: true, content: payload.content } })
        // 同一会话里其他还在“查询中”的占位：答案已经合并给出，收掉它们
        for (const [rid, other] of [...this.placeholders]) {
          if (other.chatId === target.chat.id) void this.closePlaceholder(rid, this.config.mergedText || '✅ 已合并回复，见本会话最新消息。')
        }
        return { id: p.streamId, kind: 'stream', time: now }
      }
    }
    // 2) 被动回复（24 小时内）
    if (ref && now - ref.receivedAt < REPLY_WINDOW_MS) {
      const ack = await this.respond(ref.reqId, body)
      return { id: ack?.body?.msgid ?? newReqId('reply'), kind: 'reply', time: now }
    }
    // 3) 主动发送
    const { chatid, chat_type } = parseChatId(target.chat.id)
    const ack = await this.conn.request(Cmd.SEND, { chatid, chat_type, ...body })
    return { id: ack?.body?.msgid ?? newReqId('send'), kind: 'send', time: now }
  }

  pickPlaceholder(ref, chatId, now) {
    if (ref) {
      const p = this.placeholders.get(ref.reqId)
      if (p && !p.closed && now - p.startedAt < STREAM_MAX_MS) return [ref.reqId, p]
    }
    // 没带 referrer（或引用的是更早的消息）：用这个会话里最新的占位
    let best
    for (const entry of this.placeholders) {
      const p = entry[1]
      if (p.chatId === chatId && !p.closed && now - p.startedAt < STREAM_MAX_MS && (!best || p.startedAt > best[1].startedAt)) best = entry
    }
    return best
  }

  classify(error) {
    if (error instanceof PlatformError) return error
    if (error instanceof WecomError) {
      if (error.kind === 'timeout' || error.kind === 'closed') return new PlatformError('retryable', error.message, { cause: error })
      if (error.kind === 'offline') return new PlatformError('retryable', error.message, { cause: error, published: 'no' })
      const code = Number(error.code)
      // 45009/45033 等频率类错误码；官方限制：每会话 30 条/分钟、1000 条/小时
      if ([45009, 45033, 45035, 45047, 850001].includes(code)) return new PlatformError('rate-limit', error.message, { code, retryAfterMs: 10_000, published: 'no', cause: error })
      if ([40014, 42001, 40001, 40058, 40096, 600001].includes(code)) return new PlatformError('permission', error.message, { code, published: 'no', cause: error })
      return new PlatformError('invalid', error.message, { code, published: 'no', cause: error })
    }
    return new PlatformError('retryable', error?.message ?? String(error), { cause: error })
  }
}
