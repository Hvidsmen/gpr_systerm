/* Run with node tests/browser/pivot_selection.js and Chromium on PATH. */
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const path = require('node:path');
const {chromium} = require('playwright');

(async () => {
  const executablePath = process.env.CHROMIUM || execFileSync('which', ['chromium'], {encoding: 'utf8'}).trim();
  const browser = await chromium.launch({executablePath, headless: true});
  try {
    const context = await browser.newContext({permissions: ['clipboard-read', 'clipboard-write']});
    const page = await context.newPage();
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('http://localhost/pivot/', route => route.fulfill({contentType: 'text/html', body: `
      <meta charset="utf-8"><input value="Фильтр"><p>Справка</p>
      <button data-sheet-copy>Копировать</button>
      <div class="matrix-scroll">
        <table id="pivot-result" data-sheet-grid cellpadding="12">
          <thead><tr><th rowspan="2">Объект</th><th colspan="2">Январь</th></tr>
          <tr><th>План</th><th>Факт</th></tr></thead>
          <tbody>
            <tr><th><button data-pivot-node>▾</button><span>=А1</span></th>
              <td data-value="1200.25" data-unit="шт">1 200,25</td><td data-value="-0.25" data-unit="шт">-0,25</td></tr>
            <tr hidden><th>Скрыто</th><td data-value="7">7</td><td data-value="8">8</td></tr>
            <tr id="child"><th>КТП&#9;1</th><td data-value="0" data-unit="м">0</td><td data-value="">—</td></tr>
            <tr><th>Сводка</th><td data-value="15.7" data-unit="%">15,7%</td><td data-value="">—</td></tr>
          </tbody>
        </table>
      </div>
      <div data-sheet-status>Выберите ячейки</div>
      <script>document.querySelector('[data-pivot-node]').onclick = () => {child.hidden = !child.hidden;};</script>
    `}));
    await page.goto('http://localhost/pivot/');
    await page.addScriptTag({path: path.resolve(__dirname, '../../static/planning/pivot_selection.js')});
    const read = () => page.evaluate(() => navigator.clipboard.readText());
    const copy = async () => { await page.keyboard.press('Control+c'); return read(); };
    const button = page.locator('[data-sheet-copy]');
    const selected = page.locator('.is-sheet-selected');
    const status = page.locator('[data-sheet-status]');
    const cells = page.locator('tbody tr:visible td');
    await cells.first().click();
    assert.equal(await copy(), '1200,25');
    await page.keyboard.press('Shift+ArrowRight');
    await page.keyboard.press('Shift+ArrowDown');
    assert.equal(await selected.count(), 4);
    assert.equal(await copy(), '1200,25\t-0,25\n0\t');
    assert.match((await status.innerText()).replace(/\s/g, ''), /Чисел3.*1200шт.*0м/);
    await page.keyboard.press('ArrowDown');
    assert.equal(await selected.count(), 1);
    await page.keyboard.press('ArrowLeft');
    assert.equal(await copy(), '15,7%');
    await cells.nth(3).dragTo(cells.first());
    assert.equal(await selected.count(), 4);
    await button.click();
    assert.equal(await read(), '1200,25\t-0,25\n0\t');
    await cells.nth(2).click({modifiers: ['Shift']});
    assert.equal(await selected.count(), 2);
    await page.keyboard.press('Escape');
    assert.equal(await selected.count(), 0);
    await button.click();
    assert.equal(await read(), "Объект\tЯнварь\t\n\tПлан\tФакт\n'=А1\t1200,25\t-0,25\nКТП 1\t0\t\nСводка\t15,7%\t");
    await cells.first().click();
    await page.locator('input').selectText();
    assert.equal(await copy(), 'Фильтр');
    await page.locator('p').selectText();
    assert.equal(await copy(), 'Справка');
    await page.locator('[data-pivot-node]').click();
    assert.equal(await selected.count(), 0);
    assert(await page.locator('#child').isHidden());
    await page.evaluate(() => Object.defineProperty(navigator, 'clipboard', {value: undefined, configurable: true}));
    await button.click();
    await page.evaluate(() => delete navigator.clipboard);
    const collapsed = await read();
    assert(collapsed.startsWith("Объект\tЯнварь"));
    assert(!collapsed.includes('КТП'));
    assert(await button.evaluate(element => element === document.activeElement));
    assert.deepEqual(errors, []);
    console.log('PASS: pivot range selection, TSV clipboard, visible rows, grouped totals and native copy');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
