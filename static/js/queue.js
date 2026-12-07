// 排队状态的文案：位置与预计等待都来自 API（queue_position / estimated_wait_s），页面不自己算。
//
// 抽成模块是为了让 tests/test_static_js.py 用 node 真跑一遍（#20 的教训）：
// 内联在页面里的文案只能被 grep，改坏了测试也不会红。

/** 终态：这些状态下任务不会再有排队语义。页面轮询也用它判断"可以停了"。 */
const TERMINAL_STATUSES = ['completed', 'failed', 'blocked'];

export function isTerminal(status) {
  return TERMINAL_STATUSES.indexOf(status) !== -1;
}

/**
 * 把任务状态翻成一行文案。
 *
 * 排队中 / 生成中都带「前方 N 个任务，约 M 秒」；终态只报状态。
 * `estimated_wait_s === 0` 表示"按估算已经到点了"，不是"立刻就好"——前一张跑穿时排队任务也会拿到 0，
 * 所以两种状态下一律不报秒数，免得页面说"约 0 秒"却在原地等十几秒。老服务端缺这个字段时同理。
 */
export function formatTaskStatus(task) {
  const line = '任务 ' + task.task_id + '：' + task.status;
  // L1 降级（#6）：云端复核不可用时任务照常跑，得让用户知道"这次只过了本地规则"。
  const degraded = task.degraded ? '（文本审核的云端复核不可用，本次为降级放行）' : '';
  if (isTerminal(task.status)) {
    return line + degraded;
  }
  const position = task.queue_position;
  const wait = task.estimated_wait_s;
  if (typeof wait !== 'number' || wait === 0) {
    return line + '（前方 ' + position + ' 个任务）' + degraded;
  }
  return line + '（前方 ' + position + ' 个任务，约 ' + wait + ' 秒）' + degraded;
}