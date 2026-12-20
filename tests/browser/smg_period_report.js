const {chromium}=require('playwright'),fs=require('fs'),assert=require('assert');
(async()=>{
 const c=JSON.parse(process.env.SMG_PERIOD_CONFIG),browser=await chromium.launch({executablePath:c.chromium,headless:true,args:['--no-sandbox']}),context=await browser.newContext({viewport:{width:1440,height:1000},acceptDownloads:true}),errors=[];
 await context.addCookies([{name:'sessionid',value:c.cookie,url:c.base}]);
 await context.route('**/*',route=>{const url=route.request().url();if(url.startsWith(c.base))return route.continue();if(url.includes('bootstrap')&&url.includes('.css'))return route.fulfill({body:fs.readFileSync('/tmp/catalogue-bootstrap.css'),contentType:'text/css'});return route.abort();});
 const page=await context.newPage();page.on('pageerror',error=>errors.push(error.message));
 const inputPath=new URL(c.path,c.base).pathname;
 let writes=0;page.on('request',request=>{if(['POST','PATCH','PUT','DELETE'].includes(request.method())&&new URL(request.url()).pathname===inputPath)writes++;});
 const foldState=async(scope,expanded)=>{
  assert(await scope.locator('[data-report-toggle]').evaluateAll((nodes,value)=>nodes.every(el=>el.getAttribute('aria-expanded')===String(value)),expanded));
  assert(await scope.locator('[data-report-branch]').evaluateAll((nodes,value)=>nodes.every(el=>el.hidden===!value),expanded));
  assert(await scope.locator('details.production-report-section, details.production-report-days').evaluateAll((nodes,value)=>nodes.every(el=>el.open===value),expanded));
 };
 const foldAll=async(scope,expanded)=>{await scope.locator(expanded?'[data-report-expand]':'[data-report-collapse]').click();await foldState(scope,expanded);};
 const layout=(report,key)=>report.locator(`[data-smg-work-layout="${key}"]`);
 const measures=['plan','actual','deviation','percent'];
 const measure=(report,key)=>report.locator(`[data-report-measure-toggle][value="${key}"]`);
 const checkMeasures=async(report,visible,daily=false)=>{
  const works=report.locator('[data-period-panel="works"]');
  const toggles=report.locator('[data-report-measure-toggle]');
  assert.deepEqual(await toggles.evaluateAll(nodes=>nodes.map(el=>el.value)),measures);
  assert.deepEqual(await toggles.evaluateAll(nodes=>nodes.filter(el=>el.checked).map(el=>el.value)),visible);
  if(!daily){
   for(const selector of ['thead tr','tr[data-work-total]']){
    const cells=works.locator(selector).first().locator('[data-report-measure]:visible');
    assert.deepEqual(await cells.evaluateAll(nodes=>nodes.map(el=>el.dataset.reportMeasure)),visible);
   }
   return;
  }
  const blocks=await works.locator('tbody.report-day-block:visible').evaluateAll(nodes=>nodes.map(block=>{
   const rows=[...block.querySelectorAll('tr[data-report-measure]')].filter(row=>row.getClientRects().length);
   const label=rows[0]?.querySelector('[data-day-label]');
   return {measures:rows.map(row=>row.dataset.reportMeasure),span:label?.rowSpan};
  }));
  assert(blocks.length>0);
  for(const block of blocks)assert.deepEqual(block,{measures:visible,span:visible.length});
 };
 const checkObjectOrder=async(report,daily)=>{
  const works=report.locator('[data-period-panel="works"]');
  await works.locator('[data-report-toggle]').filter({hasText:'ПК-1'}).first().waitFor();
  assert.equal(await layout(report,'object').getAttribute('aria-pressed'),'true');
  assert.equal(await layout(report,'work').getAttribute('aria-pressed'),'false');
  const exportUrl=new URL(await report.locator('[data-period-export]').getAttribute('href'),c.base);
  assert.equal(exportUrl.searchParams.get('work_layout'),'object');
  if(daily)assert.equal(exportUrl.searchParams.get('by_day'),'1');
  for(const n of [1,2]){
   const toggle=works.locator('[data-report-toggle]').filter({hasText:'ПК-'+n});
   const table=toggle.locator('xpath=ancestor::table[1]');
   const branch=table.locator(`[data-report-branch="${await toggle.getAttribute('data-report-toggle')}"]`).filter({hasText:'Установка камеры'});
   assert(await branch.isVisible());
   const value=field=>branch.locator(daily?`[data-report-measure="${field}"] .report-day-period`:`td[data-report-measure="${field}"]`).innerText();
   assert.equal((await value('plan')).trim(),String(n+1));
   assert.equal((await value('actual')).trim(),String(n));
   await toggle.click();assert(await branch.isHidden());
   await toggle.click();assert(await branch.isVisible());
  }
 };
 await page.goto(c.base+c.path);
 const panel=page.locator('[data-smg-period]'),work=page.locator('[data-work-fact-row]').filter({has:page.locator(`[name$="-project_work"][value="${c.work}"]`)});
 assert.equal(await page.locator('.production-steps [data-step]').count(),6);
 await work.locator('[name$="-actual_quantity"]').fill('4');
 await page.locator('[data-step="6"]').click();
 await page.waitForFunction(()=>document.querySelector('[data-period-state]').textContent.includes('Обновлено'));
 assert(await panel.isVisible());assert(await page.locator('[data-entry-step="5"]').isHidden());
 const row=panel.locator('#smg-period-works tbody tr').first();
 assert.equal((await row.locator('td').nth(1).innerText()).trim(),'12');
 assert((await row.locator('td').nth(2).innerText()).startsWith('6'));
 const selectTab=async key=>{await panel.locator(`[data-period-tab="${key}"]`).click();assert.equal(await panel.locator('[data-period-panel]:visible').count(),1);assert(await panel.locator(`[data-period-panel="${key}"]`).isVisible());};
 assert.deepEqual(await panel.locator('[data-period-tab]').evaluateAll(nodes=>nodes.map(n=>n.dataset.periodTab)),['works','equipment','labor','fuel']);
 await selectTab('equipment');
 assert((await panel.locator('#smg-period-equipment').innerText()).includes('ед.'));
 assert(!(await panel.locator('#smg-period-equipment').innerText()).includes('маш.·дн.'));
 assert((await panel.locator('#smg-period-equipment summary').first().innerText()).includes(c.category));
 await selectTab('labor');assert((await panel.locator('#smg-period-labor summary').first().innerText()).includes(c.group));
 await selectTab('fuel');assert((await panel.innerText()).includes('Расход, м³'));assert(await panel.locator('[data-period-days-toggle]').isHidden());assert.equal(await panel.locator('[data-report-collapse]:visible').count(),0);
 await selectTab('works');
 await panel.locator('[data-period-tab="works"]').focus();await page.keyboard.press('ArrowRight');assert(await panel.locator('[data-period-panel="equipment"]').isVisible());
 await page.keyboard.press('End');assert(await panel.locator('[data-period-panel="fuel"]').isVisible());await page.keyboard.press('Home');assert(await panel.locator('[data-period-panel="works"]').isVisible());
 const camera=panel.locator('[data-work-total]').filter({hasText:'Установка камеры'});
 assert.equal((await camera.locator('td').nth(1).innerText()).trim(),'5');assert((await camera.locator('td').nth(2).innerText()).startsWith('3'));
 const branch=camera.locator('..').locator('xpath=following-sibling::tbody[1]');assert((await branch.innerText()).includes('ПК-1'));assert((await branch.innerText()).includes('ПК-2'));
 await camera.locator('[data-report-toggle]').click();assert(await branch.isHidden());await camera.locator('[data-report-toggle]').click();assert(await branch.isVisible());
 const beforeFolding=writes;
 for(const key of ['works','equipment','labor']){
  await selectTab(key);const scope=panel.locator(`[data-period-panel="${key}"]`);
  assert.equal(await panel.locator('[data-report-collapse]:visible').count(),1);
  await foldAll(scope,false);
  for(const other of ['works','equipment','labor'].filter(value=>value!==key))await foldState(panel.locator(`[data-period-panel="${other}"]`),true);
  if(key==='works'){
   const section=scope.locator('details.production-report-section').first();await section.locator('summary').first().click();
   const toggle=section.locator('[data-report-toggle]').first();await toggle.click();assert.equal(await toggle.getAttribute('aria-expanded'),'true');
  }
  await foldAll(scope,true);
 }
 assert.equal(writes,beforeFolding,'Folding must not submit the fact form');
 await selectTab('works');
 const editor=await page.locator('[data-production-form]').elementHandle();
 assert.equal(await layout(panel,'work').getAttribute('aria-pressed'),'true');
 await layout(panel,'object').click();
 await checkObjectOrder(panel,false);
 await panel.locator('[data-period-days-toggle]').click();await page.waitForFunction(()=>document.querySelector('[data-period-days-toggle]')?.getAttribute('aria-pressed')==='true');
 await checkObjectOrder(panel,true);
 await layout(panel,'work').click();
 await panel.locator('[data-report-day-grid] [data-report-toggle]').filter({hasText:'Установка камеры'}).waitFor();
 assert.equal(await layout(panel,'work').getAttribute('aria-pressed'),'true');
 assert(await editor.evaluate(el=>el.isConnected),'Switching the report must not replace the fact editor');
 await panel.locator('[data-period-days-toggle]').hover();assert(await panel.locator('[data-period-days-toggle]').evaluate(el=>getComputedStyle(el).color!==getComputedStyle(el).backgroundColor));
 const grid=panel.locator('[data-period-panel="works"] [data-report-day-grid]');assert.equal(await panel.locator('[data-report-day-grid]:visible').count(),1);assert.equal(await grid.locator('thead').count(),1);
 const bandSamples=scope=>scope.locator('tbody.report-day-block').evaluateAll(blocks=>blocks.map(block=>({
  subtotal:block.classList.contains('report-day-subtotal'),
  colors:[...new Set([...block.querySelectorAll(':scope > tr > th, :scope > tr > td')].map(cell=>getComputedStyle(cell).backgroundColor))]
 })));
 const checkBands=samples=>{
  assert(samples.every(block=>block.colors.length===1),'A block must have one fill across labels, metrics, totals and dates');
  assert(samples.every(block=>!['transparent','rgba(0, 0, 0, 0)'].includes(block.colors[0])),'Sticky cells need opaque fills');
  const leaves=samples.filter(block=>!block.subtotal);assert(leaves.length>=3);
  for(let i=1;i<leaves.length;i++)assert.notEqual(leaves[i].colors[0],leaves[i-1].colors[0],'Adjacent item blocks must alternate');
  assert.equal(leaves[0].colors[0],leaves[2].colors[0]);
  for(const group of samples.filter(block=>block.subtotal))assert(leaves.every(leaf=>leaf.colors[0]!==group.colors[0]),'Group totals keep a distinct fill');
 };
 const initialBands=await bandSamples(grid);checkBands(initialBands);
 const columns=await grid.locator('thead th').count();assert(columns>=31&&columns<=34);
 const geometry=()=>grid.evaluate(el=>{const rect=node=>{const r=node.getBoundingClientRect();return{x:r.x,y:r.y}};return{header:rect(el.querySelector('thead')),label:rect(el.querySelector('[data-day-label]')),metric:rect(el.querySelector('tbody .report-day-metric')),total:rect(el.querySelector('tbody .report-day-period')),totalHeader:rect(el.querySelector('thead .report-day-period')),left:el.scrollLeft,top:el.scrollTop}});
 await grid.scrollIntoViewIfNeeded();
 // The current date can put the initial scroll position beyond our 800px target.
 await grid.evaluate(el=>{el.scrollLeft=0;el.scrollTop=0;});
 const before=await geometry();
 const labelBox=await grid.locator('thead .report-day-label').boundingBox(),metricBox=await grid.locator('thead .report-day-metric').boundingBox(),totalBox=await grid.locator('thead .report-day-period').boundingBox();assert(Math.abs(labelBox.x+labelBox.width-metricBox.x)<2);assert(Math.abs(metricBox.x+metricBox.width-totalBox.x)<2);
 const top=panel.locator('[data-period-panel="works"] [data-report-top-scroll]');assert(await top.isVisible());
 await top.evaluate(el=>el.scrollLeft=600);await page.waitForTimeout(150);assert.equal(await grid.evaluate(el=>el.scrollLeft),await top.evaluate(el=>el.scrollLeft));
 await grid.evaluate(el=>{el.scrollLeft=800;el.scrollTop=100});await page.waitForTimeout(150);const after=await geometry();
 assert.equal(await grid.evaluate(el=>el.scrollLeft),await top.evaluate(el=>el.scrollLeft));
 assert(after.left>before.left);assert(after.top>before.top);assert(Math.abs(after.label.x-before.label.x)<2);assert(Math.abs(after.metric.x-before.metric.x)<2);
 assert(Math.abs(after.total.x-before.total.x)<2);assert(Math.abs(after.totalHeader.x-before.totalHeader.x)<2);
 assert.deepEqual(await bandSamples(grid),initialBands,'Band fills must stay consistent while scrolling');
 // Individual header cells stick; the table's thead box itself scrolls.
 assert.equal(await grid.locator('thead th').first().evaluate(el=>getComputedStyle(el).position),'sticky');
 const sticky=await grid.locator('thead th').first().boundingBox(),bounds=await grid.boundingBox();assert(Math.abs(sticky.y-bounds.y)<3);
 const stickyTotal=await grid.locator('thead .report-day-period').boundingBox();assert(Math.abs(stickyTotal.y-bounds.y)<3);
 assert.equal(await grid.locator('tbody .report-day-period').first().evaluate(el=>getComputedStyle(el).position),'sticky');
 await grid.evaluate(el=>{el.scrollLeft=0;el.scrollTop=0});
 const toggle=grid.locator('[data-report-toggle]').first(),key=await toggle.getAttribute('data-report-toggle'),children=grid.locator(`[data-report-branch="${key}"]`);
 await toggle.click();assert(await children.first().isHidden());await toggle.click();assert(await children.first().isVisible());
 await foldAll(panel.locator('[data-period-panel="works"]'),false);await foldAll(panel.locator('[data-period-panel="works"]'),true);
 assert.deepEqual(await bandSamples(grid),initialBands,'Folding must preserve item band colors');
 await page.screenshot({path:'/tmp/smg-period-by-day-desktop.png',animations:'disabled'});
 await page.setViewportSize({width:390,height:844});await page.waitForTimeout(200);assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));
 const mobileBefore=await geometry();
 const dateSpace=await grid.evaluate(el=>{const total=el.querySelector('thead .report-day-period').getBoundingClientRect();return el.getBoundingClientRect().left+el.clientWidth-total.right;});
 await page.screenshot({path:'/tmp/smg-sticky-total-mobile.png',animations:'disabled'});
 assert(dateSpace>=80,'Frozen columns must leave room for a date on a narrow screen: '+dateSpace);
 await grid.evaluate(el=>el.scrollLeft+=400);await page.waitForTimeout(100);const mobileAfter=await geometry();
 assert(Math.abs(mobileAfter.total.x-mobileBefore.total.x)<2);assert(Math.abs(mobileAfter.totalHeader.x-mobileBefore.totalHeader.x)<2);
 checkBands(await bandSamples(grid));
 await grid.scrollIntoViewIfNeeded();await page.screenshot({path:'/tmp/smg-period-by-day-mobile.png',animations:'disabled'});
 await page.setViewportSize({width:1440,height:1000});

 assert(await panel.locator('.production-report-days').count()>0);assert((await panel.locator('.production-report-days').first().innerText()).includes('План'));
 await selectTab('equipment');assert(await panel.locator('[data-period-panel="equipment"] [data-report-day-grid]').isVisible());
 await foldAll(panel.locator('[data-period-panel="equipment"]'),false);await foldState(panel.locator('[data-period-panel="works"]'),true);await foldAll(panel.locator('[data-period-panel="equipment"]'),true);
 await selectTab('labor');await foldAll(panel.locator('[data-period-panel="labor"]'),false);await foldAll(panel.locator('[data-period-panel="labor"]'),true);await selectTab('equipment');
 await panel.locator('[data-period-refresh]').click();await page.waitForFunction(()=>document.querySelector('[data-period-state]').textContent.includes('Обновлено'));
 assert(await panel.locator('[data-period-panel="equipment"]').isVisible());
 await panel.locator('[data-period-days-toggle]').click();await page.waitForFunction(()=>document.querySelector('[data-period-days-toggle]')?.getAttribute('aria-pressed')==='false');
 assert(await panel.locator('[data-period-panel="equipment"]').isVisible());await selectTab('works');
 assert.equal(await panel.locator('.production-report-days').count(),0);
 await panel.scrollIntoViewIfNeeded();
 await page.screenshot({path:'/tmp/smg-period-desktop.png',animations:'disabled'});
 const downloaded=page.waitForEvent('download');await panel.locator('[data-period-export]').click();const file=await downloaded;
 assert(file.suggestedFilename().endsWith('.xlsx'));assert(fs.statSync(await file.path()).size>1000);
 await page.locator('[data-step="5"]').click();assert(await page.locator('[data-entry-step="5"]').isVisible());assert(await panel.isHidden());
 await page.waitForFunction(()=>document.querySelector('[data-daily-summary-state]')?.textContent.includes('Обновлено'));
 const daily=page.locator('[data-daily-summary-content]');
 await daily.locator('[data-period-tab="labor"]').click();
 // The employee has a staff position but no assigned SMG position. Their
 // catalogue group is shown as a subgroup in the daily labor table.
 const dayGroup=daily.locator('[data-period-panel="labor"] [data-resource-group] .production-report-group-role').filter({hasText:c.group});
 assert(await dayGroup.isVisible());
 assert.equal((await dayGroup.locator('[data-report-measure="actual"]').innerText()).trim(),'1');
 await daily.locator('[data-period-tab="works"]').click();
 await daily.scrollIntoViewIfNeeded();await page.screenshot({path:'/tmp/production-grouped-day-desktop.png',animations:'disabled'});
 const dayCamera=daily.locator('[data-period-panel="works"] [data-work-total]').filter({hasText:'Установка камеры'});
 assert.equal((await dayCamera.locator('[data-report-measure="plan"]').innerText()).trim(),'5');
 assert.equal((await dayCamera.locator('[data-report-measure="actual"]').innerText()).trim(),'3');
 await dayCamera.locator('[data-report-toggle]').click();assert.equal(await dayCamera.locator('[data-report-toggle]').getAttribute('aria-expanded'),'false');
 await layout(daily,'object').click();
 await checkObjectOrder(daily,false);
 await layout(daily,'work').click();
 await dayCamera.waitFor();
 assert.equal(await layout(daily,'work').getAttribute('aria-pressed'),'true');
 assert(await editor.evaluate(el=>el.isConnected),'The day summary must also preserve the fact editor');
 await page.locator('[data-step-next]').click();await page.waitForFunction(()=>document.querySelector('[data-period-state]').textContent.includes('Обновлено'));assert(await panel.isVisible());assert(await page.locator('[data-step-next]').isHidden());
 // A failed refresh retains the last report with an explicit warning.
 await page.route('**/production/smg-period/?*',route=>route.fulfill({status:503,body:'offline'}));
 await panel.locator('[data-period-refresh]').click();await page.waitForFunction(()=>document.querySelector('[data-period-state]').textContent.includes('Не удалось'));
 assert((await panel.locator('[data-period-state]').innerText()).includes('предыдущий результат'));assert(await row.isVisible());
 await page.unroute('**/production/smg-period/?*');
 await page.setViewportSize({width:390,height:844});await page.waitForTimeout(400);
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));
 await panel.scrollIntoViewIfNeeded();
 await page.screenshot({path:'/tmp/smg-period-mobile.png',animations:'disabled'});
 await page.locator('[data-step-previous]').click();assert(await page.locator('[data-entry-step="5"]').isVisible());
 await page.goto(c.base+c.path+'&entry_step=6&report_section=labor');await page.waitForFunction(()=>document.querySelector('[data-period-state]').textContent.includes('Обновлено'));
 assert(await page.locator('[data-smg-period]').isVisible());assert(await panel.locator('[data-period-panel="labor"]').isVisible());
 await page.goto(c.base+c.readonly_path);
 await page.locator('[data-step="6"]').click();
 await page.waitForFunction(()=>document.querySelector('[data-period-state]').textContent.includes('Обновлено'));
 assert(await page.locator('[data-period-refresh]').isEnabled());
 for(const byDay of ['0','1']){
  const report=page.locator('[data-equipment-report]');
  if(byDay==='0'){
   await page.goto(c.base+c.standalone_path+'&by_day=0');
   await checkMeasures(report,measures);
   for(const key of ['plan','actual']){
    await measure(report,key).uncheck();
    await checkMeasures(report,measures.filter(item=>item!==key));
    const remaining=key==='plan'?'actual':'plan';
    for(const section of ['equipment','labor']){
     const tab=report.locator(`[data-period-tab="${section}"]`);
     await tab.click();
     assert.equal(await tab.locator('[data-report-measure="actual"]').isVisible(),remaining==='actual');
     const resource=report.locator(`[data-period-panel="${section}"]`);
     for(const area of ['[data-resource-total]','summary','thead']){
      const visible=resource.locator(area).first().locator('[data-report-measure]:visible');
      assert.deepEqual(await visible.evaluateAll(nodes=>nodes.map(el=>el.dataset.reportMeasure)),area==='thead'?[remaining,'deviation','percent']:[remaining]);
     }
    }
    await report.locator('[data-period-tab="works"]').click();
    await measure(report,key).check();
   }
   await measure(report,'deviation').uncheck();
   await measure(report,'percent').uncheck();
   await checkMeasures(report,['plan','actual']);
   await Promise.all([page.waitForNavigation(),layout(report,'object').click()]);
  }else{
   await Promise.all([page.waitForNavigation(),report.locator('[data-period-days-toggle]').click()]);
  }
  const query=new URL(page.url()).searchParams;
  assert.equal(query.get('work_layout'),'object');
  assert.equal(query.get('report_section'),'works');
  await checkMeasures(report,['plan','actual'],byDay==='1');
  await checkObjectOrder(report,byDay==='1');
  const scope=page.locator('[data-equipment-report] [data-period-panel="works"]');
  await foldAll(scope,false);await foldAll(scope,true);
  if(byDay==='1'){
   await measure(report,'plan').uncheck();
   await checkMeasures(report,['actual'],true);
   await Promise.all([page.waitForNavigation(),layout(report,'work').click()]);
   assert.equal(await layout(report,'work').getAttribute('aria-pressed'),'true');
   await checkMeasures(report,['actual'],true);
   for(const key of ['plan','deviation','percent'])await measure(report,key).check();
   await checkMeasures(report,measures,true);
   const ownGrid=scope.locator('[data-report-day-grid]');
   assert(await ownGrid.locator('[data-report-toggle]').filter({hasText:'Установка камеры'}).isVisible());
   checkBands(await bandSamples(ownGrid));
   const total=ownGrid.locator('tbody .report-day-period').first(),before=await total.boundingBox();
   await ownGrid.evaluate(el=>el.scrollLeft=500);const after=await total.boundingBox();assert(Math.abs(after.x-before.x)<2);
  }
 }
 await page.setViewportSize({width:390,height:844});
 assert(await page.locator('[data-report-collapse]:visible').isVisible());
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));
 await page.screenshot({path:'/tmp/planfact-fold-buttons-mobile.png',animations:'disabled'});
 assert.deepEqual(errors,[]);await browser.close();console.log('PASS: daily and SMG tabs, save before report, period totals, Excel, failed refresh, mobile, direct link');
})().catch(error=>{console.error(error);process.exit(1);});
