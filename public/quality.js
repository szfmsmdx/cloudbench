import { $, api, fmt, setSelectOptions, toast } from './ui.js';
import { renderQualityHistory, renderQualityResult } from './quality-result.js';
export function mountQuality(getCatalog) {
  let qualityCurrent = null;
  let history = [];
  let historyTimer;
  let qualityPoll = null;
  let version = 0;
  let ready = false;
  let busy = false;
  let submitting = false;
  const startButton = $('#quality-form button[type=submit]');
  function updateStartButton() {
    const hasTargets = getCatalog().targets.length > 0;
    const targetId = $('#quality-target').value;
    startButton.disabled = !ready || busy || submitting || !targetId;
    if (!hasTargets && ready && !busy) {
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

  // Only poll the list separately when inspecting a different, finished evaluation.
  function scheduleHistory() {
    clearTimeout(historyTimer);
    if (!qualityCurrent || !history.some((r) => r.status === 'running' && r.id !== qualityCurrent))
      return;
    historyTimer = setTimeout(() => {
      if ($('#view-quality').classList.contains('active'))
        refreshQuality().catch((e) => toast(e.message, true));
    }, 2000);
  }

  async function refreshQuality() {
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
    let data;
    try {
      data = await api('/api/quality');
    } catch (error) {
      ready = false;
      startButton.disabled = true;
      $('#quality-ready').textContent = '评测状态读取失败：' + error.message;
      if (!qualityCurrent) $('#quality-history').textContent = '跑分记录读取失败。';
      throw error;
    }
    ready = data.ready;
    busy =
      state.runs.some((r) => r.status === 'running') || data.runs.some((r) => r.status === 'running');
    history = data.runs;
    renderQualityHistory(history, qualityCurrent);
    qualityEstimate();
    scheduleHistory();
    if (!qualityCurrent && data.runs.length) await loadQuality(data.runs[0].id);
  }

  async function loadQuality(id) {
    const thisVersion = ++version;
    clearTimeout(qualityPoll);
    const run = await api(`/api/quality/${encodeURIComponent(id)}`);
    if (thisVersion !== version) return;
    qualityCurrent = id;
    const focusId = document.activeElement.closest('[data-quality-run]')?.dataset.qualityRun;
    history = history.map((item) =>
      item.id === run.id ? { ...item, status: run.status, summary: run.summary } : item
    );
    renderQualityHistory(history, id);
    if (focusId)
      $('#quality-history')
        .querySelector(`[data-quality-run="${CSS.escape(focusId)}"]`)
        ?.focus({ preventScroll: true });
    renderQualityResult(run);
    if (run.status === 'running')
      qualityPoll = setTimeout(async () => {
        try {
          await loadQuality(id);
          if ($('#quality-cancel').hidden) await refreshQuality();
        } catch (e) {
          toast(e.message, true);
        }
      }, 2000);
    else scheduleHistory();
  }

  $('#quality-form').addEventListener('input', qualityEstimate);
  $('#quality-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    if (startButton.disabled) return;
    submitting = true;
    updateStartButton();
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
      qualityCurrent = run.id;
      await loadQuality(run.id);
      await refreshQuality();
      $('#quality-title').focus();
    } catch (e) {
      toast(e.message, true);
    } finally {
      submitting = false;
      updateStartButton();
    }
  });
  $('#quality-cancel').addEventListener('click', async () => {
    try {
      await api(`/api/quality/${qualityCurrent}/cancel`, { method: 'POST' });
      await loadQuality(qualityCurrent);
      await refreshQuality();
    } catch (e) {
      toast(e.message, true);
    }
  });
  $('#quality-history').addEventListener('click', (event) => {
    const button = event.target.closest('[data-quality-run]');
    if (button)
      loadQuality(button.dataset.qualityRun)
        .then(() => {
          if (qualityCurrent === button.dataset.qualityRun) $('#quality-title').focus();
        })
        .catch((e) => toast(e.message, true));
  });

  return refreshQuality;
}
