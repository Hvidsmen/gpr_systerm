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
    const section = kind => page.locator(`.resource-section[data-resource-kind="${kind}"]`);
    const labor = section('labor'), machines = section('equipment'), fuel = section('fuel');
    const staff = labor.locator('[data-resource-search]');
    const vehicles = machines.locator('[data-resource-search]');
    const visibleRows = block => block.locator('.resource-position:visible').count();
    const layout = block => block.locator('[data-resource-layout][aria-pressed=true]').getAttribute('data-resource-layout');
    const workLabels = () => page.locator('[data-revenue-select]:visible').allTextContents();
    const siteLabels = () => labor.locator('.resource-site > summary:visible > strong').allTextContents();
    const initial = await workLabels();
    assert.deepEqual(initial.slice().sort(), ['КТП', 'КТП-1', 'КТП-2']);
    assert.deepEqual((await siteLabels()).sort(), initial.slice().sort());
    assert.equal(await labor.locator('[data-resource-caption]').textContent(), 'КТП');
    for (const block of [labor, machines, fuel]) {
      assert.equal(await block.locator('[data-resource-section-export]').count(), 1);
      assert.equal(await layout(block), 'project');
    }

    await work.fill('каБЕЛ 32');
    const path = ['КТП', 'КТП-1', 'УЗА', 'УЗА 32', 'Монтаж линии', 'Прокладка кабеля'];
    assert.deepEqual(await workLabels(), path);
    await staff.fill('СВАРЩИК КТП-2');
    assert.deepEqual(await siteLabels(), ['КТП', 'КТП-2']);
    await machines.locator('[data-resource-expand]').click();
    assert.equal(await visibleRows(machines), 1);
    assert.equal(await visibleRows(fuel), 0);
    await machines.locator('[data-resource-collapse]').click();
    assert.equal(await visibleRows(machines), 0);
    assert.equal(await visibleRows(labor), 1);
    await vehicles.fill('автокран');
    assert.equal(await visibleRows(machines), 1);
    assert.equal(await visibleRows(labor), 1);
    assert.deepEqual(await workLabels(), path);

    await page.evaluate(() => window.dispatchEvent(new Event('beforeprint')));
    const print = page.locator('#gpr-print-document');
    assert.equal(await print.locator('tr[data-tree-key]').count(), path.length);
    for (const [kind, query] of [['labor', 'СВАРЩИК КТП-2'], ['equipment', 'автокран']]) {
      const printed = print.locator(`[data-resource-kind="${kind}"]`);
      assert.equal(await printed.locator('.resource-position').count(), 1);
      assert((await printed.locator('[data-resource-search-status]').textContent()).includes(query));
    }
    assert.match(await print.locator('[data-resource-kind="fuel"]').textContent(), /Дизельное топливо/);
    await page.evaluate(() => window.dispatchEvent(new Event('afterprint')));

    await staff.press('Escape');
    assert.deepEqual((await siteLabels()).sort(), initial.slice().sort());
    assert.equal(await visibleRows(labor), 0);
    assert.equal(await visibleRows(machines), 1);
    await staff.fill('нет совпадений');
    assert.match(await labor.locator('[data-resource-search-status]').textContent(), /Ничего не найдено/);
    assert(await staff.isVisible() && await labor.locator('h2, h3').first().isVisible());
    await labor.locator('[data-resource-search-clear]').click();
    assert.equal(await staff.inputValue(), '');
    assert.equal(await vehicles.inputValue(), 'автокран');
    await work.press('Escape');
    assert.deepEqual(await workLabels(), initial);

    await work.fill('нет совпадений');
    assert.deepEqual(await workLabels(), []);
    assert.match(await page.locator('[data-work-search-status]').textContent(), /Ничего не найдено/);
    await work.fill('знаков');
    await staff.fill('сварщик');
    await labor.locator('[data-resource-layout="group"]').click();
    assert.equal(await visibleRows(labor), 1);
    assert.equal(await layout(machines), 'project');
    await machines.locator('[data-resource-layout="resource"]').click();
    for (const link of await page.locator('[data-resource-section-export],[data-resource-export],[data-revenue-export]').all()) {
      const url = new URL(await link.getAttribute('href'), config.base);
      assert.equal(url.searchParams.get('labor_layout'), 'group');
      assert.equal(url.searchParams.get('equipment_layout'), 'resource');
      assert(![...url.searchParams.keys()].some(key => key.startsWith('find_')));
    }
    await Promise.all([page.waitForNavigation(), page.locator('[data-layout="work"]').click()]);
    const params = new URL(page.url()).searchParams;
    assert.deepEqual(['find_labor', 'find_equipment', 'labor_layout', 'equipment_layout'].map(k => params.get(k)),
      ['сварщик', 'автокран', 'group', 'resource']);
    assert.equal(await staff.inputValue(), 'сварщик');
    assert.equal(await vehicles.inputValue(), 'автокран');
    assert.deepEqual(await Promise.all([labor, machines, fuel].map(layout)), ['group', 'resource', 'project']);
    assert.equal(await work.inputValue(), 'знаков');
    assert.deepEqual(await workLabels(), ['Монтаж знаков', 'УЗА 32', 'УЗА', 'КТП', 'КТП-1']);
    await page.locator('[data-work-search-clear]').click();
    assert.deepEqual((await workLabels()).sort(), ['Монтаж знаков', 'Подключение', 'Прокладка кабеля']);

    await page.goto(config.base + config.report + '&resource_layout=group&find_resource=авто');
    await staff.press('Escape');
    await labor.locator('[data-resource-layout="project"]').click();
    await page.reload();
    assert.equal(await staff.inputValue(), '');
    assert.equal(await vehicles.inputValue(), 'авто');
    assert.deepEqual(await Promise.all([labor, machines, fuel].map(layout)), ['project', 'group', 'group']);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
