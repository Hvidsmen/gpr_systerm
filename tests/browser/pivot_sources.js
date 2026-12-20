const {chromium} = require('playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

const desktop = {width: 1480, height: 1080};
const button = (page, name) => page.getByRole('button', {name, exact: true});
const navigate = (page, action) => Promise.all([page.waitForNavigation(), action()]);
const build = page => navigate(page, () => button(page, 'Построить').click());

async function checkSelection(page) {
  const grid = page.locator('#pivot-result[data-sheet-grid]');
  const row = grid.locator('tbody .pivot-result-leaf').filter({
    has: page.locator('td[data-measure="fact"]:not([data-value=""])')
  }).first();
  const cells = row.locator('td[data-value]');
  const values = await cells.evaluateAll(items => items.slice(0, 3).map(cell => cell.dataset.value.replace('.', ',')));
  assert.equal(values.length, 3);
  assert.equal(await cells.first().evaluate(cell => getComputedStyle(cell).fontWeight), '400');
  const selected = grid.locator('.is-sheet-selected');
  const clipboard = () => page.evaluate(() => navigator.clipboard.readText());
  await cells.first().click();
  await page.keyboard.press('Shift+ArrowRight');
  assert.equal(await selected.count(), 2);
  assert.match(await page.locator('[data-sheet-status]').innerText(), /Чисел 2.*Сумма/);
  await page.keyboard.press('Control+c');
  assert.equal(await clipboard(), values.slice(0, 2).join('\t'));
  await page.keyboard.press('Escape');
  assert.equal(await selected.count(), 0);
  await cells.first().dragTo(cells.nth(2));
  assert.equal(await selected.count(), 3);
  await page.screenshot({path: '/tmp/pivot-selection.png'});
  await page.locator('[data-sheet-copy]').click();
  assert.equal(await clipboard(), values.join('\t'));

  const toggle = grid.locator('[data-pivot-node]').first();
  await toggle.click();
  assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
  assert.equal(await selected.count(), 0);
  assert(await row.isHidden());
  await page.locator('[data-sheet-copy]').click();
  const copied = await clipboard();
  assert(copied.includes('План\tФакт\tОтклонение'));
  assert.equal(copied.split('\n').length, await grid.locator('tr:visible').count());
  await page.locator('#pivot-expand-all').click();
  assert(await row.isVisible());
  await page.locator('[data-book-focus]').click();
  assert(await page.locator('[data-book-focus-copy]').isVisible());
  await cells.first().click();
  await page.locator('[data-book-focus-copy]').click();
  assert.equal(await clipboard(), values[0]);
  await page.keyboard.press('Escape');
  assert(await page.locator('[data-book-focus-copy]').isHidden());
}

async function checkExport(page, type, count) {
  const [file] = await Promise.all([
    page.waitForEvent('download'),
    page.locator('button[name=export][value=' + type + ']').click()
  ]);
  assert.match(file.suggestedFilename(), /\.xlsx$/);
  const bytes = fs.readFileSync(await file.path());
  assert.equal(bytes.subarray(0, 2).toString(), 'PK');
  for (let i = 1; i <= count; i++) assert(bytes.includes('xl/worksheets/sheet' + i + '.xml'));
  assert(!bytes.includes('xl/worksheets/sheet' + (count + 1) + '.xml'));
}

async function checkSheets(page) {
  const version = page.locator('[name=plan_version]');
  const gpr = await version.inputValue();
  const day = page.locator('[data-pivot-period=date]');
  await page.locator('[data-book-focus]').click();
  await navigate(page, () => day.click());
  assert.equal(await day.getAttribute('aria-pressed'), 'true');
  assert.equal(await page.locator('[data-book-focus]').getAttribute('aria-pressed'), 'true');
  for (const sheet of ['equipment', 'labor', 'works']) {
    const tab = page.locator('button[name=sheet][value=' + sheet + ']');
    await navigate(page, () => tab.click());
    assert.equal(await tab.getAttribute('aria-current'), 'page');
    assert.equal(await page.locator('[name=current_sheet]').inputValue(), sheet);
    assert.equal(await page.locator('[data-book-focus]').getAttribute('aria-pressed'), 'true');
    assert.equal(await version.inputValue(), gpr);
    if (sheet !== 'works') {
      assert(await page.locator('.book-empty').isVisible());
      assert(await page.locator('[data-sheet-copy]').isDisabled());
    }
  }
  await page.keyboard.press('Escape');
  assert.equal(await day.getAttribute('aria-pressed'), 'true');
  const viewport = page.locator('.pivot-result-scroll');
  await page.setViewportSize({width: 1200, height: 680});
  await viewport.scrollIntoViewIfNeeded();
  const sticky = () => viewport.evaluate(box => ({
    x: box.scrollLeft, y: box.scrollTop,
    left: box.querySelector('tbody th.matrix-label').getBoundingClientRect().left - box.getBoundingClientRect().left,
    top: box.querySelector('thead tr:last-child th').getBoundingClientRect().top - box.getBoundingClientRect().top
  }));
  const before = await sticky();
  await viewport.evaluate(box => box.scrollTo(450, 150));
  const after = await sticky();
  assert(after.x > 0 && after.y > 0, JSON.stringify(after));
  assert(Math.abs(before.left - after.left) < 2 && Math.abs(before.top - after.top) < 2);
  await page.screenshot({path: '/tmp/pivot-sheet-daily.png'});
  await page.setViewportSize({width: 390, height: 844});
  await page.evaluate(() => scrollTo(0, 0));
  await page.screenshot({path: '/tmp/pivot-source-mobile.png', fullPage: true});
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 2));
  await page.setViewportSize(desktop);
  const month = page.locator('[data-pivot-period=month]');
  await navigate(page, () => month.click());
  assert.equal(await month.getAttribute('aria-pressed'), 'true');
  assert.match(await page.locator('#pivot-result thead').textContent(), /Январь 2026/);
}

async function checkReorder(page, url) {
  const initial = {
    rows: ['complex_object', 'work'], columns: ['month'], measures: ['plan'], formulas: [], view: 'hierarchy',
    totals: {row_levels: ['complex_object'], column_levels: [], row_grand: true, column_grand: true, position: 'after'}
  };
  const reorderUrl = new URL(url);
  reorderUrl.searchParams.set('config', JSON.stringify(initial));
  await page.goto(reorderUrl.href);
  const settings = page.locator('.pivot-layout-settings>summary');
  await settings.click();
  await button(page, 'Выше: Работа / ресурс').click();
  const workTotal = page.locator('#pivot-row-subtotals label').filter({hasText: 'Работа / ресурс'}).locator('input');
  assert(await workTotal.isChecked());
  await build(page);
  const current = JSON.parse(await page.locator('#pivot-initial').textContent());
  assert.deepEqual(current.rows, ['work', 'complex_object']);
  assert.deepEqual(current.totals.row_levels, ['work']);
  assert(await page.locator('#pivot-result tbody tr[style="--pivot-depth:0"] td[data-value]').first().textContent());
  await settings.click();
  await workTotal.uncheck();
  await button(page, 'Ниже: Работа / ресурс').click();
  await button(page, 'Выше: Работа / ресурс').click();
  assert(!(await workTotal.isChecked()));
  await button(page, 'Включить все подытоги строк').click();
  assert(await workTotal.isChecked());
  await build(page);
}

(async () => {
  const c = JSON.parse(process.env.PIVOT_SOURCES_CONFIG);
  const browser = await chromium.launch({executablePath: c.chromium, headless: true, args: ['--no-sandbox']});
  try {
    const ctx = await browser.newContext({viewport: desktop, locale: 'ru-RU', permissions: ['clipboard-read', 'clipboard-write']});
    await ctx.addCookies([{name: 'sessionid', value: c.cookie, url: c.base}]);
    await ctx.route('**/*', route => {
      const url = route.request().url();
      if (url.startsWith(c.base)) return route.continue();
      if (url.includes('bootstrap') && url.includes('.css')) return route.fulfill({
        path: path.resolve(__dirname, '../../static/vendor/bootstrap-5.3.0/bootstrap.min.css'), contentType: 'text/css'
      });
      return route.abort();
    });
    const page = await ctx.newPage(), errors = [];
    page.setDefaultTimeout(5000);
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(c.base + c.url);
    assert.equal(await page.locator('[name=plan_type]').inputValue(), 'gpr');
    assert.equal(await page.locator('.pivot-layout-settings').evaluate(e => e.open), false);
    const heading = await page.locator('#pivot-result thead').textContent();
    for (const name of ['Январь 2026', 'План', 'Факт', 'Отклонение']) assert(heading.includes(name), heading);
    await page.screenshot({path: '/tmp/pivot-source-gpr.png', fullPage: true});
    await page.locator('#pivot-result').scrollIntoViewIfNeeded();
    await page.screenshot({path: '/tmp/pivot-readable-result.png'});
    await checkSelection(page);
    await checkExport(page, 'sheet', 1);
    await checkExport(page, 'book', 3);
    await page.locator('.book-extra summary').click();
    await navigate(page, () => page.locator('[name=works_q]').press('Enter'));
    assert(!new URL(page.url()).searchParams.has('export'));
    await checkSheets(page);
    await checkReorder(page, c.base + c.url);

    await navigate(page, () => page.locator('[name=plan_type]').selectOption('smg'));
    assert.equal(await page.locator('[name=plan_version]').inputValue(), '');
    await page.locator('[name=plan_version]').selectOption(String(c.smg));
    assert.equal(await page.locator('[name=start]').inputValue(), '2026-01-01');
    await build(page);
    assert.match(await page.locator('#pivot-result').textContent(), /777/);
    const search = page.locator('#pivot-table-search');
    await search.fill('нет такой работы');
    assert.equal(await page.locator('#pivot-result tbody tr:visible').count(), 0);
    await search.fill('');
    assert(await page.locator('#pivot-result tbody tr:visible').count());
    assert.deepEqual(errors, []);
    console.log('PASS: GPR/SMG source, selection and copy, workbook and sheet downloads, sheet layouts, sticky headers, search and mobile');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
