import { $, api, dateTime, fmt, metric, setSelectOptions, toast } from './ui.js';

const status = { running: '运行中', stopping: '正在停止', completed: '已完成', cancelled: '已停止', error: '失败' };
const profiles = { smoke: '流程试跑', standard: '正式回放' };
const files = { summary: '汇总 JSON', requests: '逐请求 JSONL', log: '完整日志' };
const routes = '/api/agentx';

export function mountAgentX(getCatalog) {
  const form = $('#agentx-form'), controls = form.elements;
  const results = $('#agentx-result'), history = $('#agentx-history');
  const start = form.querySelector('button[type=submit]'), stop = $('#agentx-stop');
  let selected = null, snapshot, timer, fetching = 0, submitting = false, stopped = false, historyVersion;

  function enable() {
    start.disabled = submitting || !snapshot?.ready || snapshot.busy || !controls.target_id.value;
    $('#agentx-ready').textContent = submitting ? '正在提交…' : !snapshot ? '正在读取 Harness 状态…'
      : !snapshot.ready ? '服务器未安装 AgentX Harness。'
      : snapshot.busy ? '有测试正在运行，结束后可开始新回放。'
      : controls.target_id.options.length === 1
        ? '请先到「模型端点」验证 OpenAI 端点。' : '';
  }

  function renderHistory(runs) {
    const version = JSON.stringify([selected, runs.map(run => [run.id, run.status])]);
    if (version === historyVersion) return;
    historyVersion = version;
    const grid = document.createElement('div');
    grid.className = 'quality-history-grid';
    for (const run of runs) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'quality-history-card';
      button.setAttribute('aria-pressed', String(run.id === selected));
      button.classList.toggle('is-selected', run.id === selected);
      const title = document.createElement('strong'), detail = document.createElement('small');
      title.textContent = run.target_name;
      detail.textContent = [profiles[run.profile], status[run.status], dateTime(run.started_at)].join(' · ');
      button.append(title, detail);
      button.onclick = () => {
        selected = run.id;
        refresh().then(() => $('#agentx-title').focus()).catch(showError);
      };
      grid.append(button);
    }
    if (!runs.length) {
      const empty = document.createElement('p');
      empty.className = 'quality-empty';
      empty.textContent = '还没有 AgentX 测试。';
      history.replaceChildren(empty);
    } else history.replaceChildren(grid);
  }

  function render(run) {
    results.hidden = false;
    $('#agentx-title').textContent = run.target_name + ' · 回放结果';
    $('#agentx-progress').textContent = [status[run.status], run.error, dateTime(run.started_at)].filter(Boolean).join(' · ');
    const mode = run.profile === 'smoke' ? '流程试跑，不作正式成绩' :
      run.submission_valid === true ? 'Harness 校验通过' :
      run.submission_valid === false ? '未通过 Harness 校验' : '暂无 Harness 校验结果';
    $('#agentx-method').textContent = [mode, run.concurrency + ' 棵活跃树', run.duration_s + ' 秒发压',
      run.dataset === '256k' ? 'WEKA 062126 · 256K' : 'WEKA 062126 · 原长',
      ...(run.invalid_reasons || [])].join(' · ');
    stop.hidden = !['running', 'stopping'].includes(run.status);
    stop.disabled = stopped || run.status === 'stopping';
    stop.textContent = run.status === 'stopping' ? '正在停止…' : '停止测试';
    const stats = run.metrics || {};
    const cards = [['request_count', '模型请求', '条'],
      ['request_throughput', '请求吞吐', 'req/s'], ['output_token_throughput', '输出吞吐', 'tok/s'],
      ['time_to_first_token', 'TTFT P50', 'ms'], ['inter_token_latency', 'ITL P50', 'ms']];
    $('#agentx-metrics').innerHTML = cards.filter(([key]) => stats[key] != null)
      .map(([key, name, unit]) => metric(name, fmt(stats[key], 2), unit, 'Harness · 不含预热')).join('');
    $('#agentx-artifacts').replaceChildren(...run.artifacts.map(name => {
      const link = document.createElement('a');
      link.className = 'secondary';
      link.href = routes + '/' + encodeURIComponent(run.id) + '/artifacts/' + encodeURIComponent(name);
      link.textContent = files[name] + ' ↓';
      return link;
    }));
    $('#agentx-log').textContent = run.log_tail?.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, '') || 'Harness 尚未输出日志。';
  }

  function showError(error) {
    $('#agentx-ready').textContent = error.message;
    toast(error.message, true);
  }

  async function refresh() {
    clearTimeout(timer);
    if (!$('#view-agentx').classList.contains('active')) return;
    const current = ++fetching;
    try {
      const next = await api(routes);
      if (current !== fetching) return;
      snapshot = next;
      selected ||= next.active_id || next.runs[0]?.id;
      enable();
      renderHistory(next.runs);
      if (selected) {
        const detail = await api(routes + '/' + encodeURIComponent(selected));
        if (current === fetching) render(detail);
      }
    } finally {
      if (current === fetching && snapshot?.busy) {
        timer = setTimeout(() => refresh().catch(showError), 2500);
      }
    }
  }

  controls.target_id.addEventListener('change', () => {
    const model = getCatalog().targets.find(t => t.id === controls.target_id.value)?.model || '';
    if (!controls.tokenizer.value || controls.tokenizer.value === controls.tokenizer.dataset.autofill) {
      const tokenizer = /^[\w.-]+\/[\w.-]+$/.test(model) ? model : '';
      controls.tokenizer.value = controls.tokenizer.dataset.autofill = tokenizer;
    }
    enable();
  });
  controls.profile.addEventListener('change', () => {
    const smoke = controls.profile.value === 'smoke';
    controls.concurrency.max = smoke ? 8 : 256;
    Object.assign(controls.duration_s, { min: smoke ? 10 : 900, max: smoke ? 300 : 86400, value: smoke ? 60 : 3600 });
    $('#agentx-profile-note').textContent = smoke ? '试跑最多加载 8 条轨迹，只验证流程，不作为正式成绩。'
      : '发压时长不含数据准备、预热和排空。正式横比时固定语料、配置和服务上下文。';
  });
  form.addEventListener('submit', async e => {
    e.preventDefault();
    submitting = true;
    enable();
    try {
      const created = await api(routes, { method: 'POST', body: JSON.stringify(Object.fromEntries(new FormData(form))) });
      selected = created.id;
      await refresh();
      $('#agentx-title').focus();
    } catch (error) { showError(error); }
    finally { submitting = false; enable(); }
  });
  stop.addEventListener('click', async () => {
    stopped = stop.disabled = true;
    try {
      await api(routes + '/' + encodeURIComponent(selected) + '/stop', { method: 'POST' });
      await refresh();
    } catch (error) { showError(error); stop.disabled = false; }
    finally { stopped = false; }
  });
  return () => {
    setSelectOptions(controls.target_id,
      getCatalog().targets.filter(t => t.protocol === 'openai' && t.endpoint_url),
      '请选择端点', t => t.name + ' · ' + t.model);
    return refresh();
  };
}
