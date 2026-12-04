const {chromium}=require('playwright'),assert=require('node:assert/strict'),fs=require('node:fs');
const c=JSON.parse(process.env.PLAN_WORKBENCH_CONFIG);
(async()=>{
 const browser=await chromium.launch({executablePath:c.chromium,headless:true,args:['--no-sandbox']});
 try{
  const context=await browser.newContext({viewport:{width:1720,height:1050}});
  await context.grantPermissions(['clipboard-read','clipboard-write'],{origin:c.base});
  await context.route('**/*',route=>{const url=route.request().url();if(url.startsWith(c.base))return route.continue();
   if(url.endsWith('/bootstrap.min.css'))return route.fulfill({contentType:'text/css',body:fs.readFileSync('/tmp/catalogue-bootstrap.css')});
   if(url.endsWith('/bootstrap-icons.css'))return route.fulfill({contentType:'text/css',body:fs.readFileSync('/tmp/catalogue-bootstrap-icons.css')});return route.abort();});
  await context.addCookies([{name:'sessionid',value:c.cookie,url:c.base}]);
  const page=await context.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));
  async function addEquipmentCrew(){
   await page.locator('[data-plan-add-resource=equipment]').click();
   const dialog=page.locator('[data-plan-add-dialog]');
   assert(await dialog.getByRole('checkbox',{name:'Добавить экипаж из справочника',exact:true}).isChecked());
   await dialog.locator('[data-add-field=equipment] .search-select-button').click();
   const popup=dialog.locator('.search-select-popup:not([hidden])');
   await popup.locator('input').fill('Экскаватор с машинистом');
   await popup.getByRole('option',{name:'Экскаватор с машинистом',exact:true}).click();
   const daily=await page.locator('[data-plan-workbench]').getAttribute('data-plan-workbench')==='smg';
   if(daily){
    const pending=page.locator('[data-smg-section=work] .smg-day-input').first();
    await pending.fill(String(Number(await pending.inputValue())+1));
   }
   await Promise.all([page.waitForNavigation({waitUntil:'networkidle'}),dialog.getByRole('button',{name:'Добавить в план',exact:true}).click()]);
   const labor=await page.locator('[data-smg-section=labor]').innerText();assert(labor.includes('Машинист')&&labor.includes('Помощник'),'Adding equipment includes catalogue crew positions');
   const selector=daily?'.smg-day-input':'[data-plan-month-input]';
   const machine=()=>page.locator('[data-plan-entry][data-label="Экскаватор с машинистом"] '+selector).first();
   const people=()=>page.locator('[data-plan-entry][data-label="Машинист"] '+selector).first();
   const initial=Number(await people().inputValue());
   const resourceGroup=()=>machine().locator('xpath=ancestor::details[@data-smg-group][1]');
   const subtotal=()=>resourceGroup().locator('[data-plan-group-totals] [data-plan-total-after]');
   assert.equal(await resourceGroup().locator('[data-plan-group-totals] input').count(),0,'Subtotals are read-only');
   await machine().fill('1');
   await page.waitForFunction(({daily})=>{const group=document.querySelector('[data-plan-entry][data-label="Экскаватор с машинистом"]').closest('[data-smg-group]');return Math.abs(Number(group.querySelector('[data-plan-group-totals] [data-plan-total-after]').dataset.value)-1)<1e-8;},{daily});
   if(daily)assert.equal(await resourceGroup().locator('[data-plan-total-date="2026-01-01"]').getAttribute('data-value'),'1');
   await resourceGroup().locator(':scope>summary').click();assert(!(await resourceGroup().evaluate(node=>node.open)));
   assert(await resourceGroup().locator(daily?'[data-plan-group-totals] [data-plan-total-after]':'[data-plan-group-total-number]').isVisible(),'Collapsed groups retain the total');
   await resourceGroup().locator(':scope>summary').click();

   assert.equal(Number(await people().inputValue()),initial+1,'Crew follows machine immediately');
   async function persistCrew(){if(daily){assert(await page.evaluate(()=>window.smgSaveUI.flush()));return;}await Promise.all([page.waitForNavigation({waitUntil:'networkidle'}),page.locator('[data-plan-action-header] button[form=allocation-editor][value=save]').click()]);}
   await persistCrew();assert.equal(Number(await people().inputValue()),initial+1,'Crew count persists after save');
   await people().fill(String(initial+3));await persistCrew();
   await machine().fill('2');assert.equal(Number(await people().inputValue()),initial+4,'Additional people survive a machine-count change');
   await persistCrew();assert.equal(Number(await people().inputValue()),initial+4);
   // Catalogue edits open a separate tab and retain pending plan quantities.
   const pending=Number(await people().inputValue())+1;await people().fill(String(pending));
   const planUrl=page.url(),label=daily?'Рабочие':'Машинисты';
   const [card]=await Promise.all([context.waitForEvent('page'),page.locator('[data-plan-entry][data-label="Машинист"] [data-resource-catalogue]').click()]);
   await card.waitForLoadState('networkidle');
   await card.locator('#id_group + .search-select-shell .search-select-button').click();
   const choices=card.locator('.search-select-popup:not([hidden])');await choices.locator('input').fill(label);
   await choices.getByRole('option',{name:label,exact:true}).click();
   const cardForm=card.locator('form').filter({has:card.locator('#id_group')});
   await Promise.all([card.waitForNavigation({waitUntil:'networkidle'}),cardForm.locator('button[type=submit]').click()]);
   await card.close();assert.equal(page.url(),planUrl);assert.equal(Number(await people().inputValue()),pending);
   await persistCrew();if(daily)await page.reload({waitUntil:'networkidle'});assert((await page.locator('[data-smg-section=labor] [data-plan-group-name]').allTextContents()).some(text=>text.trim()===label));
   const [equipmentCard]=await Promise.all([context.waitForEvent('page'),page.locator('[data-plan-entry][data-label="Экскаватор с машинистом"] [data-resource-catalogue]').click()]);
   await equipmentCard.waitForLoadState('networkidle');assert.equal(await equipmentCard.locator('#id_name').inputValue(),'Экскаватор с машинистом');await equipmentCard.close();
   if(daily){
    const fillMachine=()=>page.locator('[data-plan-entry][data-label="Экскаватор с машинистом"] [data-smg-fill-month]');
    const fillPeople=()=>page.locator('[data-plan-entry][data-label="Машинист"] [data-smg-fill-month]');
    await fillMachine().fill('3');
    assert((await page.locator('[data-plan-entry][data-label="Экскаватор с машинистом"] .smg-day-input').evaluateAll(inputs=>inputs.map(input=>input.value))).every(value=>value==='3'));
    await persistCrew();
    await fillPeople().fill('7');assert((await page.locator('[data-plan-entry][data-label="Машинист"] .smg-day-input').evaluateAll(inputs=>inputs.map(input=>input.value))).every(value=>value==='7'));
    await persistCrew();await fillMachine().fill('4');assert((await page.locator('[data-plan-entry][data-label="Машинист"] .smg-day-input').evaluateAll(inputs=>inputs.map(input=>input.value))).every(value=>value==='8'));
    await persistCrew();
    assert.equal(await resourceGroup().locator('[data-plan-group-totals] [data-plan-total-after]').getAttribute('data-value'),'4');
    const peopleGroup=page.locator('[data-plan-entry][data-label="Машинист"]').locator('xpath=ancestor::details[@data-smg-group][1]');
    assert.equal(await peopleGroup.locator('[data-plan-group-totals] [data-plan-total-after]').getAttribute('data-value'),'8');
    await page.locator('#smg-search').fill('Экскаватор с машинистом');
    assert((await resourceGroup().locator('[data-plan-group-total-caption]').innerText()).includes('фильтру'));
    assert.equal(await page.locator('[data-smg-section=equipment] [data-plan-section-totals] [data-plan-total-after]').getAttribute('data-value'),'4');
    await page.locator('#smg-reset').click();
    // Every body and subtotal uses exactly the one shared calendar axis.
    async function calendarAligned(){
     const result=await page.evaluate(()=>{const grid=document.querySelector('[data-smg-calendar-grid]'),head=grid.querySelector('[data-smg-calendar-date]'),date=head.dataset.smgCalendarDate,x=head.getBoundingClientRect().x;
      const cells=[...grid.querySelectorAll('[data-smg-day-cell][data-date="'+date+'"],[data-plan-total-date="'+date+'"]')].filter(cell=>cell.getClientRects().length);
      return {count:cells.length,offsets:cells.map(cell=>cell.getBoundingClientRect().x-x)};});
     assert(result.count>=4);assert(result.offsets.every(value=>Math.abs(value)<=2),'SMG date columns diverged: '+JSON.stringify(result));
    }
    assert.equal(await page.locator('[data-smg-calendar-header]').count(),1);await calendarAligned();
    await page.locator('[data-smg-calendar-header-scroll]').evaluate(el=>el.scrollLeft=700);
    await page.waitForFunction(()=>Math.abs(document.querySelector('[data-smg-calendar-scroll]').scrollLeft-700)<1);await calendarAligned();
    await page.locator('[data-smg-calendar-scroll]').evaluate(el=>el.scrollLeft=350);
    await page.waitForFunction(()=>Math.abs(document.querySelector('[data-smg-calendar-header-scroll]').scrollLeft-350)<1);await calendarAligned();
    await page.locator('[data-smg-section=labor]').evaluate(el=>window.scrollTo(0,el.getBoundingClientRect().top+scrollY-350));
    const sticky=await page.locator('[data-smg-calendar-header]').evaluate(el=>({top:el.getBoundingClientRect().top,want:parseFloat(getComputedStyle(el).top)}));
    assert(Math.abs(sticky.top-sticky.want)<2,'Calendar header must stick below the existing action bars');
    await page.screenshot({path:'/tmp/smg-shared-calendar-sticky.png',animations:'disabled'});
    await page.locator('[data-smg-calendar-header-scroll]').evaluate(el=>el.scrollLeft=0);
    // Disabled/closed day controls must never be filled by the monthly action.
    await machine().evaluate(input=>input.disabled=true);await fillMachine().fill('5');
    assert.equal(await machine().inputValue(),'4');
    assert((await page.locator('[data-plan-entry][data-label="Экскаватор с машинистом"] .smg-day-input').evaluateAll(inputs=>inputs.slice(1).map(input=>input.value))).every(value=>value==='5'));
    await persistCrew();assert.equal(await machine().inputValue(),'4');
   }


  }
  await page.goto(c.base+c.gpr,{waitUntil:'networkidle'});
  const gprAdd=await page.locator('.plan-workbench-add').innerText();
  async function assertHierarchy(){
   assert((await page.locator('[data-plan-level=section] > summary').first().innerText()).includes('Системы безопасности'));
   assert((await page.locator('[data-plan-level=object] > summary').first().innerText()).includes('УЗА 26'));
   assert((await page.locator('[data-plan-level=package] > summary').first().innerText()).includes('Монтаж системы'));
   assert.equal(await page.locator('[data-plan-level=section] [data-plan-level=object] [data-plan-level=package]').count(),1);
  }
  await assertHierarchy();
  await page.locator('[data-plan-level-select]').selectOption('package');await page.locator('[data-plan-fold-level=false]').click();
  assert(!(await page.locator('[data-plan-level=package]').evaluate(node=>node.open)));
  await page.locator('[data-plan-copy-table]').click();assert((await page.evaluate(()=>navigator.clipboard.readText())).includes('20'),'Folded works must remain in Excel copying');
  await page.reload({waitUntil:'networkidle'});assert(!(await page.locator('[data-plan-level=package]').evaluate(node=>node.open)),'Fold state should survive reload');
  await page.locator('[data-plan-level-select]').selectOption('package');await page.locator('[data-plan-fold-level=true]').click();
  assert(await page.locator('[data-plan-level=package]').evaluate(node=>node.open));

  await page.locator('.plan-extra-filters > summary').click();
  assert.equal(await page.locator('[data-plan-multi-filters] .rg-multi').count(),6);
  await page.locator('[data-plan-filter=work] summary').click();await page.locator('[data-plan-filter=work] input[type=checkbox]').first().check();
  assert.equal(await page.locator('[data-plan-filter=work] input:checked').count(),1);
  await page.locator('#smg-reset').click();assert.equal(await page.locator('[data-plan-multi-filters] input:checked').count(),0);
  await page.locator('#smg-search').fill('Нет такой позиции');assert(await page.locator('#smg-empty').isVisible());await page.locator('#smg-reset').click();
  await page.locator('.plan-extra-filters > summary').click();

  const field=id=>page.locator('[data-plan-month-input][data-item="'+id+'"]');
  assert.equal(await field(c.a).inputValue(),'20');assert.equal(await page.locator('[data-plan-month-input]').count(),2);
  await field(c.a).fill('42');
  assert.equal(await page.locator('[data-computed-source] [data-plan-number]').innerText(),'0');
  assert((await page.locator('[data-plan-save-status]').innerText()).includes('изменения'),JSON.stringify({errors,state:await page.locator('[data-plan-save-status]').innerText(),form:await field(c.a).evaluate(el=>({nativePrefix:el.closest('[data-plan-entry]').dataset.nativePrefix,native:document.getElementById('allocation-editor')?.dataset.dirty,api:!!window.gprSaveUI}))}));
  async function save(){await Promise.all([page.waitForNavigation({waitUntil:'networkidle'}),page.locator('[data-plan-action-header] button[form=allocation-editor][value=save]').click()]);}
  await save();assert.equal(await field(c.a).inputValue(),'42');assert.equal(await page.locator('[data-plan-save-status]').innerText(),'Сохранено');
  await page.getByRole('button',{name:'Параметры',exact:true}).first().click();assert(await page.locator('[data-plan-settings-dialog]').isVisible());await page.locator('[data-plan-apply-settings]').click();assert.equal(await page.locator('[data-plan-save-status]').innerText(),'Сохранено');
  await page.locator('[data-open-branch=object]:visible').click();
  let branch=page.locator('#planning-branch-picker');await branch.locator('select[name=selection]').selectOption('object:'+c.facility);
  assert(await branch.locator('[data-branch-composition]').isVisible());
  assert.equal(await branch.locator('[name=branch_selections]').count(),2);assert.equal(await branch.locator('[name=branch_selections]:checked').count(),2);
  await branch.locator('[name=branch_selections][value="item:'+c.a+'"]').uncheck();
  await Promise.all([page.waitForNavigation({waitUntil:'networkidle'}),branch.locator('[data-submit-branch]').click()]);
  assert.equal(await field(c.a).inputValue(),'42');assert.equal(await field(c.b).inputValue(),'0');
  await page.locator('[data-open-branch=package]:visible').click();branch=page.locator('#planning-branch-picker');
  await branch.locator('select[name=selection]').selectOption('package:'+c.package);
  assert(await branch.locator('[data-branch-composition]').isVisible());assert.equal(await branch.locator('[name=branch_selections]:checked').count(),2);
  await branch.locator('[name=branch_selections][value="item:'+c.a+'"]').uncheck();assert.equal(await branch.locator('[name=branch_selections]:checked').count(),1);
  await branch.locator('[data-close-branch]').last().click();
  await page.locator('[data-open-branch=work]:visible').click();
  branch=page.locator('#planning-branch-picker');await branch.locator('[data-branch-search]').fill('Оборудованиы');
  assert.equal(await branch.locator('[data-branch-work-list] .branch-work-option').count(),1,'One typo must not hide a catalogue work');
  assert((await branch.locator('[data-branch-work-list] .branch-work-option').innerText()).includes('уже в плане'));
  await branch.locator('[data-branch-search]').fill('Оборудование');
  assert.equal(await branch.locator('[data-branch-object-filter] .search-select-button,[data-branch-package-filter] .search-select-button,select[name=selection] + .search-select-shell .search-select-button').count(),3,'Object, package and work filters must be searchable');
  const foundWork=branch.locator('[data-branch-work-list] .branch-work-option');
  await foundWork.locator('input[type=checkbox]').check();assert.equal(await branch.locator('select[name=selection]').inputValue(),'item:'+c.b);
  await Promise.all([page.waitForNavigation({waitUntil:'networkidle'}),branch.locator('[data-submit-branch]').click()]);
  assert.equal(await field(c.a).inputValue(),'42');await field(c.b).fill('30');
  assert.equal(await page.locator('[data-computed-source] [data-plan-number]').innerText(),'10');
  const equipment=page.locator('[data-smg-section=equipment] [data-plan-entry]').first();
  await equipment.locator('[data-field=count]').fill('3');assert.equal(await equipment.locator('[data-field=hours]').count(),0);
  await Promise.all([page.waitForNavigation({waitUntil:'networkidle'}),page.locator('[data-plan-add-resource=labor]').click()]);const add=page.locator('[data-plan-add-dialog]');await add.waitFor({state:'visible'});
  await add.locator('select[name=brigade]').selectOption(String(c.brigade),{force:true});
  await Promise.all([page.waitForNavigation({waitUntil:'networkidle'}),add.getByRole('button',{name:'Добавить в план',exact:true}).click()]);
  const measure=field(c.b).locator('xpath=ancestor::tr');await measure.locator('[data-plan-copy-row]').click();assert.equal(await page.evaluate(()=>navigator.clipboard.readText()),'30');
  await page.locator('[data-plan-copy-table]').click();let copy=await page.evaluate(()=>navigator.clipboard.readText());assert(copy.includes('42')&&copy.includes('30')&&!copy.includes('Маш·ч')&&!copy.includes('Чел·ч'));
  const columns=copy.split('\r\n').map(line=>line.split('\t').length);assert(columns.every(n=>n===columns[0]),'TSV columns must align in Excel');
  assert(await page.locator('[data-smg-section=labor] [data-plan-month-input]').count());
  assert.equal(await page.locator('[data-smg-section=equipment] > summary [data-plan-section-totals]').count(),1);
  assert(!(await page.locator('[data-smg-section=equipment] > summary [data-plan-section-totals]').evaluate(node=>Boolean(node.previousElementSibling&&node.previousElementSibling.hasAttribute('data-smg-group')))));
  await addEquipmentCrew();
  await page.screenshot({path:'/tmp/unified-gpr-wide.png',fullPage:false});
  await page.goto(c.base+c.report,{waitUntil:'networkidle'});
  const resourceTotal=page.locator('[data-matrix-section=equipment] > .report-calendar-summary');assert.equal(await resourceTotal.count(),1);
  assert.equal(await page.locator('[data-report-heading]').count(),1);
  assert.equal(await page.locator('[data-resource-section-total=equipment]').count(),0);
  assert.equal(await page.locator('summary').filter({hasText:'Итого: Техника'}).count(),0);
  assert((await page.locator('label[for=id_labor_q]').textContent()).includes('Должность'));
  assert((await page.locator('label[for=id_brigade_group]').textContent()).includes('Группа должностей'));
  await resourceTotal.scrollIntoViewIfNeeded();await page.screenshot({path:'/tmp/planning-report-header-totals.png'});
  await page.locator('[data-report-head-scroll]').evaluate(el=>el.scrollLeft=200);
  await page.waitForFunction(()=>Math.abs(document.querySelector('[data-report-head-scroll]').scrollLeft-document.querySelector('[data-report-body]').scrollLeft)<1);

  await page.goto(c.base+c.smg,{waitUntil:'networkidle'});await assertHierarchy();assert.equal(await page.locator('.plan-workbench-add').innerText(),gprAdd);
  assert.equal(await page.locator('[data-plan-month-input]').count(),0);assert.equal(await page.locator('.smg-day-input').count(),31);
  const workTotal=page.locator('[data-smg-total-input]').first();await workTotal.fill('31');await workTotal.press('Tab');
  assert((await page.locator('[data-smg-section=work] .smg-day-input').evaluateAll(inputs=>inputs.map(input=>input.value))).every(value=>value==='1'));
  assert(await page.evaluate(()=>window.smgSaveUI.flush()));
  await page.locator('[data-smg-total-input]').first().fill('62');await page.locator('[data-smg-total-input]').first().press('Tab');
  assert((await page.locator('[data-smg-section=work] .smg-day-input').evaluateAll(inputs=>inputs.map(input=>input.value))).every(value=>value==='2'));
  assert(await page.evaluate(()=>window.smgSaveUI.flush()));
  assert.equal(await page.locator('[data-workbench-year]').count(),1);
  await page.locator('[data-plan-copy-table]').click();await page.waitForFunction(async()=>{const text=await navigator.clipboard.readText();return text.split('\r\n')[0].split('\t').length===34;});copy=await page.evaluate(()=>navigator.clipboard.readText());assert.equal(copy.split('\r\n')[0].split('\t').length,34);
  await addEquipmentCrew();
  await page.screenshot({path:'/tmp/unified-smg-wide.png',fullPage:false});
  for(const url of [c.gpr,c.smg]){
   await page.goto(c.base+url,{waitUntil:'networkidle'});await page.setViewportSize({width:390,height:844});
   await page.waitForFunction(()=>document.getElementById('sidebar').getBoundingClientRect().right<=1);
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2),'Common editor overflows mobile viewport');
   await page.screenshot({path:url===c.gpr?'/tmp/unified-gpr-mobile.png':'/tmp/unified-smg-mobile.png'});
  }
  await context.addCookies([{name:'sessionid',value:c.manager_cookie,url:c.base}]);await page.goto(c.base+c.gpr,{waitUntil:'networkidle'});
  assert.equal(await page.locator('[data-smg-section=work] [data-plan-month-input]').count(),0);
  assert(await page.locator('[data-smg-section=equipment] [data-plan-month-input]').count());
  await context.addCookies([{name:'sessionid',value:c.cookie,url:c.base}]);
  await page.goto(c.base+c.catalogue+'?name=JCB',{waitUntil:'networkidle'});
  assert.equal(await page.locator('[data-equipment-type]').count(),1);
  assert((await page.locator('[data-equipment-type]>summary').innerText()).includes('Экскаватор с машинистом'));
  assert((await page.locator('[data-equipment-type] tbody').innerText()).includes('JCB 3CX'));
  await page.screenshot({path:'/tmp/equipment-type-tree-mobile.png'});
  await page.goto(c.base+c.type_edit,{waitUntil:'networkidle'});
  assert.equal(await page.locator('select[name=parent]').inputValue(),String(c.crew_type));
  assert(await page.locator('label[for=id_parent]').isVisible());
  assert.deepEqual(errors,[]);console.log('Unified workbench browser: shared controls, partial complex edits, save/reload, scoped work addition, resource edits, row/table TSV copying, manager rights and mobile passed.');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1);});
