const assert = require('node:assert/strict');
const {chromium} = require('playwright');

(async () => {
  const config = JSON.parse(process.env.REVENUE_SEARCH_CONFIG);
  const browser = await chromium.launch({executablePath: config.chromium, headless: true});
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 960}});
    await context.addCookies([{name: 'sessionid', value: config.cookie, url: config.base}]);
    await context.route('**/*', route =>
      route.request().url().startsWith(config.base + '/') ? route.continue() : route.abort());
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.setDefaultTimeout(5000);
    await page.goto(config.base + config.report);

    const work = page.locator('[data-work-search]');
    const resource = page.locator('[data-resource-search]');
    const labor = page.locator('[data-resource-kind="labor"]');
    const machines = page.locator('[data-resource-kind="equipment"]');
    const workLabels = () => page.locator('[data-revenue-select]:visible').allTextContents();
    const siteLabels = () => labor.locator('.resource-site > summary:visible > strong').allTextContents();
    const initial = await workLabels();
    assert.deepEqual(initial.slice().sort(), ['КТП', 'КТП-1', 'КТП-2']);
    assert.deepEqual((await siteLabels()).sort(), initial.slice().sort());
    assert.equal(await labor.locator('[data-resource-caption]').textContent(), 'КТП');

    await work.fill('каБЕЛ 32');
    const path = ['КТП', 'КТП-1', 'УЗА', 'УЗА 32', 'Монтаж линии', 'Прокладка кабеля'];
    assert.deepEqual(await workLabels(), path);
    await resource.fill('СВАРЩИК КТП-2');
    assert.deepEqual(await siteLabels(), ['КТП', 'КТП-2']);
    assert.equal(await labor.locator('.resource-position:visible').count(), 1);
    assert.equal(await machines.isVisible(), false);
    assert.deepEqual(await workLabels(), path);

    await page.evaluate(() => window.dispatchEvent(new Event('beforeprint')));
    const print = page.locator('#gpr-print-document');
    assert.equal(await print.locator('tr[data-tree-key]').count(), path.length);
    assert.equal(await print.locator('.resource-position').count(), 1);
    assert.match(await print.locator('.resource-position').textContent(), /Сварщик/);
    assert.match(await print.locator('[data-resource-search-status]').textContent(), /СВАРЩИК КТП-2/);
    assert.equal(await print.locator('[data-resource-kind="equipment"]').count(), 0);
    await page.evaluate(() => window.dispatchEvent(new Event('afterprint')));

    await resource.press('Escape');
    assert.deepEqual((await siteLabels()).sort(), initial.slice().sort());
    assert.equal(await labor.locator('.resource-position:visible').count(), 0);
    assert.equal(await machines.isVisible(), true);
    await work.press('Escape');
    assert.deepEqual(await workLabels(), initial);

    await work.fill('нет совпадений');
    assert.deepEqual(await workLabels(), []);
    assert.match(await page.locator('[data-work-search-status]').textContent(), /Ничего не найдено/);
    await work.fill('знаков');
    await resource.fill('сварщик');
    await page.locator('[data-resource-layout="group"]').click();
    assert.equal(await labor.locator('.resource-position:visible').count(), 1);
    await Promise.all([page.waitForNavigation(), page.locator('[data-layout="work"]').click()]);
    assert.equal(await resource.inputValue(), 'сварщик');
    assert.equal(await work.inputValue(), 'знаков');
    assert.deepEqual(await workLabels(), ['Монтаж знаков', 'УЗА 32', 'УЗА', 'КТП', 'КТП-1']);
    await page.locator('[data-work-search-clear]').click();
    assert.deepEqual((await workLabels()).sort(), ['Монтаж знаков', 'Подключение', 'Прокладка кабеля']);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
