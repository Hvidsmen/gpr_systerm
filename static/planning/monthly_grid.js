(()=>{
 'use strict';const root=document.querySelector('[data-month-grid]');if(!root)return;
 const form=document.getElementById('allocation-editor'),status=root.querySelector('[data-grid-status]'),inputs=[...root.querySelectorAll('[data-grid-input]')],totalInputs=[...root.querySelectorAll('[data-grid-total-input]')],entries=[...root.querySelectorAll('[data-grid-entry]')],filters={};let saving=false,saveQueued=false,saveTimer=null,activeSave=null;
 const folded=()=>[...root.querySelectorAll('[data-grid-fold]')].filter(node=>!node.open).map(node=>node.dataset.gridFold);
 const rowVisible=row=>{if(row.hidden||row.closest('tbody').hidden)return false;for(let node=row.parentElement;node&&node!==root;node=node.parentElement)if(node.hidden||node.tagName==='DETAILS'&&!node.open)return false;return true;};
 const dirty=()=>inputs.filter(input=>input.value!==input.dataset.initial),numeric=value=>Number(String(value).replace(/\s/g,'').replace(',','.'));
 function say(text,error=false,state='saved'){status.textContent=text;status.classList.toggle('text-danger',error);status.classList.toggle('text-warning',state==='warning');const header=document.querySelector('[data-plan-save-status]');if(header){header.textContent=text;header.dataset.state=error?'error':state;}}
 const periodNumber=new Intl.NumberFormat('ru-RU',{maximumFractionDigits:6});
 const fieldNumber=(value,step)=>{const text=String(step),digits=text.includes('.')?text.split('.')[1].length:0;return Number(value.toFixed(digits)).toString();};
 function periodTotals(entry){
  entry.querySelectorAll('[data-grid-measure]').forEach(row=>{const target=row.querySelector('[data-grid-row-total]'),number=target?.querySelector('[data-grid-total-number]'),control=target?.querySelector('[data-grid-total-input]');if(!number&&!control)return;const values=[];row.querySelectorAll('[data-column]').forEach(cell=>{const value=numeric(cell.querySelector('input')?.value??cell.querySelector('[data-grid-number]')?.textContent??cell.dataset.value);if(Number.isFinite(value))values.push(value);});const sum=values.reduce((total,value)=>total+value,0),total=row.dataset.totalMode==='peak'?Math.max(0,...values):row.dataset.totalMode==='average'?Math.max(0,Math.ceil(sum/Math.max(1,values.length)-Number.EPSILON*Math.max(1,Math.abs(sum)))):sum;target.dataset.value=String(total);if(number)number.textContent=periodNumber.format(total);if(control&&document.activeElement!==control)control.value=fieldNumber(total,control.step);if(row.dataset.field==='ready'){const heading=root.querySelector('[data-grid-ready-source="'+entry.dataset.workId+'"] [data-grid-ready-total] [data-grid-total-number]');if(heading)heading.textContent=periodNumber.format(total);}});
 }
 function changed(input){input.toggleAttribute('data-dirty',input.value!==input.dataset.initial);if(dirty().length){form.dataset.dirty='true';window.gprSaveUI?.markPlanDirty();scheduleSave();}else form.dataset.dirty='false';const entry=input.closest('[data-grid-entry]');recalculate(entry);periodTotals(entry);resourceTotals();workHierarchyTotals();}
 function scheduleSave(delay=700){clearTimeout(saveTimer);if(!dirty().length)return;saveTimer=setTimeout(saveNow,delay);say('Изменения сохранятся автоматически…',false,'dirty');}
 function resourceTotals(){
  root.querySelectorAll('[data-grid-resource-group]').forEach(group=>{
   const rows=[...group.querySelectorAll('[data-grid-entry]')].filter(entry=>!entry.hidden);
   let periodSum=0,periodCount=0;
   group.querySelectorAll('[data-grid-total-month]').forEach(target=>{
    let total=0;for(const entry of rows){const cell=entry.querySelector('[data-field="count"] [data-month="'+target.dataset.gridTotalMonth+'"]');if(cell){const value=numeric(cell.querySelector('input')?.value??cell.dataset.value);if(Number.isFinite(value))total+=value;}}
    periodSum+=total;periodCount++;
    target.dataset.value=String(total);target.querySelector('[data-grid-total-number]').textContent=new Intl.NumberFormat('ru-RU').format(Math.max(0,Math.ceil(total-Number.EPSILON*Math.max(1,Math.abs(total))*8)));
   });
   const periodTotal=Math.max(0,Math.ceil(periodSum/Math.max(1,periodCount)-Number.EPSILON*Math.max(1,Math.abs(periodSum))));
   const period=group.querySelector('[data-grid-total-period]');if(period){period.dataset.value=String(periodTotal);period.querySelector('[data-grid-total-number]').textContent=periodNumber.format(periodTotal);}
  });
  root.querySelectorAll('[data-grid-resource-section]').forEach(section=>{
   const rows=[...section.querySelectorAll('[data-grid-entry]')].filter(entry=>!entry.hidden),monthTargets=[...section.querySelectorAll('[data-grid-section-total-month]')];let periodSum=0;
   for(const target of monthTargets){const month=target.dataset.gridSectionTotalMonth;let total=0;for(const entry of rows){const cell=entry.querySelector('[data-field="count"] [data-month="'+month+'"]');if(cell){const value=numeric(cell.querySelector('input')?.value??cell.dataset.value);if(Number.isFinite(value))total+=value;}}periodSum+=total;target.dataset.value=String(total);target.querySelector('[data-grid-total-number]').textContent=periodNumber.format(Math.max(0,Math.ceil(total-Number.EPSILON*Math.max(1,Math.abs(total))*8)));}
   const total=Math.max(0,Math.ceil(periodSum/Math.max(1,monthTargets.length)-Number.EPSILON*Math.max(1,Math.abs(periodSum)))),target=section.querySelector('[data-grid-section-total-period]');
   if(target){target.dataset.value=String(total);target.querySelector('[data-grid-total-number]').textContent=periodNumber.format(total);}
  });
 }
 function workHierarchyTotals(){
  root.querySelectorAll('[data-grid-work-summary]').forEach(summary=>{
   const rows=[...summary.parentElement.querySelectorAll('[data-grid-entry]')].filter(entry=>!entry.hidden);let periodTotal=0;
   summary.querySelectorAll('[data-grid-work-total-month]').forEach(target=>{
    let total=0;for(const entry of rows){const cell=entry.querySelector('[data-grid-measure] [data-month="'+target.dataset.gridWorkTotalMonth+'"]');if(cell){const value=numeric(cell.querySelector('input')?.value??cell.querySelector('[data-grid-number]')?.textContent??cell.dataset.value);if(Number.isFinite(value))total+=value;}}
    periodTotal+=total;target.dataset.value=String(total);target.querySelector('[data-grid-total-number]').textContent=periodNumber.format(total);
   });
   const period=summary.querySelector('[data-grid-work-total-period]');if(period){period.dataset.value=String(periodTotal);period.querySelector('[data-grid-total-number]').textContent=periodNumber.format(periodTotal);}
  });
 }
 function recalculate(entry){const norms=JSON.parse(entry.dataset.norms||'{}');if(!Object.keys(norms).length)return;const total=entry.querySelector('[data-field=ready]');if(!total)return;
  total.querySelectorAll('[data-column]').forEach(cell=>{const index=cell.dataset.column;let minimum=Infinity;
   for(const [id,norm] of Object.entries(norms)){const source=entry.querySelector(`[data-field="item:${id}"] [data-column="${index}"]`),value=source?numeric(source.querySelector('input')?.value??source.dataset.value):0;minimum=Math.min(minimum,(Number.isFinite(value)?value:0)/Number(norm));}
   const value=entry.dataset.fractional==='1'?Math.floor(minimum*1000+1e-8)/1000:Math.floor(minimum+1e-8);cell.querySelector('[data-grid-number]').textContent=Number.isFinite(value)?String(value):'0';const heading=root.querySelector('[data-grid-ready-source="'+entry.dataset.workId+'"] [data-month="'+cell.dataset.month+'"] [data-grid-number]');if(heading)heading.textContent=Number.isFinite(value)?String(value):'0';
  });
 }
 inputs.forEach(input=>input.addEventListener('input',()=>changed(input)));
 root.querySelectorAll('[data-grid-total-input]').forEach(total=>total.addEventListener('change',()=>{
  const row=total.closest('[data-grid-measure]'),cells=[...row.querySelectorAll('[data-column]')],editable=cells.map(cell=>cell.querySelector('[data-grid-input]')).filter(Boolean);
  const fixedValues=cells.filter(cell=>!cell.querySelector('[data-grid-input]')).map(cell=>numeric(cell.dataset.value)).filter(Number.isFinite);
  try{
   total.setCustomValidity('');
   if(!total.value||!total.checkValidity())throw new Error('Введите корректный неотрицательный итог.');
   const values=row.dataset.totalMode==='peak'?window.planTotalDistribution.scaleProfile(total.value,editable.map(input=>input.value||0),total.step,fixedValues):row.dataset.totalMode==='average'?window.planTotalDistribution.scaleAverage(total.value,editable.map(input=>input.value||0),total.step,fixedValues,cells.length):window.planTotalDistribution.distribute(total.value,editable.map(input=>input.value||0),total.step,fixedValues.reduce((sum,value)=>sum+value,0));
   total.setCustomValidity('');editable.forEach((input,index)=>{input.value=values[index];input.dispatchEvent(new Event('input',{bubbles:true}));});
   say('Итог распределён по месяцам. Автосохранение…',false,'dirty');
  }catch(error){total.setCustomValidity(error instanceof RangeError?'Итог не может быть меньше уже зафиксированных месяцев.':error.message);say(total.validationMessage,true);total.reportValidity();}
 }));
 function saveNow(){
  clearTimeout(saveTimer);saveTimer=null;if(saving){saveQueued=true;return activeSave;}
  const invalidTotal=totalInputs.find(input=>!input.checkValidity());if(invalidTotal){say('Проверьте итог работы за период.',true);invalidTotal.focus();invalidTotal.reportValidity();return Promise.resolve(false);}
  const changedInputs=dirty();if(!changedInputs.length){totalInputs.forEach(input=>input.dataset.originalTotal=input.value);say('Все изменения сохранены');return Promise.resolve(true);}
  const invalid=changedInputs.find(input=>!input.value.trim()||!input.checkValidity());if(invalid){say('Проверьте число: требуется значение не меньше 0. Для нуля введите 0.',true);invalid.focus();invalid.reportValidity();return Promise.resolve(false);}
  const changes=changedInputs.map(input=>{const cell=input.closest('td'),entry=input.closest('[data-grid-entry]');return {kind:entry.dataset.kind,key:entry.dataset.key,source:entry.dataset.source,month:cell.dataset.month,id:cell.dataset.id,revision:cell.dataset.revision,field:input.closest('[data-grid-measure]').dataset.field,value:input.value};});
  const submitted=new Map(changedInputs.map(input=>[input,input.value]));saving=true;say('Сохранение…',false,'saving');
  activeSave=(async()=>{try{const response=await fetch(root.dataset.url,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRFToken':form.querySelector('[name=csrfmiddlewaretoken]').value},body:JSON.stringify({changes})});let result;try{result=await response.json();}catch{throw new Error('Сервер не смог сохранить план. Введённые значения остались в форме; повторите сохранение.');}if(!response.ok)throw new Error(result.error||'Не удалось сохранить план.');
   const refreshed=[];
   (result.cells||[]).forEach(saved=>entries
    .filter(entry=>entry.dataset.kind===saved.kind&&entry.dataset.key===saved.key)
    .forEach(entry=>entry.querySelectorAll(`[data-month="${saved.month}"]`).forEach(cell=>{
     cell.dataset.id=String(saved.id);cell.dataset.revision=saved.revision;
     const field=cell.closest('[data-grid-measure]')?.dataset.field,value=saved.values?.[field],input=cell.querySelector('[data-grid-input]');
     if(input&&value!==undefined)refreshed.push([entry,cell,input,String(value)]);
    })));
   changedInputs.forEach(input=>{if(input.value===submitted.get(input)){input.dataset.initial=input.value;input.removeAttribute('data-dirty');}});totalInputs.forEach(input=>input.dataset.originalTotal=input.value);
   const refreshedEntries=new Set();refreshed.forEach(([entry,cell,input,value])=>{if(input.value!==input.dataset.initial)return;input.value=value;input.dataset.initial=value;cell.dataset.value=value;input.removeAttribute('data-dirty');refreshedEntries.add(entry);});refreshedEntries.forEach(periodTotals);if(refreshedEntries.size){resourceTotals();workHierarchyTotals();}
   const warnings=result.warnings||[],stillDirty=dirty().length;form.dataset.dirty=stillDirty?'true':'false';if(!stillDirty)window.gprSaveUI?.markPlanSaved();say(stillDirty?'Сохраняются новые изменения…':warnings.length?'Сохранено с предупреждением: '+warnings.join(' '):'Сохранено',false,stillDirty?'dirty':warnings.length?'warning':'saved');return true;
  }catch(error){say(error.message+' Изменения остались в таблице.',true);return false;}finally{saving=false;activeSave=null;if(saveQueued){saveQueued=false;scheduleSave(300);}}})();
  return activeSave;
 }
 async function flush(){for(let attempt=0;attempt<5;attempt++){if(!saving&&!dirty().length&&!totalInputs.some(input=>input.value!==input.dataset.originalTotal))return true;if(!await saveNow())return false;}return false;}
 if(inputs.length){status.title='Ctrl+S — сохранить сейчас';document.addEventListener('keydown',event=>{
  if(event.defaultPrevented||event.repeat||event.altKey||event.shiftKey||!(event.ctrlKey||event.metaKey)||event.key.toLowerCase()!=='s')return;
  event.preventDefault();saveNow();
 });}
 form.addEventListener('submit',event=>{event.preventDefault();saveNow();},true);
 root.addEventListener('paste',event=>{
  const input=event.target.closest('[data-grid-input]');if(!input)return;const text=event.clipboardData.getData('text/plain');if(!text.includes('\t')&&!/[\r\n]/.test(text)){const value=text.trim().replace(/\s/g,'').replace(',','.');if(value&&Number.isFinite(Number(value))){event.preventDefault();input.value=value;changed(input);}return;}
  event.preventDefault();const block=text.replace(/\r/g,'').replace(/\n$/,'').split('\n').map(line=>line.split('\t')),rows=[...root.querySelectorAll('[data-grid-measure]')].filter(rowVisible),start=rows.indexOf(input.closest('tr')),column=Number(input.closest('td').dataset.column),updates=[];
  for(let y=0;y<block.length;y++)for(let x=0;x<block[y].length;x++){if(!block[y][x].trim())continue;const target=rows[start+y]?.querySelector(`[data-column="${column+x}"] input`),value=block[y][x].trim().replace(/\s/g,'').replace(',','.');if(!target||!Number.isFinite(Number(value))||Number(value)<0||target.step==='1'&&!Number.isInteger(Number(value))){say('Диапазон содержит недоступную ячейку или неверное число. Вставка отменена.',true);return;}updates.push([target,value]);}
  updates.forEach(([target,value])=>{target.value=value;changed(target);});say('Вставлено ячеек: '+updates.length+'. Автосохранение…',false,'dirty');
 });
 function filter(){const q=root.querySelector('[data-grid-search]').value.toLocaleLowerCase(),kind=root.querySelector('[data-grid-filter]').value;
  const chosen=name=>filters[name]?.values()||[],matches=(name,value)=>!chosen(name).length||chosen(name).includes(value),active=q||Object.values(filters).some(field=>field.values().length);
  entries.forEach(entry=>{const type=entry.dataset.section,extra=type==='work'?matches('section',entry.dataset.sectionKey)&&matches('object',entry.dataset.objectKey)&&matches('package',entry.dataset.package)&&(!chosen('work').length||chosen('work').some(value=>value.split('|')[0]===entry.dataset.key)):matches(type,entry.dataset.label);entry.hidden=Boolean(kind&&type!==kind)||!q.trim().split(/\s+/).every(term=>entry.dataset.search.toLocaleLowerCase().includes(term))||!extra;});
  root.querySelectorAll('[data-grid-group-heading]').forEach(group=>group.hidden=![...group.querySelectorAll('[data-grid-entry]')].some(entry=>!entry.hidden));
  root.querySelectorAll('[data-grid-section-heading]').forEach(section=>section.hidden=Boolean(kind&&kind!==section.dataset.gridSectionHeading)||Boolean(active&&!entries.some(entry=>!entry.hidden&&entry.dataset.section===section.dataset.gridSectionHeading)));
  if(active)root.querySelectorAll('[data-grid-fold]').forEach(node=>{if(!node.hidden)node.open=true;});
  root.querySelectorAll('[data-grid-empty-section]').forEach(section=>section.hidden=Boolean(q)||Boolean(kind&&kind!==section.dataset.gridEmptySection));
  root.querySelector('[data-grid-no-matches]').hidden=!entries.length||entries.some(entry=>!entry.hidden);
  resourceTotals();workHierarchyTotals();
 }
 root.querySelector('[data-grid-search]').addEventListener('input',filter);root.querySelector('[data-grid-filter]').addEventListener('change',filter);
 root.querySelector('[data-grid-copy]').addEventListener('click',async()=>{const rows=[['Работа / ресурс','Итого','Показатель',...[...root.querySelectorAll('[data-grid-month]')].map(cell=>cell.innerText)]];
  entries.filter(entry=>!entry.hidden).forEach(entry=>entry.querySelectorAll('[data-grid-measure]').forEach(row=>{const total=row.querySelector('[data-grid-row-total]'),totalText=total?.querySelector('[data-grid-total-input]')?.value??total?.innerText.trim();rows.push([entry.querySelector('.month-grid-name').childNodes[0].textContent.trim(),totalText||'—',row.querySelector('.month-grid-measure>span').textContent.trim(),...[...row.querySelectorAll('[data-column]')].map(cell=>cell.querySelector('input')?.value??cell.innerText.trim())]);}));
  try{await navigator.clipboard.writeText(rows.map(row=>row.map(value=>value.replace(/[\t\r\n]+/g,' ')).join('\t')).join('\n'));say('Таблица скопирована для Excel.');}catch{say('Браузер не разрешил копирование. Используйте экспорт Excel.',true);}
 });
 function canLeave(){if(saving||dirty().length||totalInputs.some(input=>input.value!==input.dataset.originalTotal)){saveNow();say('Дождитесь завершения автосохранения.',false,'saving');return false;}return true;}window.planWorkbench={canLeave,filter};window.planMonthAutosave={saveNow,flush};
 const deleteDialog=root.querySelector('[data-grid-delete-dialog]');
 root.querySelectorAll('[data-grid-delete-work]').forEach(button=>button.addEventListener('click',event=>{
  event.preventDefault();event.stopPropagation();if(!canLeave()||!deleteDialog)return;
  deleteDialog.querySelector('[data-grid-delete-name]').textContent=button.dataset.label;
  deleteDialog.querySelector('[name=source]').value=button.dataset.source;
  deleteDialog.querySelector('[name=key]').value=button.dataset.key;
  deleteDialog.showModal();
 }));
 deleteDialog?.querySelector('[data-grid-delete-form]')?.addEventListener('submit',event=>{if(!canLeave())event.preventDefault();});
 const resourceDeleteDialog=root.querySelector('[data-grid-delete-resource-dialog]');
 root.querySelectorAll('[data-grid-delete-resource]').forEach(button=>button.addEventListener('click',event=>{
  event.preventDefault();if(!canLeave()||!resourceDeleteDialog)return;
  const form=resourceDeleteDialog.querySelector('[data-grid-delete-resource-form]'),crew=form.querySelector('[data-grid-delete-crew-options]'),linked=button.dataset.crewLinked==='1';
  resourceDeleteDialog.querySelector('[data-grid-delete-resource-name]').textContent=button.dataset.label;
  form.elements.source.value=button.dataset.source;form.elements.key.value=button.dataset.key;
  crew.hidden=!linked;crew.querySelectorAll('input').forEach(input=>{input.checked=false;input.required=linked;});
  resourceDeleteDialog.showModal();
 }));
 resourceDeleteDialog?.querySelector('[data-grid-delete-resource-form]')?.addEventListener('submit',event=>{if(!canLeave())event.preventDefault();});
 const resource=root.querySelector('[data-plan-add-dialog]');
 function resourceKind(value){const kind=resource.querySelector('[name=kind]');kind.value=value;const fields={labor:['brigade','rate'],equipment:['equipment','shifts_per_day','add_crew','rate'],fuel:['fuel','rate']}[value]||[];resource.querySelectorAll('[data-add-field]').forEach(field=>field.hidden=!fields.includes(field.dataset.addField));resource.querySelector('#plan-add-title').textContent='Добавить '+{labor:'должность',equipment:'технику',fuel:'ГСМ'}[value];}
 root.querySelectorAll('[data-plan-add-resource]').forEach(button=>button.addEventListener('click',async()=>{if(await flush()){resourceKind(button.dataset.planAddResource);if(!resource.open)resource.showModal();}}));
 const resourceForm=resource?.querySelector('form'),resourceSubmit=resourceForm?.querySelector('[data-plan-add-submit]');
 resourceForm?.querySelectorAll('[name=brigade],[name=equipment]').forEach(select=>select.addEventListener('change',()=>{
  if(!select.value||select.closest('[data-add-field]')?.hidden)return;
  requestAnimationFrame(()=>{if(select.value)resourceForm.requestSubmit(resourceSubmit);});
 }));
 root.querySelectorAll('[data-plan-close-dialog]').forEach(button=>button.addEventListener('click',()=>button.closest('dialog').close()));
 root.querySelector('[data-plan-excel-help]').addEventListener('click',()=>root.querySelector('[data-plan-excel-dialog]').showModal());
 if(resource?.querySelector('.errorlist')){resourceKind(resource.querySelector('[name=kind]').value||'labor');if(!resource.open)resource.showModal();}
 const host=root.querySelector('[data-plan-multi-filters]');if(window.graphMultiselect){const sets={section:new Map(),object:new Map(),package:new Map(),work:new Map(),equipment:new Map(),labor:new Map()};entries.forEach(entry=>{const type=entry.dataset.section;if(type==='work'){sets.section.set(entry.dataset.sectionKey,entry.dataset.sectionLabel);sets.object.set(entry.dataset.objectKey,entry.dataset.objectLabel);if(entry.dataset.package)sets.package.set(entry.dataset.package,entry.dataset.search);entry.querySelectorAll('[data-grid-measure]').forEach(row=>{if(!entry.dataset.package||row.dataset.item)sets.work.set(entry.dataset.key+'|'+row.dataset.item,entry.dataset.package?entry.dataset.label+' → '+row.querySelector('.month-grid-measure>span').textContent:entry.dataset.label);});}else if(sets[type])sets[type].set(entry.dataset.label,entry.dataset.label);});for(const [name,label] of [['section','Раздел'],['object','Комплексный объект'],['package','Комплексная работа'],['work','Работа'],['equipment','Техника'],['labor','Должность']]){const container=document.createElement('div');host.append(container);filters[name]=window.graphMultiselect.create(container,label,[...sets[name]].map(([value,label])=>({value,label})),filter);}}
 root.querySelector('#smg-reset').addEventListener('click',()=>{root.querySelector('[data-grid-search]').value='';root.querySelector('[data-grid-filter]').value='';Object.values(filters).forEach(field=>field.set([]));filter();});
 root.querySelectorAll('[data-plan-expand]').forEach(button=>button.addEventListener('click',()=>root.querySelectorAll('[data-grid-fold]').forEach(node=>node.open=button.dataset.planExpand==='true')));
 root.querySelectorAll('[data-plan-fold-level]').forEach(button=>button.addEventListener('click',()=>{const level=root.querySelector('[data-plan-level-select]').value;root.querySelectorAll('[data-plan-level="'+level+'"]').forEach(node=>{node.open=button.dataset.planFoldLevel==='true';if(node.open)for(let parent=node.parentElement;parent&&parent!==root;parent=parent.parentElement)if(parent.tagName==='DETAILS')parent.open=true;});}));
 root.querySelectorAll('[data-grid-copy-row]').forEach(button=>button.addEventListener('click',async()=>{const row=button.closest('tr'),values=[...row.querySelectorAll('[data-column]')].map(cell=>cell.querySelector('input')?.value??cell.innerText.trim());try{await navigator.clipboard.writeText(values.join('\t'));say('Значения строки скопированы.');}catch{say('Браузер не разрешил копирование.',true);}}));
 const top=root.querySelector('[data-grid-top-scroll]'),view=root.querySelector('[data-grid-header-scroll]'),views=[view,...root.querySelectorAll('[data-grid-section-scroll],[data-grid-scroll]')],action=document.querySelector('[data-plan-action-header]');let left=0,queued=false;
 function sync(source){left=source.scrollLeft;for(const target of [top,...views])if(target!==source&&target.getClientRects().length&&Math.abs(target.scrollLeft-left)>.5)target.scrollLeft=left;}
 [top,...views].forEach(el=>el.addEventListener('scroll',()=>sync(el),{passive:true}));
 function size(){queued=false;root.style.setProperty('--month-grid-viewport',view.clientWidth+'px');const columns=view.querySelectorAll('thead th');if(columns.length>3){const widths=[...columns].slice(0,4).map(column=>column.getBoundingClientRect().width);root.style.setProperty('--month-grid-name-column-width',widths[0]+'px');root.style.setProperty('--month-grid-period-column-width',widths[1]+'px');root.style.setProperty('--month-grid-measure-column-width',widths[2]+'px');root.style.setProperty('--month-grid-label-width',(widths[0]+widths[1]+widths[2])+'px');root.style.setProperty('--month-grid-cell-width',widths[3]+'px');}top.hidden=view.scrollWidth<=view.clientWidth+1;top.firstElementChild.style.width=view.scrollWidth+'px';let offset=60;if(action)offset=(parseFloat(getComputedStyle(action).top)||0)+action.getBoundingClientRect().height+6;root.style.setProperty('--plan-workbench-add-top',offset+'px');const add=root.querySelector('.plan-workbench-add');if(add)offset+=add.getBoundingClientRect().height+6;root.style.setProperty('--month-grid-header-top',offset+'px');for(const viewport of views.slice(1))viewport.querySelectorAll('.month-grid-table,[data-grid-summary]').forEach(table=>{if(!table.getClientRects().length)return;const prior=parseFloat(table.style.getPropertyValue('--grid-inset'))||0,inset=Math.max(0,table.getBoundingClientRect().left-viewport.getBoundingClientRect().left+viewport.scrollLeft+prior);table.style.setProperty('--grid-inset',inset+'px');});for(const target of [top,...views])if(target.getClientRects().length&&Math.abs(target.scrollLeft-left)>.5)target.scrollLeft=left;}
 function layout(){if(!queued){queued=true;requestAnimationFrame(size);}}
 root.addEventListener('toggle',layout,true);window.addEventListener('resize',layout);
 if(window.ResizeObserver){const observer=new ResizeObserver(layout);[root,view,action,root.querySelector('.plan-workbench-add')].filter(Boolean).forEach(el=>observer.observe(el));}size();
 try{const key='gpr-month-grid:'+location.pathname,saved=JSON.parse(sessionStorage.getItem(key)||'null');sessionStorage.removeItem(key);if(saved){root.querySelectorAll('[data-grid-fold]').forEach(node=>node.open=!(saved.folded||[]).includes(node.dataset.gridFold));requestAnimationFrame(()=>{view.scrollLeft=saved.left;sync(view);scrollTo(0,saved.top);});}}catch{}
 const focusParams=new URLSearchParams(location.search),focusWork=focusParams.get('focus_work'),focusKey=focusParams.get('focus_key');
 const focused=focusKey?root.querySelector('[data-grid-entry][data-key="'+CSS.escape(focusKey)+'"]'):focusWork?root.querySelector('[data-grid-entry][data-work-id="'+CSS.escape(focusWork)+'"]'):null;
 if(focused){
  for(let parent=focused.parentElement;parent&&parent!==root;parent=parent.parentElement)if(parent.tagName==='DETAILS')parent.open=true;
  focused.hidden=false;focused.classList.add('plan-added-focus');
  requestAnimationFrame(()=>{focused.scrollIntoView({block:'center',inline:'nearest'});focused.querySelector('input:not(:disabled)')?.focus({preventScroll:true});});
  focusParams.delete('focus_work');focusParams.delete('focus_key');const query=focusParams.toString();history.replaceState(null,'',location.pathname+(query?'?'+query:'')+location.hash);
 }
 window.addEventListener('beforeunload',event=>{if(saving||dirty().length||totalInputs.some(input=>input.value!==input.dataset.originalTotal)){event.preventDefault();event.returnValue='';}});
})();
