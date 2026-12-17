// 端到端测试：在固定端口起企业微信长连接模拟服务，等 dsh 里的 wecom 机器人连上后推三条消息，
// 收集机器人的回复帧，全部拿到（或超时）后打印摘要并退出。用法：node e2e-mock.js <port>
import { MockWecom } from './mock-server.js'

const port = Number(process.argv[2] || 18929)
const mock = new MockWecom({ botId: 'bot-test', secret: 'secret-test' })
await mock.listen(port)
const log = (...a) => console.log('[mock]', ...a)
log('listening', mock.url)
const deadline = setTimeout(() => { log('TIMEOUT'); summary(1) }, 300_000)
const results = {}
mock.on('frame', f => {
  if (f.cmd === 'aibot_subscribe') log('subscribe bot_id=%s secret=%s', f.body?.bot_id, f.body?.secret ? '<set>' : '<none>')
  else if (f.cmd && f.cmd !== 'ping') log(f.cmd, f.headers.req_id, JSON.stringify(f.body).slice(0, 400))
})
let started = false
mock.on('subscribed', () => { if (!started) { started = true; setTimeout(run, 4000) } })

const finish = reqId => mock.waitFrame(f => f.cmd === 'aibot_respond_msg' && f.headers.req_id === reqId && (f.body?.stream?.finish === true || f.body?.msgtype === 'markdown'), 240_000)

async function run() {
  const r1 = mock.pushText({ text: '最近7天世纪游轮有几条负面？', userid: 'zhangsan' })
  const r2 = mock.pushText({ text: '你好', userid: 'stranger' })
  results.denied = (await finish(r2)).body.markdown?.content
  results.single = await finish(r1).then(f => f.body.stream?.content ?? f.body.markdown?.content)
  const r3 = mock.pushText({ text: '@舆情助手 这周竞品里谁的负面最多？', userid: 'lisi', group: true, chatid: 'wrGROUP1' })
  results.group = await finish(r3).then(f => f.body.stream?.content ?? f.body.markdown?.content)
  summary(0)
}

function summary(code) {
  clearTimeout(deadline)
  const placeholders = mock.frames.filter(f => f.body?.stream?.finish === false).length
  console.log('[mock] RESULT ' + JSON.stringify({ subscribes: mock.subscribes, placeholders, ...results }))
  void mock.close().finally(() => process.exit(code))
}
