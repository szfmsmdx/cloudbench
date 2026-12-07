import { $, api, toast } from './ui.js';
import { mountNavigation } from './navigation.js';
import { mountWorkspace } from './workspace.js';
import { mountCatalog } from './catalog.js';
import { mountRunForm } from './run-form.js';
import { mountRunMonitor } from './run-monitor.js';
import { mountQuality } from './quality.js';
import { mountAgentX } from './agentx.js';

// Only server-owned catalog data is shared. Form state, history expansion and
// polling cursors belong to their respective views.
let catalog = { targets: [], prices: [], datasets: [], runs: [] };
const getCatalog = () => catalog;
const refreshQuality = mountQuality(getCatalog);
const refreshAgentX = mountAgentX(getCatalog);
const navigation = mountNavigation((name, id) => {
  if (name === 'quality') refreshQuality().catch(showError);
  if (name === 'agentx') refreshAgentX().catch(showError);
  if (name === 'report') {
    $('.report-back').focus({ preventScroll: true });
    $('#result-panel').hidden = true;
    $('#report-state').hidden = false;
    $('#report-state').textContent = '正在读取测试结果…';
    openRun(id).catch((e) => {
      if (location.hash === '#history/' + encodeURIComponent(id)) $('#report-state').textContent = e.message;
    });
  }
});
const openRun = mountRunMonitor({
  getCatalog,
  onFinished: refresh
});
const form = mountRunForm({
  getCatalog,
  async onCreated(id) {
    await refresh();
    navigation.view('report', id);
  }
});
const renderCatalog = mountCatalog({
  getCatalog,
  refresh,
  selectTarget: form.selectTarget,
  selectPrice: form.selectPrice
});
const renderWorkspace = mountWorkspace({
  getCatalog,
  startRun() {
    navigation.view('targets');
    const saved = catalog.targets.length > 0;
    (saved ? $('#run-panel') : $('#target-form')).scrollIntoView({ block: 'start' });
    (saved ? $('#run-target') : $('#target-form').elements.base_url).focus({ preventScroll: true });
  }
});
let preparationTimer;
function showError(e) {
  toast(e.message, true);
}
async function refresh() {
  catalog = await api('/api/state');
  renderWorkspace();
  renderCatalog();
  form.render();
  if ($('#view-quality').classList.contains('active')) refreshQuality().catch(showError);
  clearTimeout(preparationTimer);
  const preparing = catalog.datasets.some(
    (d) => d.preparation && !['complete', 'error'].includes(d.preparation.status)
  );
  if (preparing) preparationTimer = setTimeout(() => refresh().catch(showError), 10000);
}
async function start() {
  await refresh();
  const active = catalog.runs.find((r) => r.status === 'running');
  if (active && location.hash !== '#history/' + encodeURIComponent(active.id)) openRun(active.id).catch(showError);
  navigation.fromHash();
}
start().catch(showError);
