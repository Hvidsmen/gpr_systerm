const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../..');

(async () => {
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM || '/usr/bin/chromium', headless: true});
  try {
    const page = await browser.newPage();
    const picker = fs.readFileSync(path.join(root, 'templates/production/_people_picker.html'), 'utf8');
    await page.route('http://dispatcher.test/**', route => {
      const url = new URL(route.request().url());
      if (url.pathname === '/employees/search/') {
        const occupied = url.searchParams.get('q') === 'Иванов' && url.searchParams.get('shift') === '1';
        const person = {id: 42, name: 'Иванов Иван', group: 2, text: 'Объект'};
        return route.fulfill({json: {
          items: occupied ? [] : [person], total: occupied ? 0 : 1, page: 1, pages: 1,
          blocked: occupied ? [{...person, construction_object: 8, construction_object_name: 'Участок 8', shift: 1, activity: 123}] : []
        }});
      }
      return route.fulfill({contentType: 'text/html', body: `
        <form data-production-form><input name="construction_object" value="7">
        <input name="date" value="2026-12-12"><div data-rows="labor"></div></form>
        <input id="production-employee-search-url" value="/employees/search/">
        <template id="empty-labor"><select name="labor-0-planning_position"><option value="">Все</option></select></template>
        <button data-person-bulk-open>Выбрать</button>${picker}`});
    });
    await page.goto('http://dispatcher.test/production/day-workspace/?construction_object=7&entry_step=2');
    await page.evaluate(() => {
      document.querySelector('[data-production-form]').productionEmployeeAvailability = () => ({available:true, label:''});
    });
    await page.addScriptTag({path: path.join(root, 'static/production/people_picker.js')});
    await page.click('[data-person-bulk-open]');
    await page.waitForSelector('[data-people-list] strong');
    await page.fill('[data-people-search]', 'Иванов');
    await page.waitForSelector('[data-people-empty] a, [data-people-error]:not(:empty)', {timeout: 5000});
    assert.equal(await page.textContent('[data-people-error]'), '');
    const link = page.locator('[data-people-empty] a');
    assert.match(await link.innerText(), /Иванов Иван.*Участок 8.*День/);
    const target = new URL(await link.getAttribute('href'));
    assert.equal(target.origin + target.pathname, 'http://dispatcher.test/production/day-workspace/');
    assert.deepEqual(Object.fromEntries(target.searchParams), {
      construction_object:'8', date:'2026-12-12', section:'works', entry_step:'2', focus_person:'123'
    });
    await page.selectOption('[data-people-shift]', '2');
    await page.waitForSelector('[data-people-list] strong');
    assert.equal(await page.locator('[data-people-empty] a').count(), 0);
    assert.equal(await page.textContent('[data-people-error]'), '');
    console.log('PASS: occupied employee links to the existing shift and is available at night.');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
