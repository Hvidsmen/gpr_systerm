const {chromium}=require('playwright'),assert=require('node:assert/strict'),fs=require('node:fs');
const c=JSON.parse(process.env.EQUIPMENT_BULK_GROUP_CONFIG);
(async()=>{
 const browser=await chromium.launch({executablePath:c.chromium,headless:true,args:['--no-sandbox']});
 try{
  const context=await browser.newContext({viewport:{width:1440,height:1000}});
  await context.route('**/*',route=>{const url=route.request().url();if(url.startsWith(c.base))return route.continue();
   if(url.endsWith('/bootstrap.min.css'))return route.fulfill({contentType:'text/css',body:fs.readFileSync('/tmp/catalogue-bootstrap.css')});
   if(url.endsWith('/bootstrap-icons.css'))return route.fulfill({contentType:'text/css',body:fs.readFileSync('/tmp/catalogue-bootstrap-icons.css')});return route.abort();});
  await context.addCookies([{name:'sessionid',value:c.cookie,url:c.base}]);
  const page=await context.newPage(),errors=[];page.on('pageerror',error=>errors.push(error.message));
  await page.goto(c.base+c.list+'?view=table&name='+encodeURIComponent('ПРМ'),{waitUntil:'networkidle'});
  const rows=page.locator('[data-bulk-row]'),open=page.locator('[data-equipment-bulk-group-open]'),dialog=page.locator('[data-equipment-bulk-group-dialog]');
  assert.equal(await rows.count(),2);assert(await open.isDisabled());
  await rows.first().check();await rows.last().check();assert(!(await open.isDisabled()));
  await open.click();
  const summary=await dialog.locator('[data-equipment-bulk-group-count]').innerText();assert(summary.includes('записей: 2')&&summary.includes('планирования: 1'));
  assert.equal(await dialog.locator('input[name=selected]').count(),2);
  await dialog.locator('#id_assignment-category + .search-select-shell .search-select-button').click();
  const popup=dialog.locator('.search-select-popup:not([hidden])');await popup.locator('input').fill(c.group);
  await popup.getByRole('option',{name:c.group,exact:true}).click();
  await Promise.all([page.waitForNavigation({waitUntil:'networkidle'}),dialog.getByRole('button',{name:'Применить к выбранным',exact:true}).click()]);
  assert((await page.locator('tbody tr td:nth-child(4)').allTextContents()).every(text=>text.trim()===c.group));
  assert(await page.getByText('Группа техники сохранена.',{exact:false}).isVisible());
  assert.deepEqual(errors,[]);console.log('Equipment bulk group: model selection, root deduplication and one-dialog save passed.');
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1)});
