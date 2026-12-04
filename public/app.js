import { $, api, toast } from './ui.js';
import { mountNavigation } from './navigation.js';
import { mountWorkspace } from './workspace.js';
import { mountCatalog } from './catalog.js';
import { mountRunForm } from './run-form.js';
import { mountRunMonitor } from './run-monitor.js';
import { mountQuality } from './quality.js';

// Only server-owned catalog data is shared. Form state, history expansion and
// polling cursors belong to their respective views.
let catalog = { targets: [], prices: [], datasets: [], runs: [] };
const getCatalog = () => catalog;
const refreshQuality = mountQuality(getCatalog);
const navigation = mountNavigation((name) => {
  if (name === 'quality') refreshQuality().catch(showError);
});
const openRun = mountRunMonitor({
  getCatalog,
  onFinished: refresh,
  showResults() {
    navigation.view('targets');
    $('#result-panel').scrollIntoView({ block: 'start' });
  }
});
const form = mountRunForm({
  getCatalog,
  async onCreated(id) {
    await refresh();
    await openRun(id);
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
  openRun,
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
  navigation.fromHash();
  const active = catalog.runs.find((r) => r.status === 'running');
  if (active) await openRun(active.id, false);
}
start().catch(showError);
