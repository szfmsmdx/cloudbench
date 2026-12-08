import { $, api, dateTime, fmt, metric, setSelectOptions, toast } from './ui.js';

const status = { running: '运行中', stopping: '正在停止', completed: '已完成', cancelled: '已停止', error: '失败' };
const profiles = { smoke: '流程试跑', standard: '正式回放' };
const files = { summary: '汇总 JSON', requests: '逐请求 JSONL', log: '完整日志',
  server_metrics: '服务端原始 JSONL', cache_timeline: '缓存时间序列 JSON' };
const latencyLabels = { time_to_first_token: 'TTFT', inter_token_latency: 'ITL',
  full_response_inter_token_latency: 'TPOT（至响应结束）', request_latency: 'E2E' };
const percentiles = ['p50', 'p90', 'p95', 'p99'];
const percent = value => value == null ? '—' : fmt(value, 2) + '%';
const routes = '/api/agentx';

function uploadArchive(file, status) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('POST', routes + '/import');
    request.responseType = 'json';
    request.setRequestHeader('Content-Type', 'application/zip');
    request.upload.onprogress = e => {
      if (e.lengthComputable) status(`正在上传 ${Math.floor(e.loaded * 100 / e.total)}%`);
    };
    request.upload.onload = () => status('上传完成，正在校验导入包…');
    request.onload = () => {
      if (request.status >= 200 && request.status < 300 && request.response?.id) resolve(request.response);
      else reject(new Error(request.response?.error ||
        (request.status === 413 ? '导入包超过上传大小上限。' : `导入失败（HTTP ${request.status}）`)));
    };
    request.onerror = () => reject(new Error('上传中断，请检查网络后重试。'));
    request.send(file);
  });
}

export function mountAgentX(getCatalog) {
  const form = $('#agentx-form'), controls = form.elements;
  const results = $('#agentx-result'), history = $('#agentx-history');
  const start = form.querySelector('button[type=submit]'), stop = $('#agentx-stop');
  const importButton = $('#agentx-import'), importFile = $('#agentx-import-file'), importStatus = $('#agentx-import-status');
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

  function renderMeasurement(run) {
    const latency = Object.entries(latencyLabels).filter(([key]) => run.latency?.[key]);
    $('#agentx-latency').hidden = latency.length === 0;
    $('#agentx-latency-rows').innerHTML = latency.map(([key, label]) => {
      const row = run.latency[key];
      return '<tr><th scope="row">' + label + '</th>' +
        [...percentiles.map(p => fmt(row[p], 2)), fmt(row.count, 0)].map(v => '<td>' + v + '</td>').join('') + '</tr>';
    }).join('');

    const phases = [['warmup', '预热'], ['profiling', '正式']].filter(([key]) => run.cache_phases?.[key]);
    $('#agentx-cache').hidden = ['running', 'stopping'].includes(run.status);
    $('#agentx-cache-scroll').hidden = !phases.length;
    $('#agentx-cache-note').textContent = run.cache_warning || (phases.length
      ? 'KV 峰值取最高 rank；前缀命中率按已观测区间的 token 增量统计。'
      : '没有采到缓存指标。请检查服务端 /metrics 是否可达。');
    $('#agentx-cache-rows').innerHTML = phases.map(([key, label]) => {
      const phase = run.cache_phases[key], hits = phase.prefix_cache || {};
      const hitText = [['vllm_gpu', 'GPU'], ['sglang_combined', '缓存（未分层）']]
        .filter(([source]) => hits[source]?.hit_pct != null)
        .map(([source, name]) => name + ' ' + percent(hits[source].hit_pct)).join(' / ') || '—';
      return '<tr><th scope="row">' + label + '</th><td>' + percent(phase.kv_cache_usage_pct) + ' / ' +
        percent(phase.kv_cache_rank_peak_pct) + '</td><td>' + hitText + '</td><td>' + fmt(phase.scrapes, 0) + '</td></tr>';
    }).join('');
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
      ...(run.harness_version ? ['Harness ' + run.harness_version] : []),
      ...(run.invalid_reasons || [])].join(' · ');
    stop.hidden = !['running', 'stopping'].includes(run.status);
    stop.disabled = stopped || run.status === 'stopping';
    stop.textContent = run.status === 'stopping' ? '正在停止…' : '停止测试';
    const stats = { ...run.metrics, interactivity_p90: run.interactivity_p90 };
    const cards = [['request_count', '模型请求', '条'],
      ['request_throughput', '请求吞吐', 'req/s'], ['output_token_throughput', '输出吞吐', 'tok/s'],
      ['interactivity_p90', 'P90 交互性', 'tok/s/user', '全响应 TPOT 的 P90 取倒数']];
    if (!Object.keys(run.latency || {}).length) {
      cards.push(['time_to_first_token', 'TTFT P50', 'ms'], ['inter_token_latency', 'ITL P50', 'ms']);
    }
    $('#agentx-metrics').innerHTML = cards.filter(([key]) => stats[key] != null)
      .map(([key, name, unit, foot]) => metric(name, fmt(stats[key], 2), unit, foot || 'Harness · 不含预热')).join('');
    renderMeasurement(run);
    const links = run.artifacts.map(name => {
      const link = document.createElement('a');
      link.className = 'secondary';
      link.href = routes + '/' + encodeURIComponent(run.id) + '/artifacts/' + encodeURIComponent(name);
      link.textContent = files[name] + ' ↓';
      return link;
    });
    if (run.status === 'completed') {
      const bundle = document.createElement('a');
      bundle.className = 'secondary';
      bundle.href = routes + '/' + encodeURIComponent(run.id) + '/archive';
      bundle.textContent = '下载导入包 ↓';
      links.push(bundle);
    }
    $('#agentx-artifacts').replaceChildren(...links);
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
  importButton.addEventListener('click', () => importFile.click());
  importFile.addEventListener('change', async () => {
    const file = importFile.files[0];
    importFile.value = '';
    if (!file || importButton.disabled) return;
    const say = message => {
      if (importStatus.textContent !== message) importStatus.textContent = message;
    };
    importButton.disabled = true;
    say('正在上传导入包…');
    try {
      const receipt = await uploadArchive(file, say);
      selected = receipt.id;
      say(receipt.imported ? '已导入记录。' : '这条记录已存在，未覆盖。');
    } catch (error) {
      say(error.message);
      return;
    } finally { importButton.disabled = false; }
    try {
      await refresh();
      if ($('#view-agentx').classList.contains('active')) $('#agentx-title').focus();
    } catch (error) { toast(`记录已保存，刷新列表失败：${error.message}`, true); }
  });
  return () => {
    setSelectOptions(controls.target_id,
      getCatalog().targets.filter(t => t.protocol === 'openai' && t.endpoint_url),
      '请选择端点', t => t.name + ' · ' + t.model);
    return refresh();
  };
}
