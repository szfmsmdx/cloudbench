import { $, fmt, escapeHtml } from './ui.js';
export function renderDatasetInfo(dataset) {
  const tree = dataset?.kind === 'public:agentx';
  $('#agentx-request-limit').hidden = !tree;
  $('#count-label').textContent = tree
    ? '会话树数量'
    : dataset?.category === 'agent'
      ? '会话数量'
      : '测试条数';
  $('#count-hint').textContent = tree
    ? '每棵树可能发出多条模型请求'
    : dataset?.category === 'agent'
      ? '按会话抽取，保留多轮请求'
      : '本次抽取的样本数量';
  $('#agentx-qps-scope').hidden = dataset?.kind !== 'public:agentx';
  $('#local-options').hidden = !dataset;
  const distribution = (dataset?.distribution || []).filter((row) => row.count > 0);
  const largest = Math.max(1, ...distribution.map((row) => row.count));
  const raw = dataset?.format === 'raw-source-v1';
  const distributionCount =
    dataset?.request_total != null
      ? `${fmt(dataset.request_total, 0)} 个${dataset.category === 'agent' ? '逐轮' : ''}请求`
      : `${fmt(dataset?.item_count, 0)} ${
          dataset?.category === 'agent' ? '个会话；逐轮请求数未统计' : '个样本'
        }`;
  const scope = dataset?.kind?.startsWith('public:')
    ? `${dataset.complete ? '完整来源' : '未完整导入'}：${
        dataset.scope || dataset.preparation?.scope || '旧版抽样池'
      }；原始 ${fmt(dataset.source_total ?? dataset.raw_count, 0)} 条。${
        raw
          ? '按本次条数读取，长度筛选在测速开始前完成。'
          : `可回放 ${fmt(dataset.item_count, 0)} ${dataset.unit || '样本'}。`
      }${
        dataset.skipped_count ? `另有 ${fmt(dataset.skipped_count, 0)} 条未适配，原始记录仍保留。` : ''
      }`
    : '';
  $('#dataset-info').innerHTML = dataset
    ? `<div class="dataset-summary"><p>${escapeHtml(dataset.description || '')}</p>
       <div class="dataset-hover"><button type="button" class="dataset-info-trigger" aria-describedby="dataset-distribution-popup">Token 分布 <span aria-hidden="true">ⓘ</span></button>
       <div id="dataset-distribution-popup" class="dataset-popover" role="tooltip"><div class="dataset-popover-title"><strong>输入长度分布${
         distribution.length ? '' : ' · 未统计'
       }</strong><span>${distributionCount}</span></div>
       <div class="dataset-histogram">${
         distribution.length
           ? distribution
               .map(
                 (row) =>
                   `<div class="dataset-histogram-row"><span>${escapeHtml(
                     row.range
                   )}</span><span class="dataset-histogram-track" aria-hidden="true"><i style="width:${
                     (row.count / largest) * 100
                   }%"></i></span><span class="dataset-histogram-value">${fmt(row.count, 0)} · ${fmt(
                     row.percentage,
                     2
                   )}%</span></div>`
               )
               .join('')
           : '尚未对全部记录统计 token 长度，暂无全量分布图。本次选中数据的长度筛选仍在测速前完成。'
       }</div>
       <small>${escapeHtml(
         dataset.length_label || 'Kimi K3 token'
       )} · 1K = 1024</small></div></div></div><p>${escapeHtml(scope)}</p><p>${
         dataset.kind === 'public:agentx'
           ? ' QPS 单位可选择会话树或模型请求；活跃树和在途请求分别限流。'
           : dataset.category === 'agent'
             ? ' 条数、QPS和并发按会话计算；逐轮发送原始历史，不执行工具。'
             : ''
       }</p>`
    : '选择已准备的数据集后显示长度分布。公开数据准备方式见 README。';
}
function positionDatasetPopover(event) {
  const trigger = event.target.closest('.dataset-info-trigger');
  if (!trigger) return;
  const rect = trigger.closest('.dataset-summary').getBoundingClientRect();
  const popup = $('#dataset-distribution-popup');
  trigger.parentElement.classList.toggle(
    'opens-up',
    window.innerHeight - rect.bottom < popup.offsetHeight + 16 && rect.top > popup.offsetHeight + 16
  );
}

export function mountDatasetPopover() {
  $('#dataset-info').addEventListener('pointerover', positionDatasetPopover);
  $('#dataset-info').addEventListener('focusin', positionDatasetPopover);
}
