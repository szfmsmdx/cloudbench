import { $, dateTime, escapeHtml, fmt, metric, statusHtml } from './ui.js';
function qualityThinkingLabel(run) {
  const eff = run.effective_config;
  const kwargs = (eff ? eff.chat_template_kwargs : run.chat_template_kwargs) || {};
  const prefix = eff ? '' : '记录值：';
  if (
    kwargs.enable_thinking === false ||
    kwargs.thinking === false ||
    kwargs.reasoning_effort === 'none'
  )
    return prefix + '请求关闭思考';
  const effort = eff
    ? eff.reasoning_effort ?? kwargs.reasoning_effort
    : kwargs.reasoning_effort ?? run.reasoning_effort;
  if (eff?.unsupported_options?.includes('chat_template_kwargs') && effort == null)
    return '端点默认（未转发模板参数）';
  const label = { 50: 'low', 62: 'medium', 75: 'high', 100: 'max' }[effort] || effort;
  return label != null ? prefix + '推理强度 ' + label : prefix + '端点默认';
}

export function renderQualityHistory(runs, selectedId) {
  $('#quality-history-count').textContent = `${runs.length} 次`;
  $('#quality-history').innerHTML = runs.length
    ? runs
        .map((run) => {
          const s = run.summary;
          const done = run.status === 'completed' && s.completed === run.count;
          const selected = run.id === selectedId;
          return `<button type="button" class="quality-run-row" data-quality-run="${escapeHtml(
            run.id
          )}" aria-pressed="${selected}" aria-controls="quality-result">
      <span class="quality-run-main">
        <span class="quality-run-title"><strong>${escapeHtml(run.target_name)}</strong>${statusHtml(
          run.status
        )}</span>
        <span class="quality-run-model">${escapeHtml(run.model)} · ${escapeHtml(
          qualityThinkingLabel(run)
        )} · 并发 ${fmt(run.concurrency ?? 1, 0)}</span>
        <time datetime="${escapeHtml(run.started_at)}">${escapeHtml(dateTime(run.started_at))}</time>
      </span>
      <span class="quality-run-score">
        <span>${done ? '正确率' : '阶段正确率'} <strong>${fmt(s.accuracy, 2)}%</strong></span>
        <small>答对 ${fmt(s.correct, 0)} 题 · 完成 ${fmt(s.completed, 0)} / ${fmt(run.count, 0)}</small>
      </span>
      <span class="quality-row-arrow" aria-hidden="true">→</span>
    </button>`;
        })
        .join('')
    : '<p class="quality-empty">暂无跑分记录。评测开始后，可在这里查看进度和逐题结果。</p>';
}

export function renderQualityResult(run) {
  const s = run.summary;
  $('#quality-result').hidden = false;
  $('#quality-title').textContent = `${run.target_name} · GPQA-Diamond`;
  const thinking = qualityThinkingLabel(run);
  $('#quality-progress').textContent = `${
    { running: '运行中', completed: '已完成', cancelled: '已停止', error: '中断' }[run.status]
  } · ${s.completed} / ${s.total} 题 · seed ${run.seed} · ${thinking} · 并发 ${
    run.concurrency ?? 1
  } · 每题上限 ${run.max_tokens} tokens`;
  $('#quality-cancel').hidden = $('#quality-stop-note').hidden = run.status !== 'running';
  $('#quality-export').href = `/api/quality/${encodeURIComponent(run.id)}/export`;
  $('#quality-metrics').innerHTML = [
    metric(
      run.status === 'completed' && s.completed === run.count ? '正确率' : '阶段正确率',
      fmt(s.accuracy, 2),
      '%',
      `${s.correct} / ${s.completed} 已完成题目，含失败与截断`
    ),
    metric(
      '95% 置信区间',
      s.confidence_interval ? s.confidence_interval.map((x) => fmt(x, 2)).join('–') : '—',
      '%',
      'Wilson 区间；抽样或未完成结果仅供参考'
    ),
    metric(
      '输出用量',
      fmt(s.completion_tokens, 0),
      'tokens',
      `${s.usage_coverage} / ${s.completed} 题有输出 usage` +
        (s.usage_coverage > 0 && s.usage_coverage < s.completed && s.reported_completion_tokens != null
          ? `，已上报 ${fmt(s.reported_completion_tokens, 0)} tokens`
          : '')
    ),
    metric(
      '费用估算',
      fmt(s.estimated_cost, 5),
      s.currency || '',
      s.estimated_cost == null ? '未选择报价或 usage 不完整' : '按本次保存的价格快照计算'
    )
  ].join('');
  $('#quality-note').textContent = `请求失败 ${s.errors} · 无法解析 ${s.unparsed} · 输出截断 ${
    s.truncated
  }。上述均计为未答对；未开始或停止中的题不进入分母。${
    run.method === 'cloudbench-gpqa-diamond-v1'
      ? '旧版取最后一个匹配的 ANSWER 行。'
      : '最后一个非空行必须是 ANSWER: A/B/C/D（兼容 Markdown 加粗）。'
  }${run.count < 198 ? '本次为抽样。' : ''}自定义生成式评测，不直接对比其他提示词或框架的榜单。${
    run.error || ''
  }`;
  renderQuestions(run);
}

function renderQuestions(run) {
  const tbody = $('#quality-samples');
  const focused = document.activeElement.closest('#quality-samples summary');
  const sameRun = tbody.dataset.run === run.id;
  const expanded = sameRun
    ? new Set([...tbody.querySelectorAll('details[open]')].map((el) => el.dataset.seq))
    : new Set();
  const selected = sameRun ? focused?.closest('details')?.dataset.seq : null;
  tbody.dataset.run = run.id;
  tbody.innerHTML = run.samples.length
    ? run.samples
        .map((row) => {
          const result = row.correct
            ? '正确'
            : { scored: '错误', error: '请求失败', unparsed: '无法解析', truncated: '输出截断' }[
                row.status
              ] || row.status;
          const detailId = 'quality-answer-' + Number(row.seq);
          const title = '第 ' + row.seq + ' 题：查看题目与回答';
          const options = Object.entries(row.options)
            .map(([k, v]) => k + '. ' + v)
            .join('\n');
          return `<tr class="quality-item">
      <td><details data-seq="${escapeHtml(row.seq)}" ${expanded.has(String(row.seq)) ? 'open' : ''}>
        <summary aria-label="${escapeHtml(title)}" aria-controls="${detailId}">${fmt(
          row.seq,
          0
        )}</summary>
      </details></td>
      <td><span class="quality-verdict${row.correct ? '' : ' quality-missed'}">${escapeHtml(
        result
      )}</span></td>
      <td>${escapeHtml(row.answer || '—')} <span class="quality-slash">/</span> ${escapeHtml(
        row.expected
      )}</td>
      <td>${fmt(row.completion_tokens, 0)}</td>
    </tr>
    <tr class="quality-expanded" id="${detailId}"><td colspan="4">
      <div class="quality-answer-block"><h4>源题 ${fmt(
        row.source_index + 1,
        0
      )} · 题目与回答</h4><pre>${escapeHtml(row.question)}\n\n${escapeHtml(
        options
      )}\n\n模型回答：\n${escapeHtml(row.response || '—')}${
        row.reasoning ? '\n\n推理：\n' + escapeHtml(row.reasoning) : ''
      }${row.error ? '\n错误：' + escapeHtml(row.error) : ''}</pre></div>
    </td></tr>`;
        })
        .join('')
    : '<tr><td colspan="4" class="quality-empty">暂无已完成的题目。</td></tr>';
  if (selected)
    tbody
      .querySelector(`details[data-seq="${CSS.escape(selected)}"] summary`)
      ?.focus({ preventScroll: true });
}
