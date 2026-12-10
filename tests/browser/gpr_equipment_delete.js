const {chromium}=require('playwright'),assert=require('node:assert/strict'),fs=require('node:fs');
const c=JSON.parse(process.env.GPR_EQUIPMENT_DELETE_CONFIG);
(async()=>{
 const browser=await chromium.launch({executablePath:c.chromium,headless:true,args:['--no-sandbox']});
 try{
  const context=await browser.newContext({viewport:{width:1720,height:1050}});
  await context.route('**/*',route=>{const url=route.request().url();if(url.startsWith(c.base))return route.continue();if(url.endsWith('/bootstrap.min.css'))return route.fulfill({contentType:'text/css',body:fs.readFileSync('/tmp/catalogue-bootstrap.css')});if(url.endsWith('/bootstrap-icons.css'))return route.fulfill({contentType:'text/css',body:fs.readFileSync('/tmp/catalogue-bootstrap-icons.css')});return route.abort();});
  await context.addCookies([{name:'sessionid',value:c.cookie,url:c.base}]);
  const page=await context.newPage(),errors=[];page.on('pageerror',error=>errors.push(error.message));
  await page.goto(c.base+c.url,{waitUntil:'networkidle'});
  const entry=page.locator('[data-smg-section=equipment] [data-plan-entry][data-label="'+c.label+'"]'),dialog=page.locator('[data-plan-delete-dialog]');
  await entry.locator('[data-plan-delete]').click();const before=page.url();await dialog.locator('[data-plan-confirm-delete]').click();
  assert.equal(page.url(),before,'Confirming GPR deletion must not submit the dialog-only form');
  assert.equal(await page.getByText('Данные ManagementForm отсутствуют',{exact:false}).count(),0);
  assert.equal(await entry.isVisible(),false,'The equipment row must be marked for deletion');
  await Promise.all([page.waitForNavigation({waitUntil:'networkidle'}),page.locator('[data-plan-action-header] button[form=allocation-editor][value=save]').click()]);
  assert.equal(await page.getByText('Данные ManagementForm отсутствуют',{exact:false}).count(),0);
  assert.equal(await page.locator('[data-smg-section=equipment] [data-plan-entry][data-label="'+c.label+'"]').count(),0);
  assert.deepEqual(errors,[]);console.log('PASS: legacy GPR equipment deletion submits the complete formset and preserves the catalogue.');
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1)});
