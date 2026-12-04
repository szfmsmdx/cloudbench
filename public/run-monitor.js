import { $, api, toast } from './ui.js';
import { renderRun } from './results.js';
export function mountRunMonitor({ getCatalog, onFinished }) {
  let timer,
    watchVersion = 0,
    selection = 0,
    selectedRun;
  async function open(id) {
    const version = ++selection;
    const base = `/api/runs/${encodeURIComponent(id)}`,
      stale = () => version !== selection;
    let cursors = {},
      samples = [],
      timeline = [],
      failures = 0;
    const known = getCatalog().runs.find((r) => r.id === id);
    function show(data, live) {
      if (stale() || location.hash !== '#history/' + encodeURIComponent(id)) return;
      selectedRun = data.run;
      $('#report-state').hidden = true;
      renderRun(data, live);
    }
    if (known?.status !== 'running') {
      const data = await api(base);
      if (stale()) return;
      if (data.run.status !== 'running') {
        show(data, false);
        return;
      }
    }
    // Selecting an archived report changes what is rendered, not which run owns the slot.
    clearTimeout(timer);
    const watch = ++watchVersion;
    async function poll() {
      const query = new URLSearchParams();
      if (cursors.sample != null) query.set('after_sample', cursors.sample);
      if (cursors.tick != null) query.set('after_tick', cursors.tick);
      const d = await api(`${base}/progress${query.size ? '?' + query : ''}`);
      if (watch !== watchVersion) return;
      if (d.run.status !== 'running') {
        await Promise.all([
          stale() ? null : api(base).then((data) => show(data, false)),
          onFinished()
        ]);
        return;
      }
      // Only appended completion records, never a full run payload on a live poll.
      samples = cursors.sample == null ? d.samples : [...samples, ...d.samples].slice(-40);
      timeline = cursors.tick == null ? d.timeline : [...timeline, ...d.timeline].slice(-120);
      cursors = { ...d.cursors };
      // If arrivals exceed a page per poll, jump back to the current tail next time.
      if (query.has('after_sample') && d.samples.length === 40) cursors.sample = null;
      if (query.has('after_tick') && d.timeline.length === 120) cursors.tick = null;
      show({ ...d, samples, timeline }, true);
      failures = 0;
      timer = setTimeout(tick, 1000);
    }
    async function tick() {
      try {
        await poll();
      } catch (e) {
        if (watch !== watchVersion) return;
        if (++failures === 1) toast(e.message, true);
        if (!stale() && location.hash === '#history/' + encodeURIComponent(id) && failures >= 3) {
          const message = $('#result-panel').hidden ? $('#report-state') : $('#result-note');
          message.textContent = '暂时无法读取测试状态，连接恢复后将自动更新。';
        }
        timer = setTimeout(tick, Math.min(10000, failures * 2000));
      }
    }
    await tick();
  }
  for (const action of ['stop', 'cancel']) {
    const button = $('#' + action + '-run');
    button.addEventListener('click', async () => {
      const id = selectedRun?.id, version = selection;
      if (
        !id ||
        (action === 'cancel' &&
          !confirm('立即终止？在途请求不会等待完成。若要保留这些结果，请选择“停止新发请求”。'))
      )
        return;
      button.disabled = true;
      try {
        await api(`/api/runs/${id}/${action}`, { method: 'POST' });
        toast(action === 'stop' ? '已请求停止新发，等待在途请求收尾。' : '已请求立即终止。');
        if (version === selection && selectedRun?.status === 'running') await open(id);
      } catch (e) {
        toast(e.message, true);
      } finally {
        button.disabled = false;
      }
    });
  }
  return open;
}
