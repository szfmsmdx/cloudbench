const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), os = require('node:os');
const { serve } = require('./ui-fixture.cjs');

(async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL, headless: true });
  const output = process.env.UI_SCREENSHOT_DIR || fs.mkdtempSync(path.join(os.tmpdir(), 'cloudbench-agentx-ui-'));
  fs.mkdirSync(output, { recursive: true });
  try {
    await new Promise(resolve => serve.listen(0, '127.0.0.1', resolve));
    const page = await browser.newPage({ viewport: { width: 1360, height: 940 }, reducedMotion: 'reduce' });
    const errors = [];
    page.on('pageerror', error => errors.push(String(error)));
    const server = 'http://127.0.0.1:' + serve.address().port;
    let record = null, stopped = false;
    await page.route('**/api/state', async route => {
      const response = await route.fetch(), catalog = await response.json();
      Object.assign(catalog.targets[0], { model: 'Qwen/Qwen3.5-4B', endpoint_url: 'http://model.invalid/v1/chat/completions' });
      await route.fulfill({ json: catalog });
    });
    await page.route('**/api/agentx', async route => {
      if (route.request().method() === 'POST') {
        const data = route.request().postDataJSON();
        assert.equal(data.tokenizer, 'Qwen/Qwen3.5-4B');
        assert.equal(data.concurrency, '1');
        assert.equal(data.server_metrics_urls, 'http://worker:8000/metrics');
        assert(!('request_rate' in data));
        record = { ...data, id: 'new', target_name: '本地 vLLM', status: 'running', started_at: '2026-12-07T02:30:00Z' };
        return route.fulfill({ status: 202, json: { id: record.id } });
      }
      return route.fulfill({ json: { ready: true, busy: record?.status === 'running',
        runs: record ? [record] : [], active_id: record?.status === 'running' ? record.id : null } });
    });
    await page.route('**/api/agentx/new', route => route.fulfill({ json: {
      ...record, log_tail: 'Preparing trajectories',
      artifacts: stopped ? ['summary', 'requests', 'log', 'server_metrics', 'cache_timeline'] : [],
      metrics: stopped ? { request_count: 5, time_to_first_token: 120 } : {},
      latency: stopped ? { time_to_first_token: { p50: 120, p90: 200, p95: 250, p99: 275, count: 5 } } : {},
      interactivity_p90: stopped ? 50 : null,
      cache_phases: stopped ? { warmup: { kv_cache_usage_pct: 0, kv_cache_rank_peak_pct: 2, scrapes: 6 },
        profiling: { kv_cache_usage_pct: 10, kv_cache_rank_peak_pct: 12, scrapes: 8,
          prefix_cache: { vllm_gpu: { hit_pct: 94.5 } } } } : {}
    } }));
    await page.route('**/api/agentx/new/stop', route => {
      stopped = true;
      record.status = 'cancelled';
      return route.fulfill({ status: 202, json: { ok: true } });
    });
    await page.goto(server);
    await page.getByRole('button', { name: 'AgentX 测试' }).focus();
    await page.keyboard.press('Enter');
    await page.getByText('还没有 AgentX 测试。').waitFor();
    assert.equal(new URL(page.url()).hash, '#agentx');
    await page.screenshot({ path: path.join(output, 'agentx-empty.png') });
    const form = page.locator('#agentx-form');
    await form.locator('[name=target_id]').selectOption('open');
    await form.getByText('回放与指标采集设置').click();
    await form.getByLabel('额外的服务端指标地址').fill('http://worker:8000/metrics');
    await form.getByRole('button', { name: '开始回放' }).click();
    await page.getByText('正在读取 Harness 状态…').waitFor({ state: 'hidden' });
    await page.getByRole('button', { name: '停止测试' }).click();
    await page.getByRole('link', { name: '逐请求 JSONL' }).waitFor();
    assert.equal(await page.getByRole('link', { name: '逐请求 JSONL' }).getAttribute('href'),
      '/api/agentx/new/artifacts/requests');
    assert.match(await page.locator('#agentx-progress').innerText(), /已停止/);
    assert.match(await page.locator('#agentx-method').innerText(), /不作正式成绩/);
    await page.getByRole('columnheader', { name: 'P99' }).waitFor();
    assert.match(await page.locator('#agentx-latency-rows').innerText(), /275/);
    assert.match(await page.locator('#agentx-cache-rows').innerText(), /0%.*2%/);
    assert.match(await page.locator('#agentx-cache-rows').innerText(), /GPU 94.5%/);
    await page.getByRole('link', { name: '缓存时间序列 JSON' }).waitFor();
    await page.screenshot({ path: path.join(output, 'agentx-result.png') });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.screenshot({ path: path.join(output, 'agentx-mobile.png'), fullPage: true });
    for (const width of [390, 320]) {
      await page.setViewportSize({ width, height: 844 });
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    }
    await page.locator('.nav-item[data-view=targets]').click();
    assert(await page.locator('#view-targets').isVisible());
    assert.deepEqual(errors, []);
    console.log('Passed: AgentX entry, smoke launch, stop, artifacts, old entry, 390 / 320px. Screenshots: ' + output);
  } finally {
    await browser.close();
    serve.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
