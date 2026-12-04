import { $, api, fmt, setSelectOptions, toast } from './ui.js';
import { mountDatasetPopover, renderDatasetInfo } from './dataset-info.js';

function runPayload(form, dataset) {
  const data = Object.fromEntries(new FormData(form));
  if (!Number.isSafeInteger(Number(data.request_count)) || Number(data.request_count) < 1) {
    throw new Error('请填写本次测试条数或 Agent 会话数，不能留空运行全量');
  }
  if (data.dataset_id === 'public:open-swe') {
    throw new Error('Open-SWE 已从网页测试选项中移除，请选择其他数据集');
  }
  if (!form.elements.include_usage.disabled) data.include_usage = form.elements.include_usage.checked;
  data.ignore_eos = form.elements.ignore_eos.checked;
  data.require_full_baseline = form.elements.require_full_baseline.checked;
  data.collect_engine_tpot = form.elements.collect_engine_tpot.checked;
  const tree = dataset?.kind === 'public:agentx';
  if (tree) {
    data.session_count = Number(data.request_count);
    // The shared API requires a fallback output limit. AgentX overrides it for each turn.
    data.max_tokens = 128;
    delete data.request_count;
    delete data.concurrency;
    delete data.max_active_sessions;
    delete data.max_inflight_requests;
    if (data.mode === 'async') {
      data.max_active_sessions = Number(form.elements.max_active_sessions.value);
      data.max_inflight_requests = Number(form.elements.max_inflight_requests.value);
    }
  } else {
    delete data.max_active_sessions;
    delete data.max_inflight_requests;
    delete data.agentx_request_limit;
    delete data.agentx_qps_scope;
  }
  for (const key of ['duration_s', 'drain_timeout_s']) {
    if (data[key] === '') delete data[key];
    else data[key] = Number(data[key]);
  }
  data.max_input_tokens = Number(data.context_limit_k) * 1024;
  delete data.context_limit_k;
  return data;
}

export function mountRunForm({ getCatalog, onCreated }) {
  const form = $('#run-form');
  let submitting = false;
  const selectedDataset = () =>
    getCatalog().datasets.find((d) => d.id === form.elements.dataset_id.value);
  function updateDataset() {
    renderDatasetInfo(selectedDataset());
    renderMode();
  }
  function render() {
    const state = getCatalog();
    setSelectOptions(
      $('#run-target'),
      state.targets,
      state.targets.length ? '请选择端点' : '请先添加端点',
      (t) => `${t.name} · ${t.model}`
    );
    setSelectOptions(
      $('#run-price'),
      state.prices,
      '不计算 token 费用',
      (p) => `${p.provider} / ${p.model} · ${p.currency}`
    );
    const selectableDatasets = state.datasets.filter((d) => d.kind !== 'public:open-swe');
    setSelectOptions(
      $('#run-dataset'),
      selectableDatasets,
      '请选择数据集',
      (d) =>
        `${d.name} · ${
          d.ready === false
            ? d.preparation && d.preparation.status !== 'error'
              ? `下载中 ${d.preparation.files_done || 0} 文件`
              : '未准备'
            : `${d.item_count} ${
                d.format === 'raw-source-v1'
                  ? d.category === 'agent'
                    ? '个会话记录'
                    : '条原始记录'
                  : d.unit || '样本'
              }${d.kind?.startsWith('public:') && !d.complete ? '（未完整）' : ''}`
        }`
    );
    if (!$('#run-dataset').value)
      $('#run-dataset').value = selectableDatasets.find((d) => d.ready !== false)?.id || '';
    updateDataset();
  }
  function renderMode() {
    const { targets, runs } = getCatalog(),
      dataset = selectedDataset();
    const isAsync = form.elements.mode.value === 'async',
      agent = dataset?.category === 'agent',
      agentx = dataset?.kind === 'public:agentx';
    $('#async-fields').hidden = !isAsync;
    $('#legacy-concurrency').hidden = agentx;
    $('#agentx-limits').hidden = !isAsync || !agentx;
    for (const el of $('#agentx-limits').querySelectorAll('input')) el.disabled = !isAsync || !agentx;
    form.elements.concurrency.disabled = !isAsync || agentx;
    form.elements.request_rate.disabled = !isAsync;
    form.elements.agentx_qps_scope.disabled = !agentx || !isAsync;
    form.elements.agentx_request_limit.disabled = !agentx;
    const target = targets.find((t) => t.id === form.elements.target_id.value);
    const native = target?.protocol === 'anthropic';
    const unsupported = native && agentx;
    const output = form.elements.ignore_eos;
    if (!output.disabled) output.dataset.preference = String(output.checked);
    output.disabled = native || agentx;
    output.checked = native ? false : agentx ? true : output.dataset.preference !== 'false';
    const note = $('#protocol-note');
    note.hidden = !native && !agentx;
    note.textContent = unsupported
      ? 'AgentX 需要按轨迹定长输出。请选择支持 ignore_eos 的 OpenAI 兼容端点。'
      : native
        ? 'Anthropic 不转发 ignore_eos；输出可自然结束，用量由协议原生上报。'
        : agentx
          ? 'AgentX 按每一轮的轨迹长度请求输出，需转发 ignore_eos。'
          : '';
    form.elements.include_usage.disabled = native;
    form.elements.include_usage.closest('label').hidden = native;
    form.elements.max_tokens.disabled = agentx;
    const running = runs.some((r) => r.status === 'running');
    if (!submitting) $('#run-button').disabled = !target || unsupported || running;
    $('#run-action-note').textContent = !targets.length
      ? '先在上方添加端点，再运行测试。'
      : !target
        ? '请先选择本次测试的目标端点。'
        : running
          ? '已有测试运行中，请等待结束后再开始。'
          : unsupported
            ? note.textContent
            : '真实请求可能产生费用；建议先用少量请求试跑。';
    $('#agentx-qps-scope').hidden = !isAsync || !agentx;
    form.elements.max_tokens.closest('label').hidden = agentx;
    const perSession = agentx ? form.elements.agentx_qps_scope.value !== 'request' : agent;
    $('#rate-label').textContent = '目标到达速率 / ' + (perSession ? '会话每秒' : '请求每秒');
    $('#traffic-note').textContent = isAsync
      ? agentx
        ? `QPS 按${
            $('#run-form').elements.agentx_qps_scope.value === 'request' ? '模型请求' : '会话树启动'
          }计算。活跃会话树与在途模型请求分别限流。`
        : `QPS按${agent ? '会话启动' : '请求'}计算；QPS=0尽快发起。最大并发留空不限制；填写后限制${
            agent ? '活跃会话数，同会话逐轮等待完成' : '在途请求数'
          }。${agent ? '同会话始终逐轮执行。' : ''}`
      : `同步模式串行发送${agent ? '会话，同会话逐轮回放' : '请求'}，不设置目标 QPS。`;
    document
      .querySelectorAll('.mode-choice')
      .forEach((el) => el.classList.toggle('selected', el.querySelector('input').checked));
  }
  $('#run-dataset').addEventListener('change', () => {
    const ctx = $('#run-form').elements.context_limit_k,
      dataset = $('#run-dataset').value;
    if (dataset === 'public:agentx-ds1017') ctx.value = Math.max(1024, Number(ctx.value));
    else if (dataset === 'public:agentx') ctx.value = Math.max(256, Number(ctx.value));
    updateDataset();
  });
  document
    .querySelectorAll('input[name="mode"]')
    .forEach((el) => el.addEventListener('change', renderMode));
  $('#run-form').elements.agentx_qps_scope.addEventListener('change', renderMode);
  $('#run-target').addEventListener('change', renderMode);
  $('#run-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector('button[type="submit"]');
    const label = button.innerHTML;
    submitting = true;
    button.disabled = true;
    button.textContent = '准备本次数据…';
    try {
      const data = runPayload(form, selectedDataset());
      const run = await api('/api/runs', { method: 'POST', body: JSON.stringify(data) });
      await onCreated(run.id);
      toast('测试已开始');
    } catch (e) {
      toast(e.message, true);
    } finally {
      submitting = false;
      button.innerHTML = label;
      renderMode();
    }
  });
  mountDatasetPopover();
  renderMode();
  return {
    render,
    selectTarget(id, scroll = false) {
      form.elements.target_id.value = id;
      renderMode();
      if (scroll) $('#run-panel').scrollIntoView({ block: 'start' });
    },
    selectPrice(id) {
      form.elements.price_id.value = id;
    }
  };
}
