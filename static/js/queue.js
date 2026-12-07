// 排队状态的文案：位置与预计等待都来自 API（queue_position / estimated_wait_s），页面不自己算。
//
// 抽成模块是为了让 tests/test_static_js.py 用 node 真跑一遍（#20 的教训）：
// 内联在页面里的文案只能被 grep，改坏了测试也不会红。

/**
 * 把任务状态翻成一行文案。
 *
 * 排队中 / 生成中都带「前方 N 个任务，约 M 秒」；终态只报状态。
 * 老服务端没有 estimated_wait_s 时退化成「前方 N 个任务」，不显示 undefined。
 */
export function formatTaskStatus(task) {
  const line = '任务 ' + task.task_id + '：' + task.status;
  if (task.status !== 'queued' && task.status !== 'generating') {
    return line;
  }
  const position = task.queue_position;
  const wait = task.estimated_wait_s;
  // 估算被跑穿时（冷启动、更重的参数）服务端给 0：生成中报"约 0 秒"会被读成"立刻就好"，
  // 所以这种情况下只报状态与位置。排队中的 0 有意义（下一个就是我），照常显示。
  if (typeof wait !== 'number' || (task.status === 'generating' && wait === 0)) {
    return line + '（前方 ' + position + ' 个任务）';
  }
  return line + '（前方 ' + position + ' 个任务，约 ' + wait + ' 秒）';
}