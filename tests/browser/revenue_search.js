const assert = require('node:assert/strict');
const {chromium} = require('playwright');

async function checkDashboardFilters(page, config) {
  const form = page.locator('#revenue-filters');
  const details = form.locator('details[data-revenue-filters]');
  const popup = page.locator('.search-select-popup:visible');
  const select = name => form.locator(`select[multiple][name="${name}"]`);
  const selected = name => select(name).evaluate(el => [...el.selectedOptions].map(o => o.value).sort());
  const submit = async () => {
    await Promise.all([page.waitForNavigation(), form.getByRole('button', {name: 'Применить'}).click()]);
    assert.equal(new URL(page.url()).pathname, '/dashboard/');
    assert.equal(await page.locator('h1').innerText(), 'Обзор показателей');
    assert.equal(await form.locator('.errorlist').count(), 0);
  };
  async function search(name, ...queries) {
    await form.locator(`select[multiple][name="${name}"] + .search-select-shell button`).click();
    const field = popup.getByRole('searchbox');
    // The construction-object tree also shows ancestors of matching sites.
    const options = popup.getByRole('option', name === 'objects' ? {name: 'КТП-1'} : {});
    for (const query of queries) {
      await field.fill(query);
      assert.equal(await options.count(), 1, `${name}: ${query}, ${await options.allTextContents()}`);
      await options.click();
    }
    await field.press('Escape');
  }
  const available = name => select(name).evaluate(el =>
    [...el.options].filter(o => o.value && !o.hidden && !o.disabled).map(o => o.value).sort());

  assert.equal(new URL(page.url()).pathname, '/dashboard/');
  assert.equal(await page.locator('h1').innerText(), 'Обзор показателей');
  await search('objects', 'КТП-1');
  assert.deepEqual(await selected('objects'), [String(config.site)]);
  await page.waitForFunction(ids => {
    const options = document.querySelectorAll('#revenue-filters select[name=work_sections] option');
    const available = [...options].filter(o => o.value && !o.hidden && !o.disabled);
    return available.length === ids.length && available.every(o => ids.includes(o.value));
  }, config.filters.work_sections.map(String));
  await details.locator(':scope > summary').click();
  // Both construction objects have a section called УЗА. Only КТП-1 should remain.
  assert.deepEqual(await available('work_sections'), config.filters.work_sections.map(String).sort());
  await search('work_sections', 'узА');
  assert.deepEqual(await available('complex_objects'), [String(config.filters.complex_objects[0])]);
  await search('work_sections', 'трас');
  await search('complex_objects', 'УЗА 32', 'пикет');
  await search('packages', 'линии');
  assert.equal((await available('work_items')).length, 2);
  await search('packages', 'земляные');
  await search('work_items', 'кабеля', 'траншеи');
  await search('brigade_group', 'монтаж', 'водител');
  await search('equipment_category', 'краны', 'ЭКСК');
  await submit();
  const applied = new URL(page.url()).searchParams;
  for (const [name, ids] of Object.entries(config.filters)) {
    const expected = ids.map(String).sort();
    assert.deepEqual(applied.getAll(name).sort(), expected, name);
    assert.deepEqual(await selected(name), expected, name);
  }
  const labels = await page.locator('[data-revenue-select]').allTextContents();
  assert(labels.includes('Прокладка кабеля') && labels.includes('Разработка траншеи'));
  assert(!labels.includes('Подключение') && !labels.includes('Монтаж знаков'));
  assert(await details.evaluate(el => el.open));
  await search('work_sections', 'трас');
  for (const name of ['complex_objects', 'packages', 'work_items']) {
    assert.deepEqual(await selected(name), [String(config.filters[name][0])], name);
  }
  await details.locator('[data-reset-revenue-filters]').click();
  for (const name of Object.keys(config.filters)) assert.deepEqual(await selected(name), [], name);
  await submit();
  const reset = new URL(page.url()).searchParams;
  for (const name of Object.keys(config.filters)) assert(!reset.has(name), name);
  assert.deepEqual(reset.getAll('objects'), [String(config.site)]);
  assert((await page.locator('[data-revenue-select]').allTextContents()).includes('Монтаж знаков'));
}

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
    if (config.filters) {
      await checkDashboardFilters(page, config);
      assert.deepEqual(errors, []);
      return;
    }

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
