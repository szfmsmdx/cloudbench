let agentxCurrent = null;
let agentxTimer = null;
async function agentxLoad(id) {
  clearTimeout(agentxTimer);
  agentxCurrent = id;
  const run = await api(`/api/agentx/${id}`);
  $('#agentx-status').textContent = run.mode === 'official'
    ? `${run.status} · 会话树并发 ${run.concurrency} · 轨迹 ${run.entries} · 已完成请求 ${run.completed_requests || 0} · 测量时长 ${run.duration} 秒 · ${run.error || run.note}`
    : `${run.status} · 已发 ${run.sent}/${run.request_limit} · 成功 ${run.samples.filter(s => s.status === 'success').length} · ${run.error || run.note}`;
  $('#agentx-result').textContent = (run.mode === 'official' ? (run.metrics?.length ? 'SGLang 实时指标\n' + run.metrics.join('\n') + '\n\nHarness 日志\n' : '') : JSON.stringify(run.samples, null, 2) + '\n') + (run.log_tail || '');
  $('#agentx-stop').hidden = run.status !== 'running';
  if (run.status === 'running') agentxTimer = setTimeout(() => agentxLoad(id).catch(e => toast(e.message, true)), 2000);
}
async function agentxRefresh() {
  const data = await api('/api/state');
  setSelectOptions($('#agentx-target'), data.targets, '请选择端点', t => `${t.name} · ${t.model}`);
  const history = await api('/api/agentx');
  $('#agentx-history').replaceChildren(...history.runs.map(run => {
    const button = document.createElement('button');
    button.className = 'ghost';
    button.textContent = `${dateTime(run.started_at)} · ${run.target_name} · ${run.status}`;
    button.onclick = () => agentxLoad(run.id).catch(e => toast(e.message, true));
    return button;
  }));
  if (!agentxCurrent && history.runs.length) await agentxLoad(history.runs[0].id);
}
$('#agentx-form').addEventListener('submit', async event => {
  event.preventDefault();
  try {
    const result = await api('/api/agentx', {method:'POST', body:JSON.stringify({target_id:$('#agentx-target').value, tokenizer:$('#agentx-tokenizer').value, mode:$('#agentx-mode').value, concurrency:Number($('#agentx-concurrency').value), duration:Number($('#agentx-duration').value), entries:Number($('#agentx-entries').value), request_count:Number($('#agentx-count').value)})});
    await agentxLoad(result.id);
    await agentxRefresh();
  } catch (e) { toast(e.message, true); }
});
$('#agentx-stop').onclick = async () => {
  try { await api(`/api/agentx/${agentxCurrent}/cancel`, {method:'POST'}); await agentxLoad(agentxCurrent); }
  catch (e) { toast(e.message, true); }
};
agentxRefresh().catch(e => toast(e.message, true));
$('#agentx-mode').addEventListener('change', () => {
  const official = $('#agentx-mode').value === 'official';
  $('#agentx-official-fields').hidden = !official;
  $('#agentx-smoke-fields').hidden = official;
});
