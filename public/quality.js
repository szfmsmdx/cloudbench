import { $, api, fmt, setSelectOptions, toast } from './ui.js';
import { renderQualityHistory, renderQualityResult } from './quality-result.js';

// Separate responses can arrive out of order. A run never reopens or loses completed answers.
function latestSummary(known, incoming) {
  if (known && incoming.status === 'running' &&
      (known.status !== 'running' || known.summary.completed > incoming.summary.completed)) return known;
  return incoming;
}

export function mountQuality(getCatalog) {
  let qualityCurrent = null;
  let history = [];
  let historyTimer;
  let qualityPoll = null;
  let version = 0;
  let listVersion = 0;
  let listLoading = false;
  let listFailures = 0;
  let listError = '';
  let ready = null;
  let submitting = false;
  const startButton = $('#quality-form button[type=submit]');
  function updateStartButton() {
    const hasTargets = getCatalog().targets.length > 0;
    const targetId = $('#quality-target').value;
    const busy = getCatalog().runs.some(r => r.status === 'running') || history.some(r => r.status === 'running');
    startButton.disabled = !ready || !!listError || busy || submitting || !targetId;
    if (listError) {
      $('#quality-ready').textContent = '评测状态读取失败，将自动重试：' + listError;
    } else if (ready == null) {
      $('#quality-ready').textContent = '正在读取评测状态…';
    } else if (!hasTargets && ready && !busy) {
      $('#quality-ready').innerHTML = '请先<a href="#targets" data-view="targets">添加模型端点</a>。';
    } else {
      $('#quality-ready').textContent = !ready
        ? '数据未准备，请管理员运行 python -m pybench.gpqa。'
        : submitting
          ? '正在提交评测…'
          : busy
            ? '有测试正在运行，结束后可开始新评测。'
            : !targetId
              ? '请选择模型端点。'
              : '全量 198 题，每题独立请求一次。';
    }
  }

  function qualityEstimate() {
    const form = $('#quality-form');
    const state = getCatalog();
    const native =
      state.targets.find((t) => t.id === form.elements.target_id.value)?.protocol === 'anthropic';
    form.elements.thinking_mode.disabled = native;
    form.elements.reasoning_effort.disabled = native || form.elements.thinking_mode.value === 'chat';
    $('#quality-thinking-note').textContent = native
      ? 'Anthropic 端点按服务默认思考设置作答；不发送 OpenAI 聊天模板参数。'
      : '每题上限包含推理 token。输出截断计为未答对。';
    const count = 198;
    const budget = count * Number(form.elements.max_tokens.value);
    const price = state.prices.find((p) => p.id === form.elements.price_id.value);
    $('#quality-estimate').textContent =
      budget > 0
        ? `总输出上限 ${fmt(budget, 0)} tokens。` +
          (price
            ? `按所选报价，输出最多 ${fmt((budget * price.output_price) / 1e6, 4)} ${
                price.currency
              }，另计输入费用。`
            : '未选价格，不估算费用。')
        : '';
    updateStartButton();
  }

  // One timer owns list retries, including when no evaluation is running.
  function scheduleHistory() {
    if (!listFailures && !history.some((r) => r.status === 'running' && r.id !== qualityCurrent)) {
      clearTimeout(historyTimer);
      historyTimer = null;
      return;
    }
    if (listLoading || historyTimer != null) return;
    historyTimer = setTimeout(() => {
      historyTimer = null;
      if ($('#view-quality').classList.contains('active'))
        refreshQuality().catch((e) => toast(e.message, true));
    }, Math.min(10000, 2000 * Math.max(1, listFailures)));
  }

  async function refreshQuality() {
    const request = ++listVersion;
    const state = getCatalog();
    setSelectOptions(
      $('#quality-target'),
      state.targets,
      '请选择端点',
      (t) => `${t.name} · ${t.model}${t.has_key ? '' : ' · 未设置密钥'}`
    );
    setSelectOptions(
      $('#quality-price'),
      state.prices,
      '不估算费用（仍记录 token 用量）',
      (p) => `${p.provider} / ${p.model} · ${p.currency}`
    );
    clearTimeout(historyTimer);
    historyTimer = null;
    listLoading = true;
    let data;
    try {
      data = await api('/api/quality');
    } catch (error) {
      if (request !== listVersion) return;
      listLoading = false;
      listFailures++;
      listError = error.message;
      updateStartButton();
      if (!qualityCurrent) $('#quality-history').textContent = '跑分记录读取失败。';
      scheduleHistory();
      return;
    }
    if (request !== listVersion) return;
    listLoading = false;
    listFailures = 0;
    listError = '';
    ready = data.ready;
    const known = new Map(history.map(r => [r.id, r]));
    history = data.runs.map(r => latestSummary(known.get(r.id), r));
    const selected = known.get(qualityCurrent);
    if (selected && !history.some(r => r.id === qualityCurrent)) history.unshift(selected);
    renderQualityHistory(history, qualityCurrent);
    qualityEstimate();
    scheduleHistory();
    if (!qualityCurrent && data.runs.length) await loadQuality(data.runs[0].id);
  }

  async function loadQuality(id) {
    const thisVersion = ++version;
    clearTimeout(qualityPoll);
    if (id !== qualityCurrent) $('#quality-result').hidden = true;
    qualityCurrent = id;
    let failures = 0;
    async function read() {
      let run;
      try {
        run = await api(`/api/quality/${encodeURIComponent(id)}`);
      } catch (error) {
        if (thisVersion !== version) return false;
        if (++failures === 1) toast('跑分详情读取失败，将自动重试：' + error.message, true);
        qualityPoll = setTimeout(read, Math.min(10000, 2000 * failures));
        return false;
      }
      if (thisVersion !== version) return false;
      failures = 0;
      const previous = history.find(r => r.id === id);
      const { samples, ...summary } = run;
      if (latestSummary(previous, summary) !== summary) {
        // The list already observed a later point. Read the matching full detail.
        qualityPoll = setTimeout(read, 2000);
        return false;
      }
      const focusId = document.activeElement.closest('[data-quality-run]')?.dataset.qualityRun;
      history = previous ? history.map(item => item.id === id ? summary : item) : [summary, ...history];
      renderQualityHistory(history, id);
      if (focusId)
        $('#quality-history')
          .querySelector(`[data-quality-run="${CSS.escape(focusId)}"]`)
          ?.focus({ preventScroll: true });
      renderQualityResult(run);
      updateStartButton();
      if (run.status === 'running') qualityPoll = setTimeout(read, 2000);
      if (run.status !== 'running' && previous?.status === 'running' && !listLoading)
        refreshQuality().catch((e) => toast(e.message, true));
      else scheduleHistory();
      return true;
    }
    return read();
  }

  $('#quality-form').addEventListener('input', qualityEstimate);
  $('#quality-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    if (startButton.disabled) return;
    submitting = true;
    updateStartButton();
    const selection = version;
    try {
      const data = Object.fromEntries(new FormData(event.currentTarget));
      const thinkingMode = data.thinking_mode || 'thinking';
      if (!event.currentTarget.elements.thinking_mode.disabled)
        data.chat_template_kwargs =
          thinkingMode === 'chat'
            ? { enable_thinking: false }
            : { thinking_mode: 'thinking', reasoning_effort: Number(data.reasoning_effort || 75) };
      data.concurrency = Number(data.concurrency || 16);
      delete data.thinking_mode;
      delete data.reasoning_effort;
      const target = getCatalog().targets.find((t) => t.id === data.target_id);
      if (target && !target.has_key) toast('若端点需要认证，请先在模型端点中设置密钥');
      const run = await api('/api/quality', { method: 'POST', body: JSON.stringify(data) });
      if (selection === version && await loadQuality(run.id) && qualityCurrent === run.id)
        $('#quality-title').focus();
      await refreshQuality();
    } catch (e) {
      toast(e.message, true);
    } finally {
      submitting = false;
      updateStartButton();
    }
  });
  $('#quality-cancel').addEventListener('click', async () => {
    const id = qualityCurrent, selection = version;
    const button = $('#quality-cancel');
    button.disabled = true;
    try {
      await api(`/api/quality/${encodeURIComponent(id)}/cancel`, { method: 'POST' });
      if (selection === version) await loadQuality(id);
      await refreshQuality();
    } catch (e) {
      toast(e.message, true);
    } finally {
      button.disabled = false;
    }
  });
  $('#quality-history').addEventListener('click', (event) => {
    const button = event.target.closest('[data-quality-run]');
    if (button)
      loadQuality(button.dataset.qualityRun)
        .then((loaded) => {
          if (loaded && qualityCurrent === button.dataset.qualityRun) $('#quality-title').focus();
        })
        .catch((e) => toast(e.message, true));
  });

  return refreshQuality;
}
