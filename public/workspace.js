import { $, dateTime, escapeHtml, fmt, statusHtml, toast } from './ui.js';

function runRow(run, history = false) {
  const model = escapeHtml(run.model), dataset = escapeHtml(run.dataset_name);
  const description = history ? model : [model, dataset].filter(Boolean).join(' · ');
  const started = dateTime(run.started_at);
  return `<button type="button" class="record-row${history ? ' history-row' : ''}" data-run="${escapeHtml(run.id)}">
    <span class="record-identity"><strong>${escapeHtml(run.target_name)}</strong><small title="${description}">${description}</small></span>
    ${history ? `<span class="record-workload"><span>${dataset || '—'}</span><small>计划 ${fmt(run.request_count, 0)} 个请求</small></span>` : ''}
    <span class="record-state">${statusHtml(run.status)}<time datetime="${escapeHtml(run.started_at)}">${escapeHtml(started)}</time></span>
    <svg class="icon record-arrow" aria-hidden="true"><use href="#i-arrow" /></svg>
  </button>`;
}

export function mountWorkspace({ openRun, startRun, getCatalog }) {
  let expanded = false;
  function render() {
    const state = getCatalog();
    const visibleRuns = state.runs.filter(
      (run) => Number(run.request_count) !== 1 || run.status === 'running'
    );
    $('#stat-targets').textContent = state.targets.length;
    $('#stat-runs').textContent = visibleRuns.length;
    $('#stat-prices').textContent = state.prices.length;
    $('#nav-run-count').textContent = visibleRuns.length;
    const emptyTitle = state.runs.length ? '没有可显示的记录' : '还没有测试记录';
    const empty = state.runs.length ? '已结束的单请求测试不列入记录。' : '创建性能测试后，可以在这里回看结果。';
    $('#overview-recent').innerHTML = visibleRuns.length
      ? visibleRuns.slice(0, 4).map((r) => runRow(r)).join('')
      : `<div class="records-empty"><strong>${emptyTitle}</strong><p>${empty}</p></div>`;
    $('#history-count').textContent = visibleRuns.length ? `${fmt(visibleRuns.length, 0)} 条记录` : '';
    $('#history-rows').innerHTML = visibleRuns.length
      ? (expanded ? visibleRuns : visibleRuns.slice(0, 5)).map((r) => runRow(r, true)).join('')
      : `<div class="records-empty"><strong>${emptyTitle}</strong><p>${empty}</p>
           <button type="button" class="secondary" data-start-run>创建测试 →</button></div>`;
    $('#history-more').hidden = visibleRuns.length <= 5;
    $('#history-more').textContent = expanded ? '收起' : `更多（${visibleRuns.length - 5}）`;
    $('#history-more').setAttribute('aria-expanded', String(expanded));
  }
  $('#history-more').addEventListener('click', () => {
    expanded = !expanded;
    render();
  });
  $('#hero-start').addEventListener('click', startRun);
  for (const parent of [$('#history-rows'), $('#overview-recent')]) {
    parent.addEventListener('click', (e) => {
      if (e.target.closest('[data-start-run]')) return startRun();
      const link = e.target.closest('[data-run]');
      if (!link) return;
      openRun(link.dataset.run).catch((e) => toast(e.message, true));
    });
  }
  return render;
}
