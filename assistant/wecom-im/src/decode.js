/**
 * 入站帧 → 与平台无关的普通对象（不依赖 im-core，便于单测）。
 *
 * aibot_msg_callback body 字段（文档 101463 / 100719）：msgid, aibotid, chatid（仅群聊）, chattype single|group,
 * from.userid, create_time?, msgtype text|image|mixed|voice|file|video, text.content, mixed.msg_item[], voice.content,
 * image.url/aeskey, file.url/aeskey, quote?。群聊只有 @ 机器人的消息才会推送，content 里带着 “@机器人名”。
 *
 * from.userid：机器人创建者是企业超级管理员时为明文 userid，否则是加密的 open_userid（文档 101521）。
 */

/** 会话 id：群聊 `group:<chatid>`，单聊 `user:<userid>`（与 QQ 适配器同样自描述，发消息时不用再猜 chat_type）。 */
export function chatRefOf(body) {
  if (body?.chattype === 'group' && body.chatid) return { id: `group:${body.chatid}`, type: 'group', raw: body.chatid }
  const userid = body?.from?.userid
  if (!userid) return undefined
  return { id: `user:${userid}`, type: 'direct', raw: userid }
}

/** `group:xxx` / `user:xxx` → aibot_send_msg 的 chatid 与 chat_type（1 单聊 / 2 群聊）。 */
export function parseChatId(id) {
  const m = /^(group|user):(.+)$/.exec(String(id ?? ''))
  if (!m) return { chatid: String(id ?? ''), chat_type: 0 }
  return { chatid: m[2], chat_type: m[1] === 'group' ? 2 : 1 }
}

/** 去掉群聊里 @机器人 的那一段。有机器人名时只去掉它，没有时去掉开头的一个 @xxx。 */
export function stripMention(text, { group, botName } = {}) {
  let t = String(text ?? '')
  if (!group) return t.trim()
  if (botName) {
    const esc = botName.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    t = t.replace(new RegExp(`@${esc}[\\s\\u2005\\u00a0]*`, 'g'), '')
  } else {
    t = t.replace(/^\s*@\S+[\s  ]+/, '')
  }
  return t.trim()
}

const MEDIA_LABEL = { image: '图片', file: '文件', video: '视频' }

/**
 * 解析一条消息回调。
 * @returns {undefined | {
 *   msgid: string, reqId: string, chat: {id:string,type:'group'|'direct',raw:string}, userId: string,
 *   text: string, attachments: {kind:string,label:string}[], quote?: string, time: number, msgtype: string
 * }}
 */
export function decodeMessage(frame, { botName, now = Date.now() } = {}) {
  const body = frame?.body
  if (!body || !body.msgid) return undefined
  const chat = chatRefOf(body)
  if (!chat) return undefined
  const group = chat.type === 'group'
  const parts = []
  const attachments = []
  switch (body.msgtype) {
    case 'text':
      parts.push(body.text?.content ?? '')
      break
    case 'voice':
      parts.push(body.voice?.content ?? '')
      break
    case 'mixed':
      for (const item of body.mixed?.msg_item ?? []) {
        if (item.msgtype === 'text') parts.push(item.text?.content ?? '')
        else if (MEDIA_LABEL[item.msgtype]) attachments.push({ kind: item.msgtype, label: `[${MEDIA_LABEL[item.msgtype]}]` })
      }
      break
    case 'image': case 'file': case 'video': {
      const name = body[body.msgtype]?.filename ?? body[body.msgtype]?.name
      attachments.push({ kind: body.msgtype, label: `[${MEDIA_LABEL[body.msgtype]}${name ? `: ${name}` : ''}]` })
      break
    }
    default:
      parts.push(`[暂不支持的消息类型: ${body.msgtype}]`)
  }
  const text = stripMention(parts.join('\n'), { group, botName })
  let quote
  const q = body.quote
  if (q) {
    quote = q.msgtype === 'text' ? q.text?.content : q.msgtype === 'voice' ? q.voice?.content
      : q.msgtype === 'mixed' ? (q.mixed?.msg_item ?? []).filter(i => i.msgtype === 'text').map(i => i.text?.content).join(' ')
        : MEDIA_LABEL[q.msgtype] ? `[${MEDIA_LABEL[q.msgtype]}]` : undefined
  }
  const ct = Number(body.create_time)
  return {
    msgid: String(body.msgid),
    reqId: String(frame.headers?.req_id ?? ''),
    chat,
    userId: String(body.from?.userid ?? ''),
    text,
    attachments,
    ...(quote ? { quote: String(quote) } : {}),
    time: Number.isFinite(ct) && ct > 0 ? (ct < 1e12 ? ct * 1000 : ct) : now,
    msgtype: String(body.msgtype ?? ''),
  }
}

/**
 * 回复上下文（存进 IM 宿主，回答时原样作为 Target.referrer 交回；必须是纯 JSON）。
 * reqId 是被动回复（aibot_respond_msg）用的 req_id；收到后 24 小时内可回复（文档 101463）。
 */
export function referrerOf(msg, receivedAt) {
  return { wecom: 1, reqId: msg.reqId, msgid: msg.msgid, chatId: msg.chat.id, chatType: msg.chat.type, receivedAt }
}

export function readReferrer(value) {
  if (!value || typeof value !== 'object' || value.wecom !== 1) return undefined
  if (typeof value.reqId !== 'string' || !value.reqId || typeof value.receivedAt !== 'number') return undefined
  return value
}
