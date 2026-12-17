/**
 * 谁可以向助手提问：一个 JSON 文件（默认 /srv/cruise-monitor/assistant-access.json，不进仓库），每条消息前按修改时间热加载。
 *
 * {
 *   "users": ["ZhangSan", "wmXXXX"],     // 允许的提问人（单聊、群聊都算）。值是企业微信回调里的 from.userid
 *   "chats": ["wrXXXXXXXX"],              // 允许的群（群里任何成员 @助手 都回答）。值是回调里的 chatid
 *   "admins": ["ZhangSan"]                // 预留：管理员（目前只用于日志）
 * }
 * 文件不存在或解析失败 → 谁都不放行（安全默认），并回复一句带对方编号的提示，方便管理员加白名单。
 */
import { readFileSync, statSync } from 'node:fs'

export class AccessList {
  /** @param {string} path @param {{warn:Function}} [logger] */
  constructor(path, logger) {
    this.path = path
    this.logger = logger
    this.mtime = -1
    this.users = new Set()
    this.chats = new Set()
    this.loaded = false
  }

  reload() {
    let st
    try {
      st = statSync(this.path)
    } catch {
      if (this.loaded || this.mtime !== 0) this.logger?.warn?.('wecom access: %s 不存在，所有人都不放行', this.path)
      this.users = new Set(); this.chats = new Set(); this.loaded = false; this.mtime = 0
      return
    }
    if (st.mtimeMs === this.mtime) return
    this.mtime = st.mtimeMs
    try {
      const data = JSON.parse(readFileSync(this.path, 'utf8'))
      this.users = new Set((data.users ?? []).map(String))
      this.chats = new Set((data.chats ?? []).map(String))
      this.loaded = true
    } catch (error) {
      this.logger?.warn?.('wecom access: %s 解析失败（%s），所有人都不放行', this.path, error?.message)
      this.users = new Set(); this.chats = new Set(); this.loaded = false
    }
  }

  /**
   * @param {{ userId: string, chat: { type: 'group'|'direct', raw: string } }} msg
   * @returns {boolean}
   */
  admits(msg) {
    this.reload()
    if (this.users.has('*') || this.users.has(msg.userId)) return true
    return msg.chat.type === 'group' && (this.chats.has('*') || this.chats.has(msg.chat.raw))
  }
}
