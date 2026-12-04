import { $, api, toast } from './ui.js';
import { renderRun } from './results.js';
export function mountRunMonitor({ getCatalog, onFinished, showResults }) {
  let timer,
    selection = 0,
    selectedRun;
  async function open(id, navigate = true) {
    clearTimeout(timer);
    const version = ++selection;
    const base = `/api/runs/${encodeURIComponent(id)}`,
      stale = () => version !== selection;
    let cursors = {},
      samples = [],
      timeline = [],
      failures = 0;
    const known = getCatalog().runs.find((r) => r.id === id);
    function show(data, live) {
      if (stale()) return;
      selectedRun = data.run;
      renderRun(data, live);
      if (navigate) {
        showResults();
        navigate = false;
      }
    }
    async function poll() {
      const query = new URLSearchParams();
      if (cursors.sample != null) query.set('after_sample', cursors.sample);
      if (cursors.tick != null) query.set('after_tick', cursors.tick);
      const d = await api(`${base}/progress${query.size ? '?' + query : ''}`);
      if (stale()) return;
      if (d.run.status !== 'running') {
        show(await api(base), false);
        if (!stale()) await onFinished();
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
        if (stale()) return;
        toast(e.message, true);
        if (++failures < 3) timer = setTimeout(tick, 2000);
        else
          $('#result-note').textContent = '实时更新已暂停。可从测试记录重新打开；测试仍在服务端运行。';
      }
    }
    if (known && known.status !== 'running') {
      show(await api(base), false);
      return;
    }
    await poll();
  }
  for (const action of ['stop', 'cancel']) {
    const button = $('#' + action + '-run');
    button.addEventListener('click', async () => {
      const id = selectedRun?.id;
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
        await open(id, false);
      } catch (e) {
        toast(e.message, true);
      } finally {
        button.disabled = false;
      }
    });
  }
  return open;
}
