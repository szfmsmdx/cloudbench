// Exercise the independently timed list and detail reads of a newly submitted GPQA run.
const assert = require('node:assert/strict');

async function checkQualityState(browser, base, delayList) {
  const page = await browser.newPage();
  page.setDefaultTimeout(6500);
  try {
    const saved = await (await page.request.get(base + '/api/quality/qold')).json();
    const count = 198, tokens = saved.samples[0].completion_tokens;
    const live = { ...saved, id: 'concurrent', method: 'cloudbench-gpqa-diamond-v2', count,
      status: 'running', samples: [], summary: { ...saved.summary, total: count, completed: 0,
        correct: 0, accuracy: null, usage_coverage: 0, completion_tokens: null } };
    const done = { ...live, status: 'completed', summary: { ...live.summary, completed: count,
      correct: count, accuracy: 100, usage_coverage: count, completion_tokens: count * tokens },
      samples: Array.from({ length: count }, (_, i) => ({ ...saved.samples[0], source_index: i, seq: i + 1 })) };
    let created = false, detailReads = 0, releaseList;
    const listReads = [];
    await page.route('**/api/quality', async route => {
      if (route.request().method() === 'POST') {
        created = true;
        return route.fulfill({ json: { id: live.id } });
      }
      if (!created) return route.fulfill({ json: { ready: true, runs: [saved] } });
      listReads.push(Date.now());
      if (!delayList && listReads.length === 2)
        return route.fulfill({ status: 503, json: { error: 'temporary list outage' } });
      const runs = [detailReads < 2 ? live : done, saved].map(({ samples, ...summary }) => summary);
      if (delayList && listReads.length === 1)
        await new Promise(resolve => { releaseList = resolve; }); // Snapshot was taken while running.
      await route.fulfill({ json: { ready: true, runs } });
    });
    await page.route('**/api/quality/concurrent', route =>
      route.fulfill({ json: ++detailReads === 1 ? live : done }));

    await page.goto(base + '/#quality');
    await page.locator('#quality-target').selectOption('open');
    const start = page.locator('#quality-form button[type=submit]');
    await start.click();
    await page.locator('#quality-progress').filter({ hasText: /运行中 · 0 \/ 198/ }).waitFor();
    await page.locator('#quality-progress').filter({ hasText: /已完成 · 198 \/ 198/ }).waitFor();
    if (delayList) {
      assert.equal(typeof releaseList, 'function', 'the running list is in flight at completion');
      releaseList();
    } else {
      await page.locator('#quality-ready').filter({ hasText: /temporary list outage/ }).waitFor();
      assert(await start.isDisabled());
    }
    await page.waitForFunction(() => !document.querySelector('#quality-form button[type=submit]').disabled,
      null, { timeout: 6500 });
    assert(await page.locator('[data-quality-run=concurrent] .status.completed').isVisible());
    assert(await page.locator('#quality-cancel').isHidden());
    assert.equal(listReads.length, delayList ? 1 : 3);
    if (!delayList) assert(listReads[2] - listReads[1] >= 1500, 'retry the failed list with backoff');
  } finally {
    await page.close();
  }
}

module.exports = { checkQualityState };
