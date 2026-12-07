// Run with Playwright + Chromium installed: node tools/check-ui.cjs
// Optional: PLAYWRIGHT_CHANNEL=msedge; UI_SCREENSHOT_DIR selects the output directory.
const { chromium } = require('playwright');
const fs = require('node:fs'),
  path = require('node:path'),
  os = require('node:os'),
  assert = require('node:assert/strict');
const { serve, submits, gets, qualityPosts, failures, finishActiveRun } = require('./ui-fixture.cjs');
const { checkQualityState } = require('./check-quality-state.cjs');
const output =
  process.env.UI_SCREENSHOT_DIR || fs.mkdtempSync(path.join(os.tmpdir(), 'cloudbench-ui-'));
fs.mkdirSync(output, { recursive: true });
(async () => {
  const browser = await chromium.launch({
    channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    headless: true
  });
  try {
    await new Promise((r) => serve.listen(0, '127.0.0.1', r));
    const page = await browser.newPage({
        viewport: { width: 1360, height: 940 },
        reducedMotion: 'reduce'
      }),
      errors = [];
    page.on('pageerror', (e) => errors.push(String(e)));
    page.on('dialog', (d) => d.accept());
    const goto = async (sel) => {
      await page.locator(sel).first().click();
    };
    await page.goto(`http://127.0.0.1:${serve.address().port}/`);
    await page.getByText('本地 vLLM', { exact: true }).first().waitFor({ state: 'visible' });
    assert.deepEqual(
      await page
        .locator('#hero-start')
        .evaluate((e) => [
          getComputedStyle(e).color,
          getComputedStyle(e).backgroundColor,
          getComputedStyle(document.body).backgroundColor,
          Math.round(e.closest('.view').getBoundingClientRect().width)
        ]),
      ['rgb(255, 255, 255)', 'rgb(55, 53, 47)', 'rgb(247, 246, 243)', 708]
    );
    await page.screenshot({ path: path.join(output, 'desktop.png') });
    await page.locator('.drag-handle').first().focus();
    await page.keyboard.press('ArrowDown');
    assert.equal(await page.locator('.shortcut').nth(1).getAttribute('data-shortcut'), 'targets');
    await goto('.nav-item[data-view=prices]');
    assert(await page.locator('#price-empty').isVisible());
    const priceForm = page.locator('#price-form');
    for (const [field, value] of Object.entries({
      provider: '本地验证', model: 'fixture-model', input_price: '1.25', output_price: '2.5', cache_read_price: '0'
    })) await priceForm.locator('[name=' + field + ']').fill(value);
    await priceForm.locator('[type=submit]').click();
    const priceRow = page.locator('#price-rows tr').first();
    await priceRow.waitFor();
    assert.deepEqual(await priceRow.locator('.rate').allTextContents(), ['1.25', '2.5', '0', '—']);
    assert(await page.locator('#price-empty').isHidden());
    await page.waitForFunction(() => !document.querySelector('#toast').classList.contains('show'));
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: path.join(output, 'prices-desktop.png') });
    await goto('.nav-item[data-view=overview]');
    await goto('#hero-start');
    await page.locator('#run-target').selectOption('ant');
    await page.locator('#run-dataset').selectOption('public:agentx');
    assert(await page.locator('#run-button').isDisabled());
    assert((await page.locator('#protocol-note').innerText()).includes('需要按轨迹定长'));
    await page.locator('#run-target').selectOption('open');
    await goto('[value="async"]');
    await page.locator('[name=request_count]').fill('3');
    await page.locator('[name=max_active_sessions]').fill('2');
    await page.locator('[name=max_inflight_requests]').fill('5');
    await page.getByText('停止条件与引擎指标', { exact: true }).click();
    await page.locator('#run-form [name=duration_s]').fill('900');
    await page.locator('[name=drain_timeout_s]').fill('12');
    await page.locator('[name=require_full_baseline]').check();
    await goto('#run-button');
    await page.locator('#stop-run').waitFor({ state: 'visible' });
    assert.equal(new URL(page.url()).hash, '#history/live');
    assert(await page.locator('#view-targets').isHidden());
    assert.deepEqual(
      [
        submits[0].session_count,
        submits[0].max_active_sessions,
        submits[0].max_inflight_requests,
        submits[0].duration_s,
        submits[0].drain_timeout_s,
        submits[0].require_full_baseline
      ],
      [3, 2, 5, 900, 12, true]
    );
    assert(!('request_count' in submits[0]));
    assert(!('concurrency' in submits[0]));
    const progressPath = '/api/runs/live/progress';
    const progressRequests = () =>
      gets.map(([, url]) => url).filter((url) => url.startsWith(progressPath));
    const deadline = Date.now() + 9000;
    while (progressRequests().length < 4 && Date.now() < deadline)
      await new Promise((r) => setTimeout(r, 100));
    const progress = progressRequests().slice(0, 4);
    assert.deepEqual(
      progress.map((url) => url.includes('after_sample=') && url.includes('after_tick=')),
      [false, true, false, true],
      'full initial window → cursor → saturated page resets to tail → cursor'
    );

    assert(gets.some((x) => x[1].includes('after_sample=')));
    assert.equal(await page.locator('#sample-rows tr').count(), 40);
    assert(gets.some((x) => x[1].includes('after_tick=')));
    await page.locator('#result-panel').scrollIntoViewIfNeeded();
    await page.locator('#result-title').evaluate((e) => e.scrollIntoView({ block: 'start' }));
    await page.screenshot({ path: path.join(output, 'live-desktop.png') });
    // Reading an archived report must not stop observing the single active slot.
    await goto('.nav-item[data-view=history]');
    await goto('#history-rows [data-run=archived]');
    await page.getByText('已结束', { exact: true }).waitFor();
    assert(await page.locator('#run-button').isDisabled());
    finishActiveRun();
    await page.waitForFunction(() => !document.querySelector('#run-button').disabled, null, { timeout: 5000 });
    assert.match(await page.locator('#history-rows [data-run=live]').textContent(), /已完成/);
    assert.equal(await page.locator('#export-summary').getAttribute('href'), '/api/runs/archived/summary.csv');
    assert(!gets.some(([, url]) => url === '/api/runs/live'), 'do not fetch the unseen full report');
    await goto('.nav-item[data-view=targets]');
    assert(await page.locator('#result-panel').isHidden());
    await goto('#run-button');
    await page.locator('#stop-run').waitFor({ state: 'visible' });
    assert.equal(submits.length, 2);
    await goto('#stop-run');
    await page.getByText(/已停止新发，正在收尾/).waitFor();
    assert(await page.locator('#stop-run').isHidden());
    await goto('#cancel-run');
    await page.getByText(/已终止 · 手动立即终止/).waitFor();
    assert(gets.some((x) => x[1] === '/api/runs/live'));
    await page.locator('.config-details summary').click();
    assert((await page.locator('#result-config').innerText()).includes('8/8 rank'));
    await goto('.nav-item[data-view=history]');
    await goto('#history-rows [data-run=archived]');
    await page.getByText('已结束', { exact: true }).waitFor();
    assert.equal(
      await page.locator('#export-samples').getAttribute('href'),
      '/api/runs/archived/samples.csv'
    );
    assert((await page.locator('#result-metrics').innerText()).includes('0 / 39 条成功请求有输出用量'));
    assert.match(
      await page.locator('#result-metrics .metric-card').first().locator('strong').innerText(),
      /—/
    );
    assert.match(
      await page.locator('#sample-rows tr').first().innerText(),
      /失败[\s\S]+流在结束标记前断开/
    );
    assert.equal(new URL(page.url()).hash, '#history/archived');
    assert.equal(await page.locator('.nav-item[aria-current=page]').getAttribute('data-view'), 'history');
    await page.goBack();
    await page.locator('#view-history.active').waitFor();
    await page.goForward();
    await page.locator('#result-panel').waitFor();
    await page.reload();
    await page.locator('#result-panel').waitFor();
    assert.equal(await page.locator('#export-summary').getAttribute('href'), '/api/runs/archived/summary.csv');
    await page.locator('.report-back').click();
    await page.locator('#view-history.active').waitFor();
    await page.setViewportSize({ width: 390, height: 844 });
    await goto('[data-view=overview].nav-item');
    await page.waitForFunction(() => !document.querySelector('#toast').classList.contains('show'));
    await page.screenshot({ path: path.join(output, 'mobile.png') });
    for (const view of ['overview', 'targets', 'quality', 'prices', 'history']) {
      await goto('.nav-item[data-view=' + view + ']');
      await page.locator('#view-' + view).waitFor({ state: 'visible' });
      assert(
        await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
        'mobile overflow: ' + view
      );
    }
    await goto('.nav-item[data-view=targets]');
    await page.locator('#run-panel').evaluate((e) => e.scrollIntoView({ block: 'start' }));
    await page.screenshot({ path: path.join(output, 'mobile-form.png') });
    await page.locator('.dataset-info-trigger').focus();
    assert(await page.locator('#dataset-distribution-popup').isVisible());
    await page.setViewportSize({ width: 320, height: 740 });
    for (const view of ['overview', 'targets', 'quality', 'prices', 'history']) {
      await goto('.nav-item[data-view=' + view + ']');
      assert(
        await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
        '320 overflow ' + view
      );
      if (view === 'prices') {
        assert.equal(await priceRow.locator('.rate').first().evaluate(el => getComputedStyle(el, '::before').content), '"输入"');
        await page.screenshot({ path: path.join(output, 'prices-mobile.png') });
      }
    }
    await goto('.nav-item[data-view=quality]');
    await page.locator('#quality-target').selectOption('ant');
    assert(await page.locator('#quality-form [name=thinking_mode]').isDisabled());
    await goto('[data-quality-run=qold]');
    await page.getByText(/旧版取最后一个匹配的 ANSWER 行/).waitFor();
    assert.match(await page.locator('#quality-progress').innerText(), /记录值：请求关闭思考/);
    await goto('#quality-samples summary');
    assert.match(await page.locator('#quality-samples pre').innerText(), /测试题目/);
    // The second detail read fails; the third must recover without reselecting.
    // Hold the following read and stop response while the user selects an older run.
    let detailReads = 0, holdRead, holdStop;
    const delayedRead = new Promise(resolve => { holdRead = resolve; });
    const delayedStop = new Promise(resolve => { holdStop = resolve; });
    await page.route('**/api/quality/qnew', async route => {
      const read = ++detailReads;
      if (read === 2) return route.fulfill({ status: 503, json: { error: 'temporary fixture failure' } });
      const response = await route.fetch();
      if (read === 1) {
        const run = await response.json();
        run.samples = run.samples.slice(0, 1);
        Object.assign(run.summary, { completed: 1, errors: 0, accuracy: 100, completion_tokens: 3 });
        await route.fulfill({ json: run });
      } else if (read === 4) holdRead(() => route.fulfill({ response }));
      else await route.fulfill({ response });
    });
    await page.route('**/api/quality/qnew/cancel', async route => {
      const response = await route.fetch();
      holdStop(() => route.fulfill({ response }));
    });
    await goto('#quality-form button[type=submit]');
    await page.getByText(/最后一个非空行必须是 ANSWER/).waitFor();
    assert.match(await page.locator('#quality-progress').innerText(), /1 \/ 198/);
    await page.getByText(/跑分详情读取失败，将自动重试/).waitFor({ timeout: 6000 });
    await page.locator('#quality-progress').filter({ hasText: /2 \/ 198/ }).waitFor({ timeout: 6000 });
    const nextPoll = page.waitForRequest('**/api/quality/qnew', { timeout: 6000 });
    assert.match(
      await page.locator('#quality-metrics').innerText(),
      /1 \/ 2 题有输出 usage，已上报 3 tokens/
    );
    assert.match(
      await page.locator('#quality-metrics .metric-card').nth(2).locator('strong').innerText(),
      /—/
    );
    assert.equal(qualityPosts.length, 1);
    assert.equal(qualityPosts[0].target_id, 'ant');
    assert(!('chat_template_kwargs' in qualityPosts[0]));
    assert.match(await page.locator('#quality-progress').innerText(), /端点默认（未转发模板参数）/);
    assert.equal(
      await page.locator('#quality-export').getAttribute('href'),
      '/api/quality/qnew/export'
    );
    await nextPoll;
    const releaseRead = await delayedRead;
    const stopping = page.waitForRequest('**/api/quality/qnew/cancel', { timeout: 6000 });
    await goto('#quality-cancel');
    await stopping;
    const releaseStop = await delayedStop;
    await goto('[data-quality-run=qold]');
    await page.getByText(/旧版取最后一个匹配的 ANSWER 行/).waitFor();
    const listUpdated = page.waitForResponse(r => r.url().endsWith('/api/quality') && r.ok());
    await releaseRead();
    await releaseStop();
    await listUpdated;
    await page.locator('[data-quality-run=qnew] .status.cancelled').waitFor();
    assert.equal(await page.locator('#quality-export').getAttribute('href'), '/api/quality/qold/export');
    assert(await page.locator('#quality-cancel').isHidden());
    assert.deepEqual(gets.filter(([method, url]) => method === 'POST' && url.startsWith('/api/quality/')),
      [['POST', '/api/quality/qnew/cancel']]);
    const base = `http://127.0.0.1:${serve.address().port}`;
    await Promise.all([false, true].map(delayList => checkQualityState(browser, base, delayList)));
    assert.deepEqual(errors, []);
    assert.deepEqual(failures, []);
    console.log(
      'Passed: performance + GPQA workflows, cursor recovery, keyboard navigation, 1360 / 390 / 320px. Screenshots: ' +
        output
    );
  } finally {
    await browser.close();
    serve.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
