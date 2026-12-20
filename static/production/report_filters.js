(()=>{
 'use strict';
 function init(panel,content){
  if(!panel||panel.dataset.reportFiltersReady==='1')return;panel.dataset.reportFiltersReady='1';
  const search=panel.querySelector('[data-report-search]'),mode=panel.querySelector('[data-report-mode]'),measureToggles=[...panel.querySelectorAll('[data-report-measure-toggle]')];
  function hasValue(text){const value=text.trim();return value!==''&&value!=='—'&&!/^0(?:[,.]0+)?(?:\s|$)/.test(value);}
  function apply(){
   const query=(search?.value||'').trim().toLocaleLowerCase('ru'),selected=mode?.value||'all',visibleMeasures=new Set(measureToggles.length?measureToggles.filter(input=>input.checked).map(input=>input.value):['plan','actual','deviation','percent']);
   content.querySelectorAll('[data-report-measure]:not(tr)').forEach(element=>{element.hidden=!visibleMeasures.has(element.dataset.reportMeasure);});
   content.querySelectorAll('[data-resource-total]').forEach(total=>{
    total.hidden=!visibleMeasures.has('plan')&&!visibleMeasures.has('actual');
   });
   content.querySelectorAll('table tbody tr').forEach(row=>{
    if(row.classList.contains('report-day-row'))return;
    if(row.hasAttribute('data-report-measure')){row.hidden=!visibleMeasures.has(row.dataset.reportMeasure);return;}
    if(!search&&!mode)return;
    if(row.hasAttribute('data-report-comment')){row.hidden=true;return;}
    const cells=[...row.children],text=row.textContent.toLocaleLowerCase('ru'),fact=cells[3]?.textContent||'',deviation=cells[4]?.textContent||'';
    const matchesMode=selected==='actual'?hasValue(fact):selected==='missing'?!hasValue(fact):selected==='deviation'?hasValue(deviation):true;
    row.hidden=Boolean((query&&!text.includes(query))||!matchesMode);
   });
   const collapsed=new Set([...content.querySelectorAll('[data-report-toggle][aria-expanded="false"]')].map(button=>button.dataset.reportToggle));
   content.querySelectorAll('tbody.report-day-block').forEach(block=>{
    const visibleRows=[...block.querySelectorAll(':scope>tr[data-report-measure]')].filter(row=>!row.hidden);
    const label=block.querySelector('[data-day-label]');
    if(label&&visibleRows.length){
     visibleRows[0].prepend(label);
     label.rowSpan=visibleRows.length;
    }
    block.hidden=!visibleRows.length||collapsed.has(block.dataset.reportBranch);
   });
   if(!search&&!mode)return;
   content.querySelectorAll('.production-report-section').forEach(section=>{const rows=[...section.querySelectorAll('table tbody tr')].filter(row=>!row.classList.contains('report-day-row')&&!row.hasAttribute('data-report-comment')&&(!row.hasAttribute('data-report-measure')||visibleMeasures.has(row.dataset.reportMeasure)));section.hidden=rows.length>0&&rows.every(row=>row.hidden);});
  }
  search?.addEventListener('input',apply);mode?.addEventListener('change',apply);measureToggles.forEach(input=>input.addEventListener('change',apply));panel.addEventListener('production-report-loaded',apply);apply();
 }
 window.productionReportFilters={init};
 const report=document.querySelector('[data-equipment-report]');
 if(report){
  const inputs=[...report.querySelectorAll('[data-report-measure-toggle]')];
  const hidden=new Set((new URL(location.href).searchParams.get('hidden_measures')||'').split(','));
  for(const input of inputs)input.checked=!hidden.has(input.value);
  init(report,report.querySelector('[data-period-tabs]'));
  // Carry the user's display choice through the day/month links and selector.
  // Excel always receives the full set of measures.
  function remember(){
   const value=inputs.filter(input=>!input.checked).map(input=>input.value).join(',');
   function update(url){
    if(value)url.searchParams.set('hidden_measures',value);
    else url.searchParams.delete('hidden_measures');
    return url;
   }
   history.replaceState(history.state,'',update(new URL(location.href)));
   for(const link of report.querySelectorAll('.nav-tabs a'))link.href=update(new URL(link.href));
   const field=document.querySelector('[data-smg-selector] [name=hidden_measures]');
   field.value=value;
   field.disabled=!value;
  }
  inputs.forEach(input=>input.addEventListener('change',remember));
  remember();
 }
})();
