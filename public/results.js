import { $, dateTime, escapeHtml, fmt, metric, statusHtml } from './ui.js';
import { renderTimeline } from './charts.js';
function tokenAverage(samples, key) {
  const values = samples
    .filter((row) => row.status === 'ok' && Number.isFinite(row[key]))
    .map((row) => row[key]);
  return {
    value: values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null,
    n: values.length
  };
}
const stopLabels = {
  duration_elapsed: '到达设定时长',
  user_stop: '手动停止新发',
  workload_exhausted: '负载已发完',
  user_cancelled: '手动立即终止',
  server_restarted: '后台重启',
  execution_error: '执行错误'
};
function renderConfig(run, s, tree) {
  const eff = run.effective_config,
    req = run.requested_config,
    snapshot = JSON.parse(run.dataset_snapshot || '{}');
  const limit = (n) => (n == null ? '未记录' : n === 0 ? '不限' : fmt(n, 0));
  const kwargs = eff?.chat_template_kwargs;
  const thinking = !eff
    ? '未记录实际配置'
    : !kwargs
      ? '服务默认'
      : kwargs.enable_thinking === false || kwargs.thinking === false
        ? '请求关闭'
        : JSON.stringify(kwargs);
  const rows = [
    ['上下文上限', `${fmt(run.max_input_tokens, 0)} token`],
    ['输出上限', tree ? '各轮按轨迹指定' : `${fmt(run.max_tokens, 0)} token`],
    [
      '输出方式',
      eff
        ? { trace: '按轨迹长度请求', fixed_requested: '已请求忽略 EOS', natural: '允许自然结束' }[
            eff.output_length_mode
          ] || '未记录'
        : run.ignore_eos == null
          ? '旧记录，未知'
          : `历史设置：${run.ignore_eos ? '请求定长' : '自然结束'}`
    ],
    ['思考模式', thinking],
    [
      '目标到达速率',
      run.mode === 'sync'
        ? '串行'
        : run.request_rate === 0
          ? '不限速率'
          : `${fmt(run.request_rate, 3)} ${
              (tree && snapshot.qps_scope !== 'request') ||
              (!tree && run.unit_count != null && run.unit_count !== run.request_count)
                ? '会话/s'
                : '请求/s'
            }`
    ],
    ...(tree
      ? [
          ['会话树数量', fmt(run.session_count ?? run.unit_count, 0)],
          ['活跃会话树上限', limit(run.max_active_sessions ?? run.concurrency)],
          ['在途模型请求上限', limit(run.max_inflight_requests ?? run.concurrency)]
        ]
      : [['并发上限', limit(run.concurrency)]]),
    ['计划模型请求', fmt(run.planned_requests ?? run.request_count, 0)],
    ['单请求超时', `${fmt(run.request_timeout, 0)} 秒`],
    [
      '流式用量',
      eff
        ? { native: '协议原生上报', requested: '已请求上报', not_requested: '不请求' }[
            eff.usage_mode
          ] || '未知'
        : '旧记录，未核对协议'
    ],
    ['随机种子', fmt(run.seed, 0)],
    ['最短输入', `${fmt(run.min_input_tokens, 0)} token`],
    ['截断比例', fmt(run.truncate_ratio, 2)],
    ['HTTP 连接', run.force_close == null ? '未记录' : run.force_close ? '每请求新连接' : '复用长连接']
  ];
  if (run.measurement_duration_s != null)
    rows.push(['发压窗口', `${fmt(run.measurement_duration_s, 2)} 秒`]);
  if (run.drain_duration_s != null) rows.push(['实际收尾时间', `${fmt(run.drain_duration_s, 2)} 秒`]);
  if (run.inflight_at_stop != null) rows.push(['停发时在途', `${fmt(run.inflight_at_stop, 0)} 条`]);
  if (eff?.unsupported_options?.length) rows.push(['未转发的参数', eff.unsupported_options.join('、')]);
  if (req && eff) rows.push(['请求的输出模式', req.ignore_eos ? '请求定长' : '允许自然结束']);
  if (s.output_length_checked > 0 && (eff?.ignore_eos || tree))
    rows.push([
      '实测达到目标长度',
      `${s.output_length_matched} / ${s.output_length_checked} 条可核对请求`
    ]);
  if (run.duration_s != null) rows.push(['发压时长', `${run.duration_s} 秒`]);
  if (run.drain_timeout_s != null) rows.push(['最长收尾时间', `${run.drain_timeout_s} 秒`]);
  if (run.admission_stopped_at) rows.push(['停止新发时间', dateTime(run.admission_stopped_at)]);
  if (run.cache_baseline) {
    const c = run.cache_baseline;
    const label =
      {
        complete: '采集完整',
        ready: '采集完成',
        pending: '待采集',
        unavailable: '不可用',
        partial: '不完整',
        disabled: '未配置',
        not_configured: '未配置',
        failed: '采集失败',
        not_requested: '未要求'
      }[c.status] || c.status;
    rows.push([
      '缓存基线',
      [
        c.required ? '必需' : '可选',
        label,
        c.expected_ranks != null
          ? `${c.complete_ranks ?? c.observed_ranks ?? 0}/${c.expected_ranks} rank 完整`
          : ''
      ]
        .filter(Boolean)
        .join(' · ')
    ]);
  }
  $('#result-config').innerHTML = rows
    .map(([k, v]) => `<div><dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd></div>`)
    .join('');
}
export function renderRun(data, live = false) {
  const { run, samples, summary: s } = data,
    running = run.status === 'running',
    draining = running && !!run.admission_stopped_at;
  const tree = ['public:agentx', 'public:agentx-ds1017'].includes(run.dataset_id);
  $('#result-panel').hidden = false;
  $('#report-mode').textContent = running ? '性能测试 / 实时结果' : '性能测试 / 历史结果';
  $('#result-title').textContent = `${run.target_name} · ${run.model}`;
  $('#result-subtitle').textContent = [
    dateTime(run.started_at),
    run.dataset_name || '历史负载',
    run.mode === 'sync' ? '串行' : '异步',
    tree ? `${fmt(run.session_count ?? run.unit_count, 0)} 棵会话树` : null
  ]
    .filter(Boolean)
    .join(' · ');
  renderConfig(run, s, tree);
  const reason = stopLabels[run.stop_reason] || run.stop_reason;
  const label = draining
    ? '已停止新发，正在收尾'
    : { running: '运行中', completed: '已结束', cancelled: '已终止', error: '测试失败' }[run.status] ||
      run.status;
  $('#run-status').textContent = [
    label,
    reason,
    run.drain_timed_out ? '收尾超时' : null,
    run.abandoned_requests ? `${fmt(run.abandoned_requests, 0)} 条未收齐` : null
  ]
    .filter(Boolean)
    .join(' · ');
  $('#run-status').dataset.state = draining ? 'draining' : run.status;
  const planned = run.planned_requests ?? run.request_count;
  $('#run-progress').textContent = `${fmt(s.completed, 0)} 已完成 / ${fmt(planned, 0)} 计划`;
  $('#run-progress-bar').style.width = `${planned ? Math.min(100, (100 * s.completed) / planned) : 0}%`;
  $('#stop-run').hidden = !running || draining;
  $('#cancel-run').hidden = !running;
  $('#report-actions').hidden = !running;
  $('#export-summary').href = `/api/runs/${run.id}/summary.csv`;
  $('#export-samples').href = `/api/runs/${run.id}/samples.csv`;
  renderMetrics(run, s, samples, data.gpu_metrics, live, tree);
  const cover = s.output_token_coverage;
  const notices = live ? ['整场延迟、缓存与成本在结束后计算。'] : [];
  if (cover != null && cover < s.success)
    notices.push('部分成功请求未上报输出用量，整场输出吞吐显示为未知。');
  if (run.admission_stopped_at) notices.push('完整窗口包含停止新发后的收尾时间。');
  if (!live && s.queue_delay_p50_ms != null)
    notices.push(`客户端排队延迟 p50：${fmt(s.queue_delay_p50_ms, 2)} ms。`);
  if (run.error) notices.push(run.error);
  $('#result-note').textContent = notices.join(' ');
  $('#sample-title').textContent = live ? '最近完成的请求' : '请求明细';
  $('#sample-range').textContent = live
    ? `最近 ${samples.length} 条`
    : `共 ${fmt(samples.length, 0)} 条`;
  renderTimeline(data);
  $('#sample-rows').innerHTML = samples.length
    ? samples
        .map(
          (row) =>
            `<tr><td>${fmt(row.seq, 0)}</td><td>${statusHtml(row.status)}${
              row.error
                ? `<small title="${escapeHtml(row.error)}">${escapeHtml(
                    row.error.slice(0, 45)
                  )}</small>`
                : ''
            }</td><td>${fmt(row.ttft_ms)}</td><td>${fmt(row.tpot_ms)}</td><td>${fmt(row.stream_tail_ms)}</td><td>${fmt(
              row.e2e_ms
            )}</td><td>${fmt(row.prompt_tokens, 0)}</td><td>${fmt(
              row.completion_tokens,
              0
            )}</td><td>${fmt(row.cached_tokens, 0)}</td><td>${fmt(row.estimated_cost, 6)}</td></tr>`
        )
        .join('')
    : `<tr><td colspan="10"><div class="empty">${
        running ? '等待首个请求完成。' : '没有完成的请求。'
      }</div></td></tr>`;
}
function renderMetrics(run, s, samples, gpuMetrics, live, tree) {
  const cover = s.output_token_coverage;
  const coverage =
    cover == null ? '用量覆盖未记录' : `${fmt(cover, 0)} / ${fmt(s.success, 0)} 条成功请求有输出用量`;
  const metrics = [
    metric(
      '输出吞吐',
      fmt(cover != null && cover < s.success ? null : s.output_tps, 2),
      'tok/s',
      coverage
    ),
    metric('请求吞吐', fmt(s.request_tps, 2), 'req/s', live ? '按成功请求和已用时间计算' : '按成功请求和完整窗口计算'),
    metric(
      '请求成功率',
      fmt(s.success_rate, 1),
      '%',
      `${fmt(s.success, 0)} 成功 / ${fmt(s.failed, 0)} 失败`
    )
  ];
  if (!live) metrics.push(metric('引擎 TPOT', s.engine_tpot_mean_ms == null ? '未采集' : fmt(s.engine_tpot_mean_ms, 2),
    s.engine_tpot_mean_ms == null ? '' : 'ms/tok', s.engine_tpot_n ? `${fmt(s.engine_tpot_n, 0)} 条请求的均值` : '需要专用引擎的请求计数'));
  $('#result-metrics').innerHTML = metrics.join('');
  const details = [];
  const cells = [];
  if (!live) {
    const currency = JSON.parse(run.price_snapshot || '{}')?.currency || '';
    const latencies = [['ttft', '客户端首段延迟', 'TTFT · ms'], ['tpot', '客户端输出间隔', '首段至末段 · ms/tok'],
      ['stream_tail', '协议收尾', '末段至请求结束 · ms'], ['itl', '流式片段间隔', 'ITL · ms'], ['e2e', '端到端', 'E2E · ms']];
    details.push(`<div class="table-wrap"><table class="latency-table"><caption>延迟分布</caption>
      <thead><tr><th scope="col">指标</th><th scope="col">P50</th><th scope="col">P95</th><th scope="col">P99</th><th scope="col">样本数</th></tr></thead>
      <tbody>${latencies.map(([key, name, unit]) => {
        const m = s[key];
        return `<tr><th scope="row">${name}<small>${unit}</small></th>
          ${[50,95,99].map(p => `<td>${fmt(m?.['p' + p], 2)}</td>`).join('')}
          <td>${fmt(m?.n,0)} ${key === 'itl' ? '个间隔' : '条'}</td></tr>`;
      }).join('')}</tbody></table></div>`);
    for (const [key, label] of [
      ['prompt_tokens', '平均输入'],
      ['completion_tokens', '平均输出']
    ]) {
      const a = tokenAverage(samples, key);
      cells.push(metric(label, fmt(a.value, 1), 'token', `${fmt(a.n, 0)} 条成功请求有用量`));
    }
    const scope = JSON.parse(run.dataset_snapshot || '{}').qps_scope;
    const perSession = tree
      ? scope !== 'request'
      : run.unit_count != null && run.unit_count !== run.request_count;
    const cache =
      s.cache_source === 'engine_gpu_cpu'
        ? `GPU ${fmt(s.engine_cache_gpu_hit_tokens, 0)} · CPU ${fmt(
            s.engine_cache_cpu_hit_tokens,
            0
          )} token`
        : s.cache_source === 'engine'
          ? '按引擎查询 token 计算'
          : `${fmt(s.cache_coverage, 0)} 条请求有缓存用量`;
    cells.push(
      metric(
        '实际到达速率',
        fmt(s.actual_arrival_qps, 3),
        perSession ? '会话/s' : '请求/s',
        run.request_rate === 0 ? '突发模式不计算' : '按已完成样本的发起时间计算'
      ),
      metric('缓存命中率', fmt(s.cache_hit_rate, 1), '%', cache),
      metric(
        '费用估算',
        fmt(s.estimated_cost, 6),
        currency,
        `${fmt(s.price_coverage, 0)} 条请求可计价`
      ),
      metric(
        '每小时硬件成本',
        fmt(s.hardware_hourly_cost, 4),
        (run.gpu_currency || '') + '/h',
        run.gpu_count ? `${run.gpu_count} 张 GPU` : '未录入硬件成本'
      ),
      metric(
        '本次硬件成本',
        fmt(s.hardware_run_cost, 6),
        run.gpu_currency || '',
        s.hardware_per_1m_output != null
          ? `每百万输出 token：${fmt(s.hardware_per_1m_output, 2)}`
          : '按完整测试窗口估算'
      )
    );
  }
  if (gpuMetrics?.length) {
    const avg = (name) => {
      const a = gpuMetrics.filter((x) => x.metric.__name__ === name).map((x) => Number(x.value[1]));
      return a.length ? a.reduce((n, m) => n + m, 0) / a.length : null;
    };
    const used = avg('cloudbench_gpu_memory_used_bytes'),
      total = avg('cloudbench_gpu_memory_total_bytes');
    cells.push(
      metric(
        '平均显存占用',
        fmt(used == null ? null : used / 1073741824),
        'GiB/卡',
        total == null ? '实时采样' : `每卡总量 ${fmt(total / 1073741824)} GiB`
      ),
      metric('平均 GPU 利用率', fmt(avg('cloudbench_gpu_utilization_percent')), '%', '实时采样')
    );
  }
  if (cells.length) details.push(`<div class="report-secondary-metrics">${cells.join('')}</div>`);
  $('#report-metric-body').innerHTML = details.join('');
  $('#report-measurements').hidden = !details.length;
}
