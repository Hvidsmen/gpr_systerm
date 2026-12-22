const assert = require('node:assert/strict');
const {chromium} = require('playwright');

(async () => {
  const c = JSON.parse(process.env.DAY_SWITCH_CONFIG);
  const browser = await chromium.launch({executablePath: c.chromium, headless: true});
  try {
    const page = await browser.newPage({locale: 'ru-RU'});
    await page.context().addCookies([{name: 'sessionid', value: c.cookie, url: c.base}]);
    await page.route('**/*', route => route.request().url().startsWith(c.base + '/') ? route.continue() : route.abort());
    const problems = [], opened = [], saves = [];
    page.on('pageerror', error => problems.push(error.message));
    page.on('dialog', async dialog => { problems.push(dialog.type()); await dialog.dismiss(); });
    page.on('request', request => {
      if (request.isNavigationRequest()) opened.push(new URL(request.url()).searchParams.get('date'));
      if (request.url().endsWith('/production/batch-save/')) saves.push(request.postDataJSON().date);
    });
    const date = page.locator('[data-fact-selector] input[name=date]');
    const quantity = page.locator('[data-work-fact-row] [name$="-actual_quantity"]');
    async function checkDay(day) {
      await page.waitForURL(url => url.searchParams.get('date') === day);
      await page.locator('[data-production-form][data-lock-state="mine"]').waitFor();
      assert.equal(await page.locator('[data-fact-context] time').getAttribute('datetime'), day);
      assert.equal(await date.inputValue(), day);
    }

    await page.goto(c.base + c.path);
    await checkDay(c.yesterday);
    await quantity.fill('19,9995');
    await quantity.blur();
    assert.equal(await quantity.inputValue(), '20');
    await quantity.press('Control+ArrowUp');
    assert.equal(await quantity.inputValue(), '20.001');
    await quantity.fill('19.0001');
    await quantity.blur();
    assert.equal(await quantity.inputValue(), '19');
    await date.fill(c.today);
    await checkDay(c.today);
    assert.deepEqual(saves, [c.yesterday]);

    const reason = 'Не удалось сохранить объём работы';
    await page.route('**/production/batch-save/', route => {
      const {prefix} = route.request().postDataJSON().rows[0];
      return route.fulfill({status: 400, json: {
        error: reason, errors: [{prefix, fields: {actual_quantity: [reason]}}],
      }});
    }, {times: 1});
    await quantity.fill('2');
    // Exercise the explicit button without triggering the calendar change listener.
    await date.evaluate((input, value) => { input.value = value; }, c.yesterday);
    await page.getByRole('button', {name: 'Открыть день', exact: true}).click();
    const error = page.locator('[data-fact-selector] [data-day-switch-error]');
    await error.waitFor();
    assert.ok((await error.innerText()).includes(reason));
    await checkDay(c.today);
    assert.equal(await quantity.inputValue(), '2');
    assert.deepEqual(opened, [c.yesterday, c.today]);

    await page.locator(`[data-fact-date="${c.yesterday}"]`).click();
    await checkDay(c.yesterday);
    assert.equal(Number(await quantity.inputValue()), 19);
    await page.locator(`[data-fact-date="${c.today}"]`).click();
    await checkDay(c.today);
    assert.equal(Number(await quantity.inputValue()), 2);
    assert.deepEqual(opened, [c.yesterday, c.today, c.yesterday, c.today]);
    assert.deepEqual(saves, [c.yesterday, c.today, c.today]);

    // Saving from the keyboard must round even when the field has not lost focus.
    await quantity.fill('19.1235');
    const [saved] = await Promise.all([
      page.waitForResponse(response => response.url().endsWith('/production/batch-save/')),
      quantity.press('Control+s'),
    ]);
    assert.equal(saved.status(), 200);
    await page.waitForFunction(() => !window.productionAutoSave.pending);
    assert.equal(await quantity.inputValue(), '19.124');

    // External resource forms submit the draft for the open date first.
    for (const [section, resource, amount, target] of [
      ['labor', c.position, '4', c.yesterday],
      ['mechanization', c.equipment, '3', c.today],
    ]) {
      await page.locator(`[data-target-step="${section}"]`).click();
      await page.locator('[name="form-0-resource"]').selectOption(String(resource));
      await page.locator('[name="form-0-count"]').fill(amount);
      await date.fill(target);
      await page.waitForURL(url => url.searchParams.get('date') === target && url.searchParams.get('section') === section);
      assert.equal(await page.locator('[data-fact-context] time').getAttribute('datetime'), target);
    }
    assert.deepEqual(problems, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
