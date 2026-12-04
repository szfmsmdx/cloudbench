const number = (value) =>
  value == null ? '—' : Number(value).toLocaleString('zh-CN', { maximumFractionDigits: 2 });
const elapsed = (ms) =>
  ms < 60000
    ? `${number(ms / 1000)}s`
    : `${Math.floor(ms / 60000)}:${String(Math.floor(ms / 1000) % 60).padStart(2, '0')}`;
const compact = (value) =>
  value >= 1e6 ? `${number(value / 1e6)}M` : value >= 1000 ? `${number(value / 1000)}K` : number(value);
const blue = '#237b9e',
  ink = '#37352f',
  red = '#ba4141';
const plotModels = new WeakMap();
const definitions = [
  {
    id: 'qps',
    title: '请求速率',
    unit: 'req/s',
    rate: true,
    series: [
      { key: 'sent_qps', name: '发起', color: blue },
      { key: 'success_qps', name: '成功完成', color: ink },
      { key: 'failed_qps', name: '失败', color: red }
    ]
  },
  {
    id: 'tokens',
    title: '输出吞吐 · usage 上报',
    unit: 'tok/s',
    rate: true,
    series: [{ key: 'reported_output_tps', name: '已报告输出', color: ink }]
  },
  {
    id: 'inflight',
    title: '在途请求',
    unit: '个',
    series: [{ key: 'inflight', name: '等待或生成中', color: blue }]
  },
  {
    id: 'latency',
    title: '完成请求 · 首输出延迟',
    unit: 'ms',
    series: [
      { key: 'ttft_p50_ms', name: 'p50', color: ink },
      { key: 'ttft_p95_ms', name: 'p95', color: blue }
    ]
  }
];

function mount() {
  const section = document.querySelector('#run-timeline');
  if (section.dataset.mounted) return section;
  section.dataset.mounted = '1';
  document.querySelector('#timeline-plots').innerHTML = definitions.map(d =>
    `<article class="timeline-card"><div class="timeline-card-title"><h4>${d.title}</h4><span>${d.unit}</span></div><div id="chart-${d.id}" class="chart-plot"></div></article>`
  ).join('');
  const resize = new ResizeObserver(entries => {
    for (const {target: plot} of entries) {
      const m = plotModels.get(plot);
      if (m && plot.clientWidth && plot.clientWidth !== m.width) renderChart(plot, m.definition, m.points, m.target);
    }
  });
  section.querySelectorAll('.chart-plot').forEach(plot => resize.observe(plot));
  section.addEventListener('pointermove', (event) => {
    const plot = event.target.closest('.chart-plot');
    const model = plotModels.get(plot);
    if (!model || !plot.querySelector('svg')) return;
    const { points, startMs, endMs, width } = model;
    const x = event.clientX - plot.getBoundingClientRect().left;
    const ms = startMs + Math.max(0, Math.min(1, (x - 38) / (width - 46))) * (endMs - startMs);
    let lo = 0, hi = points.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (points[mid].elapsed_ms < ms) lo = mid + 1;
      else hi = mid;
    }
    if (lo && ms - points[lo - 1].elapsed_ms < points[lo].elapsed_ms - ms) lo--;
    showPoint(plot, lo);
  });
  section.addEventListener('pointerout', (event) => {
    const plot = event.target.closest('.chart-plot');
    if (plot && !plot.contains(event.relatedTarget) && document.activeElement !== plot) hidePoint(plot);
  });
  section.addEventListener('focusin', ({ target }) => {
    if (target.matches('.chart-plot')) showPoint(target, Number(target.ariaValueNow));
  });
  section.addEventListener('focusout', ({ target }) => {
    if (target.matches('.chart-plot')) hidePoint(target);
  });
  section.addEventListener('keydown', (event) => {
    const plot = event.target;
    if (!plot.matches('.chart-plot')) return;
    const i = Number(plot.ariaValueNow), end = Number(plot.ariaValueMax);
    const key = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: end }[event.key];
    if (key == null) return;
    event.preventDefault();
    showPoint(plot, Math.min(end, Math.max(0, key)));
  });
  return section;
}

function showPoint(plot, i) {
  const { points, definition, startMs, endMs, width } = plotModels.get(plot);
  const point = points[i], tooltip = plot.querySelector('.chart-tooltip');
  if (!point || !tooltip) return;
  const ms = definition.rate ? point.rate_window_ms ?? point.window_ms : point.window_ms;
  const label = '+' + elapsed(point.elapsed_ms) + ' · 窗口 ' + number(ms / 1000) + 's';
  const values = definition.series.map(({key, name, color}) => ({
    name, color, value: number(point[key]) + ' ' + definition.unit
  }));
  plot.ariaValueNow = i;
  plot.ariaValueText = [label, ...values.map(s => s.name + ' ' + s.value)].join('，');
  tooltip.innerHTML = `<strong>${label}</strong>${values.map(s =>
    `<span><i style="background:${s.color}"></i>${s.name}<b>${s.value}</b></span>`
  ).join('')}`;
  tooltip.hidden = false;
  const x = 38 + ((point.elapsed_ms - startMs) / (endMs - startMs)) * (width - 46);
  tooltip.style.left = Math.max(0, Math.min(x + 8, width - tooltip.offsetWidth)) + 'px';
  const cursor = plot.querySelector('.chart-cursor');
  cursor.setAttribute('x1', x);
  cursor.setAttribute('x2', x);
  cursor.style.display = '';
}

function hidePoint(plot) {
  plot.querySelector('.chart-tooltip')?.setAttribute('hidden', '');
  const cursor = plot.querySelector('.chart-cursor');
  if (cursor) cursor.style.display = 'none';
}

function renderChart(plot, definition, points, target) {
  const width = plot.clientWidth || 320;
  const endMs = Math.max(100, points.at(-1)?.elapsed_ms || 0);
  const startMs = Math.min(points[0]?.elapsed_ms || 0, endMs - 100);
  const focused = document.activeElement === plot;
  const selected = focused ? plotModels.get(plot)?.points[Number(plot.ariaValueNow)]?.elapsed_ms : null;
  plotModels.set(plot, { definition, points, startMs, endMs, target, width });
  if (!points.some(p => definition.series.some(s => Number.isFinite(p[s.key])))) {
    if (focused) plot.blur();
    for (const name of ['tabindex', 'role', 'aria-label', 'aria-valuenow', 'aria-valuemin', 'aria-valuemax', 'aria-valuetext']) plot.removeAttribute(name);
    plot.innerHTML = `<div class="plot-empty">${!points.length ? '暂无采样' : definition.id === 'tokens' ? '窗口内无输出用量' : '窗口内无有效样本'}</div>`;
    return;
  }
  plot.tabIndex = 0;
  plot.setAttribute('role', 'slider');
  plot.ariaLabel = definition.title + '，使用左右方向键查看采样点';
  plot.ariaValueMin = 0;
  plot.ariaValueMax = points.length - 1;
  plot.ariaValueNow = points.length - 1;
  plot.removeAttribute('aria-valuetext');
  let max = target || 0;
  for (const p of points)
    for (const s of definition.series) if (Number.isFinite(p[s.key])) max = Math.max(max, p[s.key]);
  const magnitude = 10 ** Math.floor(Math.log10(max || 1));
  const scaled = (max || 1) / magnitude;
  const ceiling = (scaled <= 1 ? 1 : scaled <= 2 ? 2 : scaled <= 5 ? 5 : 10) * magnitude;
  const x = (p) => 38 + ((p.elapsed_ms - startMs) / (endMs - startMs)) * (width - 46);
  const y = (value) => 112 - (value / ceiling) * 96;
  const grid = [0, .5, 1]
    .map(
      (ratio) =>
        `<line x1="38" y1="${y(ceiling * ratio)}" x2="${width - 8}" y2="${y(
          ceiling * ratio
        )}" class="chart-gridline"/><text x="32" y="${
          y(ceiling * ratio) + 4
        }" text-anchor="end">${compact(ceiling * ratio)}</text>`
    )
    .join('');
  const ticks = [0, .5, 1]
    .map(
      (ratio) =>
        `<text x="${38 + ratio * (width - 46)}" y="134" text-anchor="${
          ratio === 0 ? 'start' : ratio === 1 ? 'end' : 'middle'
        }">${elapsed(startMs + (endMs - startMs) * ratio)}</text>`
    )
    .join('');
  const paths = definition.series
    .map((s) => {
      let open = false;
      const path = points
        .map((p) => {
          if (!Number.isFinite(p[s.key])) {
            open = false;
            return '';
          }
          const command = open ? 'L' : 'M';
          open = true;
          return `${command}${x(p).toFixed(2)},${y(p[s.key]).toFixed(2)}`;
        })
        .join(' ');
      const dots = points
        .filter(
          (p, i) =>
            Number.isFinite(p[s.key]) &&
            (!Number.isFinite(points[i - 1]?.[s.key]) || !Number.isFinite(points[i + 1]?.[s.key]))
        )
        .map(
          (p) =>
            `<circle cx="${x(p).toFixed(2)}" cy="${y(p[s.key]).toFixed(2)}" r="2" fill="${s.color}"/>`
        )
        .join('');
      return `<path d="${path}" fill="none" stroke="${s.color}" stroke-width="2" vector-effect="non-scaling-stroke"/>${dots}`;
    })
    .join('');
  const last = points.at(-1);
  const legend = definition.series
    .map(
      (s) =>
        `<span><i style="background:${s.color}"></i>${s.name}<b>${number(last?.[s.key])}</b></span>`
    )
    .join('');
  plot.innerHTML = `<svg viewBox="0 0 ${width} 144" role="img" aria-label="${
    definition.title
  }，按测试经过时间展示">${grid}${ticks}${
    target != null
      ? `<line x1="38" y1="${y(target)}" x2="${width - 8}" y2="${y(target)}" class="chart-target"/>`
      : ''
  }${paths}<line class="chart-cursor" x1="38" y1="16" x2="38" y2="112" style="display:none"/></svg><div class="chart-legend">${legend}${
    target != null ? `<span class="chart-target-legend">目标 ${number(target)}</span>` : ''
  }</div><div class="chart-tooltip" hidden></div>`;
  if (focused) {
    const i = selected == null ? -1 : points.findIndex(p => p.elapsed_ms >= selected);
    showPoint(plot, i < 0 ? points.length - 1 : i);
  }
}

export function renderTimeline({ run, timeline = [] }) {
  const section = mount();
  const signature = `${run.id}:${run.status}:${timeline.at(-1)?.seq ?? -1}`;
  if (section.dataset.signature === signature) return;
  section.dataset.signature = signature;
  section.classList.toggle('is-live', run.status === 'running');
  document.querySelector('#timeline-status').textContent = timeline.length
    ? run.status === 'running'
      ? '实时 · 最近窗口'
      : '已保存 · 可回看'
    : run.status === 'running'
      ? '等待首个采样'
      : '此记录没有时间序列';
  document.querySelector('#export-timeline').href = `/api/runs/${run.id}/timeline.csv`;
  const last = timeline.at(-1);
  document.querySelector('#timeline-summary').innerHTML = last
    ? `<span>经过 <b>${elapsed(last.elapsed_ms)}</b></span><span>发起 <b>${number(
        last.sent
      )}</b></span><span>完成 <b>${number(last.completed)}</b></span><span>在途 <b>${number(
        last.inflight
      )}</b></span><span>流式片段 <b>${number(
        last.stream_events_per_s
      )}/s</b></span><span>输出 usage <b>${number(last.usage_known)}/${number(
        last.completed
      )}</b></span>`
    : '';
  section.querySelector('.sheet-body').hidden = !last;
  for (const definition of definitions) {
    const tree = ['public:agentx', 'public:agentx-ds1017'].includes(run.dataset_id);
    const sessionRate = tree
      ? JSON.parse(run.dataset_snapshot || '{}').qps_scope !== 'request'
      : run.unit_count != null && run.unit_count !== run.request_count;
    const target =
      definition.id === 'qps' && !sessionRate && run.mode === 'async' && run.request_rate > 0
        ? run.request_rate
        : null;
    renderChart(document.querySelector(`#chart-${definition.id}`), definition, timeline, target);
  }
}
