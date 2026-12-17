/**
 * `wecom` 平台注册（交给 ctx.imConnector.registerPlatform）：机器人的应用 ID = 企业微信智能机器人的 BotID，
 * 密钥 = 长连接 Secret（企业微信管理后台 → 智能机器人 → API 模式 → 长连接）。
 */
import z from '@deepseek-ai/schemastery'
import { running, WecomBot } from './bot.js'

export const PLATFORM_ID = 'wecom'

/** 机器人选项（存进 dsh 的机器人记录；页面上只显示标量）。 */
export const WecomBotOptions = z.object({
  botName: z.string().default('').description('机器人在企业微信里的名字（用于去掉群聊里的 @名字；可留空）'),
})

/**
 * @param {object} defaults - 插件配置（白名单文件、提示语等），作为每个机器人适配器配置的默认值
 */
export function wecomPlatform(defaults = {}) {
  return {
    id: PLATFORM_ID,
    options: WecomBotOptions,
    adapter: WecomBot,
    satoriId: appId => `wecom:${appId}`,
    adapterConfig(bot, options, secret) {
      return { ...defaults, botName: options?.botName || defaults.botName || '', botId: bot.appId, secret }
    },
    // 不另开连接检查（同一机器人只能有一条长连接，检查会把正在用的连接踢掉），只报告当前连接的状态。
    async check(bot) {
      const live = running.get(bot.appId)
      if (!live) return { kind: 'unknown', error: 'adapter not running' }
      const { state, error } = live.health()
      if (state === 'online') return { kind: 'ready' }
      if (state === 'auth-failed') {
        return { kind: 'incomplete', issues: [{ code: 'wecom-auth-failed', message: `Subscribe refused: ${error ?? ''}. Check BotID/Secret and that the bot uses API mode with long connection.`, url: 'https://developer.work.weixin.qq.com/document/path/101463' }] }
      }
      if (state === 'kicked') {
        return { kind: 'incomplete', issues: [{ code: 'wecom-kicked', message: 'Another process opened a long connection for this bot; only one connection per bot is allowed. Stop the other one and restart this bot.' }] }
      }
      return { kind: 'unknown', error: `connection ${state}${error ? `: ${error}` : ''}` }
    },
  }
}
