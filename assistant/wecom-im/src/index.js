/**
 * @cruise/dsh-im-connector-wecom —— dsh 0.3 IM 接入的「企业微信智能机器人」平台（自研；dsh 官方只有飞书/Lark、QQ）。
 *
 * 用法（profile 的 cordis.patch.yml，或 assistant/dsh/cruise.patch.yml）：
 *   - insert:
 *       - id: im-connector-wecom
 *         name: '@cruise/dsh-im-connector-wecom'
 *         isolate: { http: im }
 *         config: { accessFile: /srv/cruise-monitor/assistant-access.json, autoBot: { enabled: true, ... } }
 *
 * 注册后，dsh 机器人页面“添加机器人”里会出现 wecom 平台：填 BotID（应用 ID）+ Secret（密钥）即可。
 * 也可以把 WECOM_BOT_ID / WECOM_BOT_SECRET 写进环境（assistant.env），autoBot 会在启动时自动建好机器人并绑定 Agent。
 */
import z from '@deepseek-ai/schemastery'
import { wecomPlatform } from './platform.js'

export { WecomBot } from './bot.js'
export { WecomConnection } from './connection.js'
export { wecomPlatform } from './platform.js'

export const name = 'im-connector-wecom'
export const inject = ['imConnector']

const AutoBot = z.object({
  enabled: z.boolean().default(false),
  label: z.string().default('世纪游轮舆情助手'),
  botIdEnv: z.string().default('WECOM_BOT_ID'),
  secretEnv: z.string().default('WECOM_BOT_SECRET'),
  botName: z.string().default(''),
  agentPreset: z.string().default('cruise-analyst'),
  provider: z.string().default('deepseek-official'),
  model: z.string().default('deepseek-flash'),
  cwd: z.string().default('/srv/cruise-monitor/dsh-home/workdir'),
  prompt: z.string().default(''),
  allowTools: z.array(z.string()).default([]),
})

export const Config = z.object({
  accessFile: z.string().default('/srv/cruise-monitor/assistant-access.json').description('白名单 JSON 文件'),
  thinkingText: z.string().default('⏳ 正在查询舆情数据，请稍候…').description('收到问题后先显示的占位语；留空则不占位'),
  timeoutText: z.string().default('⌛ 这个问题处理得比较久，结果出来后会单独发给你。'),
  mergedText: z.string().default('✅ 已合并回复，见本会话最新消息。'),
  denyText: z.string().default('你暂未开通「世纪游轮舆情助手」。请把下面这串编号发给管理员开通：\n\n`{userid}`'),
  welcomeText: z.string().default(''),
  url: z.string().default('wss://openws.work.weixin.qq.com'),
  autoBot: AutoBot,
})

export function apply(ctx, config) {
  const { autoBot, ...defaults } = config
  ctx.effect(() => ctx.imConnector.registerPlatform(wecomPlatform(defaults)), 'imConnector.registerPlatform(wecom)')
  if (autoBot?.enabled) {
    // 等平台注册生效、connector 读完已存机器人之后再检查
    const timer = setTimeout(() => { void ensureBot(ctx, autoBot).catch(e => ctx.logger('wecom').warn('autoBot: %s', e?.message ?? e)) }, 1500)
    ctx.effect(() => () => clearTimeout(timer))
  }
}

/** 环境里有 BotID/Secret 且还没有这个机器人时，创建它并绑定助手 Agent。已存在则不动（改密钥请用机器人页面“更换密钥”）。 */
export async function ensureBot(ctx, auto) {
  const botId = process.env[auto.botIdEnv]?.trim()
  const secret = process.env[auto.secretEnv]?.trim()
  const log = ctx.logger('wecom')
  if (!botId || !secret) {
    log.info('autoBot: %s/%s not set; add the bot in the Bots page instead', auto.botIdEnv, auto.secretEnv)
    return undefined
  }
  const existing = ctx.imConnector.list().find(b => b.platform === 'wecom' && b.appId === botId)
  if (existing) return existing
  const dispatch = { agentPreset: auto.agentPreset, provider: auto.provider, model: auto.model, cwd: auto.cwd }
  if (auto.prompt) dispatch.prompt = auto.prompt
  if (auto.allowTools?.length) dispatch.restrict = { allow: auto.allowTools }
  const bot = await ctx.imConnector.create({
    platform: 'wecom', label: auto.label, appId: botId, secret,
    options: auto.botName ? { botName: auto.botName } : {},
    // 名单由本插件的 accessFile 把关（可以给未开通的人回一句提示）；dsh 这一层放行该机器人的所有会话
    access: { users: [], chats: [], writable: true, dispatch },
  })
  log.info('autoBot: created %s (%s)', bot.id, bot.satoriId)
  return bot
}
