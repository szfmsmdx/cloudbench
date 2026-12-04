// Isolated loopback fixture for check-ui.cjs. No upstream endpoint or database.
const fs = require('node:fs'),
  path = require('node:path'),
  http = require('node:http');
const root = path.resolve(__dirname, '../public');
const icons = { '.js': 'application/javascript', '.css': 'text/css', '.html': 'text/html' };
const failures = [];
const targets = [
  {
    id: 'open',
    name: '本地 vLLM',
    model: 'GLM-5.3',
    base_url: 'http://model.invalid/v1',
    protocol: 'openai',
    checked_at: '2026-11-26'
  },
  {
    id: 'ant',
    name: '兼容端点',
    model: '测试模型',
    base_url: 'http://native.invalid/v1',
    protocol: 'anthropic'
  }
];
const datasets = [
  {
    id: 'local:longbench-v2',
    kind: 'local-longbench-v2',
    name: 'LongBench v2',
    item_count: 503,
    ready: true,
    distribution: [{ count: 123, range: '8–16K', percentage: 24.4 }]
  },
  {
    id: 'public:agentx',
    kind: 'public:agentx',
    name: 'AgentX 256K',
    category: 'agent',
    unit: '会话树',
    item_count: 393,
    ready: true,
    complete: true,
    source_total: 393
  }
];
const history = {
  id: 'archived',
  target_name: '本地 vLLM',
  model: 'GLM-5.3',
  status: 'completed',
  request_count: 40,
  concurrency: 16,
  mode: 'async',
  request_rate: 0,
  started_at: '2026-11-26T08:23:00Z',
  dataset_name: 'LongBench v2'
};
let active;
const submits = [],
  gets = [];
let polls = 0,
  ticks = 0;

// Three one-second ticks per completed request; every fortieth request loses its stream.
function counts(completed) {
  const failed = Math.ceil(completed / 40),
    success = completed - failed;
  return {
    completed,
    failed,
    success,
    success_rate: completed ? (100 * success) / completed : null,
    output_tps: null,
    request_tps: success / Math.max(1, completed * 3),
    output_token_coverage: 0,
    output_length_checked: 0
  };
}
const series = (seq) => {
  const completed = Math.floor(seq / 3),
    { success, failed } = counts(completed);
  const arrived = seq % 3 === 0,
    error = arrived && (completed - 1) % 40 === 0;
  return {
    seq,
    elapsed_ms: seq * 1000,
    sent: completed + 1,
    completed,
    success,
    failed,
    inflight: 1,
    sent_qps: Number(arrived),
    success_qps: Number(arrived && !error),
    failed_qps: Number(error),
    ttft_p50_ms: 21,
    ttft_p95_ms: 31,
    window_ms: 1000,
    usage_known: 0,
    stream_events_per_s: 3
  };
};
const sample = (n) => ({
  id: 'sample-' + n,
  seq: n % 2 ? n : n + 2,
  status: n % 40 ? 'ok' : 'error',
  error: n % 40 ? null : '流在结束标记前断开',
  ttft_ms: 21,
  tpot_ms: null,
  e2e_ms: 38,
  prompt_tokens: 50,
  completion_tokens: null
});
const sequence = (from, through, fn) =>
  Array.from({ length: Math.max(0, through - from + 1) }, (_, i) => fn(from + i));
function envelope(run, tick) {
  return {
    run,
    summary: counts(Math.floor(tick / 3)),
    samples: sequence(0, Math.floor(tick / 3) - 1, sample),
    timeline: sequence(1, tick, series),
    gpu_metrics: []
  };
}
// Match the production progress contract: no cursor means current tail, otherwise append by completion ID, never by sample.seq.
function cursorPage(values, after, limit) {
  const offset = after === null ? Math.max(0, values.length - limit) : Number(after);
  const page = values.slice(offset, offset + limit);
  return { page, cursor: offset + page.length };
}
const oldQuality = {
  ...history,
  id: 'qold',
  method: 'cloudbench-gpqa-diamond-v1',
  count: 1,
  max_tokens: 2048,
  seed: 42,
  chat_template_kwargs: { enable_thinking: false },
  samples: [
    {
      seq: 1,
      source_index: 0,
      question: '测试题目',
      options: { A: '甲', B: '乙', C: '丙', D: '丁' },
      answer: 'A',
      expected: 'A',
      status: 'scored',
      correct: true,
      response: 'ANSWER: A',
      completion_tokens: 3
    }
  ],
  summary: {
    completed: 1,
    total: 1,
    correct: 1,
    accuracy: 100,
    usage_coverage: 1,
    completion_tokens: 3,
    errors: 0,
    unparsed: 0,
    truncated: 0
  }
};
const prices = [];
const qualityRuns = [oldQuality],
  qualityPosts = [];
const serve = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url, 'http://localhost'),
      u = url.pathname;
    if (u.startsWith('/api/')) {
      let d;
      gets.push([req.method, req.url]);
      if (u === '/api/state')
        d = { targets, prices, datasets, runs: active ? [active, history] : [history] };
      else if (u === '/api/prices' && req.method === 'POST') {
        let body = '';
        for await (const part of req) body += part;
        const price = JSON.parse(body);
        for (const key of ['input_price', 'output_price', 'cache_read_price', 'cache_write_price']) {
          price[key] = price[key] === '' ? null : Number(price[key]);
        }
        d = { ...price, id: 'test-price-' + prices.length };
        prices.unshift(d);
      } else if (u === '/api/quality' && req.method === 'POST') {
        let body = '';
        for await (const part of req) body += part;
        qualityPosts.push(JSON.parse(body));
        qualityRuns.unshift({
          ...oldQuality,
          id: 'qnew',
          method: 'cloudbench-gpqa-diamond-v2',
          count: 198,
          status: 'running',
          target_name: '兼容端点',
          effective_config: { protocol: 'anthropic', unsupported_options: ['chat_template_kwargs'] },
          summary: {
            ...oldQuality.summary,
            total: 198,
            completed: 2,
            accuracy: 50,
            errors: 1,
            reported_completion_tokens: 3,
            completion_tokens: null
          },
          samples: [
            ...oldQuality.samples,
            {
              ...oldQuality.samples[0],
              seq: 2,
              source_index: 1,
              status: 'error',
              correct: false,
              answer: null,
              completion_tokens: null
            }
          ]
        });
        d = { id: 'qnew' };
      } else if (u === '/api/quality')
        d = { ready: true, runs: qualityRuns.map(({ samples, ...r }) => r) };
      else if (u === '/api/quality/qnew/cancel' && req.method === 'POST') {
        qualityRuns.find(r => r.id === 'qnew').status = 'cancelled';
        d = { ok: true };
      }
      else if (u.startsWith('/api/quality/')) d = qualityRuns.find((r) => u === '/api/quality/' + r.id);
      else if (u === '/api/runs' && req.method === 'POST') {
        let body = '';
        for await (const part of req) body += part;
        const cfg = JSON.parse(body);
        submits.push(cfg);
        active = {
          ...history,
          id: 'live',
          status: 'running',
          dataset_id: cfg.dataset_id,
          dataset_name: 'AgentX 256K',
          session_count: cfg.session_count,
          planned_requests: 222,
          max_active_sessions: cfg.max_active_sessions,
          max_inflight_requests: cfg.max_inflight_requests,
          require_full_baseline: cfg.require_full_baseline,
          duration_s: cfg.duration_s,
          drain_timeout_s: cfg.drain_timeout_s,
          requested_config: cfg,
          effective_config: {
            ignore_eos: true,
            output_length_mode: 'trace',
            usage_mode: 'requested',
            unsupported_options: []
          },
          dataset_snapshot: '{"qps_scope":"session"}',
          cache_baseline: { status: 'complete', expected_ranks: 8, observed_ranks: 8, required: true }
        };
        d = { id: 'live' };
      } else if (u === '/api/runs/live/stop') {
        active.admission_stopped_at = '2026-12-04T00:03:00Z';
        active.stop_reason = 'user_stop';
        d = { ok: true };
      } else if (u === '/api/runs/live/cancel') {
        active.status = 'cancelled';
        active.stop_reason = 'user_cancelled';
        d = { ok: true };
      } else if (u === '/api/runs/live/progress') {
        polls++;
        ticks += polls <= 2 ? 120 : 3;
        const data = envelope(active, ticks);
        const samples = cursorPage(data.samples, url.searchParams.get('after_sample'), 40);
        const timeline = cursorPage(data.timeline, url.searchParams.get('after_tick'), 120);
        d = {
          ...data,
          samples: samples.page,
          timeline: timeline.page,
          cursors: { sample: samples.cursor, tick: timeline.cursor }
        };
      } else if (u === '/api/runs/live') {
        if (active.status === 'running') {
          throw Error('full payload requested during live run');
        }
        d = envelope(active, ticks);
      } else if (u === '/api/runs/archived') d = envelope(history, 120);
      else {
        res.statusCode = 404;
        d = { error: u };
      }
      res.setHeader('Content-type', 'application/json; charset=utf-8');
      res.end(JSON.stringify(d));
      return;
    }
    const file = path.join(root, u === '/' ? 'index.html' : u);
    if (!fs.existsSync(file) || !file.startsWith(root + path.sep)) {
      res.writeHead(404);
      res.end();
      return;
    }
    res.setHeader('Content-Type', (icons[path.extname(file)] || 'text/plain') + ';charset=utf-8');
    res.end(fs.readFileSync(file));
  } catch (e) {
    failures.push(e.message);
    res.writeHead(500);
    res.end(JSON.stringify({ error: e.message }));
  }
});

function finishActiveRun() {
  if (active?.status !== 'running') throw Error('No running fixture to finish');
  active.status = 'completed';
  active.stop_reason = 'workload_exhausted';
}

module.exports = { serve, submits, gets, qualityPosts, failures, finishActiveRun };
