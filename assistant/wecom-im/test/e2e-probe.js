// 端到端测试用的探针插件：每 5 秒打印一次 IM 接入里已注册的平台和机器人状态（不含密钥）。只在 bin/e2e_im.sh 里挂载。
export const name = 'e2e-probe'
export const inject = ['imConnector']
export function apply(ctx) {
  const tick = () => {
    const c = ctx.imConnector
    const bots = c.list().map(b => ({ id: b.id, platform: b.platform, satoriId: b.satoriId, state: c.state(b.id), dispatch: b.access?.dispatch && { agentPreset: b.access.dispatch.agentPreset, model: b.access.dispatch.model } }))
    console.log('[e2e-probe] ' + JSON.stringify({ platforms: c.platforms(), bots }))
  }
  const timer = setInterval(tick, 5000)
  ctx.effect(() => () => clearInterval(timer))
}
