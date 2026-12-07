import { $, toast } from './ui.js';
// These are navigation shortcuts, so their order is a local reading preference.
function mountShortcuts() {
  const list = $('#shortcuts'),
    key = 'cloudbench.shortcutOrder';
  try {
    const order = JSON.parse(localStorage.getItem(key) || '[]');
    for (const id of order) {
      const row = [...list.children].find((r) => r.dataset.shortcut === id);
      if (row) list.append(row);
    }
  } catch {}
  const save = () => {
    try {
      localStorage.setItem(key, JSON.stringify([...list.children].map((r) => r.dataset.shortcut)));
    } catch {}
  };
  let dragged;
  list.addEventListener('dragstart', (e) => {
    if (!e.target.closest('.drag-handle')) return;
    dragged = e.target.closest('.shortcut');
    dragged.classList.add('is-dragging');
    e.dataTransfer.setData('text/plain', dragged.dataset.shortcut);
    e.dataTransfer.effectAllowed = 'move';
  });
  list.addEventListener('dragover', (e) => {
    if (dragged) e.preventDefault();
  });
  list.addEventListener('drop', (e) => {
    if (!dragged) return;
    e.preventDefault();
    const row = e.target.closest('.shortcut');
    if (row && row !== dragged) {
      const rect = row.getBoundingClientRect();
      list.insertBefore(dragged, e.clientY > rect.top + rect.height / 2 ? row.nextSibling : row);
      save();
    }
  });
  list.addEventListener('dragend', () => {
    dragged?.classList.remove('is-dragging');
    dragged = null;
  });
  list.addEventListener('keydown', (e) => {
    const grip = e.target.closest('.drag-handle');
    if (!grip || !['ArrowUp', 'ArrowDown'].includes(e.key)) return;
    e.preventDefault();
    const row = grip.closest('.shortcut'),
      prev = row.previousElementSibling,
      next = row.nextElementSibling;
    if (e.key === 'ArrowUp' && prev) list.insertBefore(row, prev);
    else if (e.key === 'ArrowDown' && next) list.insertBefore(next, row);
    else return;
    grip.focus();
    save();
    toast(`已移动到第 ${[...list.children].indexOf(row) + 1} 个入口`);
  });
}
export function mountNavigation(onChange) {
  mountShortcuts();
  function view(name, id) {
    document
      .querySelectorAll('.view')
      .forEach((el) => el.classList.toggle('active', el.id === `view-${name}`));
    document.querySelectorAll('.nav-item').forEach((el) => {
      const active = el.dataset.view === (name === 'report' ? 'history' : name);
      el.classList.toggle('active', active);
      if (active) el.setAttribute('aria-current', 'page');
      else el.removeAttribute('aria-current');
    });
    $('#view-name').textContent = {
      overview: '工作台概览',
      targets: '模型端点',
      agentx: 'AgentX 测试',
      quality: '正确性跑分',
      prices: '价格目录',
      history: '测试记录',
      report: '性能测试结果'
    }[name];
    const hash = name === 'report' ? '#history/' + encodeURIComponent(id) : '#' + name;
    if (location.hash !== hash) history.pushState(null, '', hash);
    window.scrollTo({ top: 0, behavior: 'instant' });
    onChange(name, id);
  }
  document.addEventListener('click', (e) => {
    const link = e.target.closest('[data-view]');
    if (!link) return;
    e.preventDefault();
    view(link.dataset.view);
  });
  const fromHash = () => {
    const name = location.hash.slice(1) || 'overview';
    const report = /^history\/([\w-]+)$/.exec(name);
    if (report) return view('report', report[1]);
    view(name !== 'report' && document.getElementById('view-' + name) ? name : 'overview');
  };
  window.addEventListener('hashchange', fromHash);
  return { view, fromHash };
}
