// npm install --no-save playwright && npx playwright install chromium
// node tests/forms.browser.test.cjs (CHROMIUM_PATH may select a system browser)
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');

(async () => {
  const browser = await chromium.launch({headless:true,
    ...(process.env.CHROMIUM_PATH ? {executablePath:process.env.CHROMIUM_PATH} : {}),
    args:['--no-sandbox']});
  try {
    const page = await browser.newPage({viewport:{width:390,height:844}});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.setContent(`<main class="main-content"><form id="form">
      <label for="resource">Бригада</label><div id="original-parent">
      <select name="resource" id="resource" required><option value="">---------</option>
      <option value="1">Сварочно-монтажная бригада</option><option value="2">Буровая бригада</option>
      <option value="3" disabled>Недоступная бригада</option></select></div>
      <label for="objects">Объекты</label><select name="objects" id="objects" multiple>
      <option value="a">Объект Ёлка</option><option value="b">Строительный объект</option></select>
      <fieldset id="locked" disabled><select id="disabled"><option>Закрытый</option></select></fieldset>
      <div id="rows"></div><button type="submit">Сохранить</button><button type="reset">Сбросить</button>
      </form></main>`);
    await page.addStyleTag({path:path.resolve('static/core/forms.css')});
    await page.addScriptTag({path:path.resolve('static/core/forms.js')});
    const popup = page.locator('.search-select-popup:not([hidden])');
    const single = page.locator('#original-parent .search-select-button');
    assert.equal(await page.locator('#resource').evaluate(s => s.parentElement.id), 'original-parent');
    await page.evaluate(() => {window.changed=0;document.querySelector('#resource').addEventListener('change',()=>window.changed++);});
    await page.locator('button[type=submit]').click();
    await page.locator('.search-select-validation:not([hidden])').waitFor();
    await single.click();
    await popup.locator('input').fill('свар монтаж');
    assert.equal(await popup.locator('[role=option]').count(), 1);
    await popup.locator('input').press('Enter');
    assert.equal(await page.locator('#resource').inputValue(), '1');
    assert.equal(await page.evaluate(() => window.changed), 1);
    assert.equal(await page.evaluate(() => new FormData(document.querySelector('#form')).get('resource')), '1');
    await single.press('ArrowDown');
    await popup.locator('input').fill('несуществующий');
    assert.equal(await popup.locator('[role=status]').textContent(), 'Ничего не найдено');
    await popup.locator('input').press('Escape');
    assert.equal(await single.getAttribute('aria-expanded'), 'false');
    const multi = page.locator('#objects + .search-select-shell .search-select-button');
    await multi.click();
    await popup.locator('input').fill('елка');
    // A background form update must not remove the option under the pointer.
    await popup.locator('[role=option]').hover();
    await page.mouse.down();
    try {
      await page.locator('button[type=submit]').evaluate(async button => {
        button.disabled = true;
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        button.disabled = false;
      });
    } finally {
      await page.mouse.up();
    }
    assert.equal(await page.locator('#objects').inputValue(), 'a');
    await popup.locator('input').fill('строит');
    await popup.locator('[role=option]').click();
    assert.deepEqual(await page.evaluate(() => new FormData(document.querySelector('#form')).getAll('objects')), ['a','b']);
    await popup.locator('.search-select-clear').click();
    assert.deepEqual(await page.evaluate(() => new FormData(document.querySelector('#form')).getAll('objects')), []);
    await popup.locator('input').press('Escape');
    assert.equal(await page.locator('#locked .search-select-button').isDisabled(), true);
    await page.locator('#locked').evaluate(f=>f.disabled=false);
    await page.waitForFunction(()=>!document.querySelector('#locked .search-select-button').disabled);
    await page.evaluate(() => {
      const s=document.querySelector('#resource');s.innerHTML='<option value="9">Новая бригада</option>';
      document.querySelector('#rows').innerHTML='<select name="dynamic"><option value="d">Добавленная строка</option></select>';
    });
    await page.waitForFunction(()=>document.querySelector('#original-parent .search-select-label').textContent==='Новая бригада');
    await page.locator('#rows .search-select-button').waitFor();
    await single.click();
    assert.equal(await popup.locator('[role=option]').count(),1);
    const box=await popup.boundingBox();
    assert.ok(box.x>=0 && box.x+box.width<=391, 'Popup fits mobile viewport');
    await popup.locator('input').press('Escape');
    await page.locator('button[type=reset]').click();
    assert.equal(await page.locator('#resource').inputValue(),'9');
    await page.locator('#rows select').evaluate(s=>s.remove());
    await page.waitForFunction(()=>!document.querySelector('#rows .search-select-shell'));
    // The native dialog top layer must contain the popup, including its search focus.
    await page.evaluate(() => {
      const dialog=document.createElement('dialog');dialog.id='resource-dialog';
      dialog.style.cssText='width:650px;max-width:calc(100vw - 32px);padding:24px;overflow:auto';
      dialog.innerHTML='<form><label for="modal-equipment">Техника</label><select id="modal-equipment" name="equipment"><option value="">---------</option><option value="gear">Экскаватор</option></select><label for="modal-position">Должность</label><select id="modal-position" name="position"><option value="">---------</option><option value="person">Машинист экскаватора</option></select><button type="button">Добавить в план</button></form>';
      document.querySelector('main').append(dialog);
    });
    const dialog=page.locator('#resource-dialog');
    await dialog.locator('.search-select-button').first().waitFor({state:'attached'});
    for(const width of [1440,390]) {
      await page.setViewportSize({width,height:844});
      await dialog.evaluate(node=>node.showModal());
      for(const [id,value] of [['modal-equipment','gear'],['modal-position','person']]) {
        const button=page.locator('#'+id+' + .search-select-shell .search-select-button');
        await button.click();
        assert.equal(await popup.evaluate(node=>node.closest('dialog')?.id),'resource-dialog');
        await popup.locator('input').fill('экскаватор');
        assert(await popup.locator('input').evaluate(node=>node===document.activeElement),'Dialog allows focus in dropdown search');
        assert(await popup.locator('[role=option]').evaluate(node=>{const r=node.getBoundingClientRect();return node.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));}),'Dropdown is above the modal backdrop and can be clicked');
        await popup.locator('[role=option]').click();
        assert.equal(await page.locator('#'+id).inputValue(),value);
        await button.click();await popup.locator('input').press('Escape');
        assert(await dialog.evaluate(node=>node.open),'Escape closes the dropdown without closing its dialog');
      }
      await dialog.locator('.search-select-button').first().click();
      await dialog.evaluate(node=>node.close());
      await popup.waitFor({state:'hidden'});
    }
    // Scoped object selectors keep ancestors while searching and show connecting lines.
    await page.evaluate(()=>{
      const select=document.createElement('select');select.id='object-tree';select.name='object';
      select.innerHTML='<option value="">Не выбрано</option><option value="" disabled data-object-id="10" data-object-label="КТП" data-object-path="КТП" data-object-ancestors="[]" data-object-depth="0" data-object-context="true">КТП</option><option value="11" data-object-id="11" data-object-label="КТП-1 Нефтепровод" data-object-path="КТП → КТП-1 Нефтепровод" data-object-ancestors="[10]" data-object-depth="1">КТП-1 Нефтепровод</option><option value="12" data-object-id="12" data-object-label="КТП-2 Нефтепровод" data-object-path="КТП → КТП-2 Нефтепровод" data-object-ancestors="[10]" data-object-depth="1">КТП-2 Нефтепровод</option>';
      document.querySelector('main').append(select);
    });
    const tree=page.locator('#object-tree + .search-select-shell .search-select-button');await tree.waitFor();await tree.click();
    assert.equal(await popup.locator('.search-select-tree-guide').count(),2);
    await popup.locator('input').fill('КТП-2');
    assert.equal(await popup.locator('[role=option]').count(),2);
    assert.equal(await popup.locator('[role=option]').first().isDisabled(),true);
    await page.screenshot({path:'/tmp/object-selector-tree.png',animations:'disabled'});
    await popup.locator('input').press('ArrowDown');await popup.locator('input').press('Enter');
    assert.equal(await page.locator('#object-tree').inputValue(),'12');
    assert.equal(await tree.textContent(),'КТП → КТП-2 Нефтепровод');
    assert.deepEqual(errors, []);
    console.log('Searchable forms: passed validation, search, keyboard, multiple values, dependent options, dynamic rows, disabled fields, mobile layout and native dialog dropdowns.');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
