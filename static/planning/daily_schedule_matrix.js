(() => {
  const root = document.getElementById('smg-matrix');
  if (!root) return;
  const status = document.getElementById('smg-save-status');
  const add = document.getElementById('smg-add-entry');
  const inputs = [...root.querySelectorAll('.smg-day-input')];
  const totalInputs = [...root.querySelectorAll('[data-smg-total-input]')];
  const changed = () => inputs.filter(input => input.value !== input.dataset.original);
  let saving = false, saveQueued = false, saveTimer = null, activeSave = null;
  function message(text,state) { status.textContent = text; status.dataset.state = state; }
  function refresh() {
    const edits = changed();
    inputs.forEach(input => input.classList.toggle('border-primary',input.value !== input.dataset.original));
    message(edits.length ? `Изменения сохранятся автоматически · ${edits.length} ячеек` : 'Сохранено',edits.length ? 'dirty' : 'saved');
  }
  function scheduleSave(delay=700) {
    clearTimeout(saveTimer);
    if (!changed().length) return;
    saveTimer=setTimeout(saveNow,delay);
  }
  inputs.forEach(input => input.addEventListener('input',()=>{refresh();scheduleSave();}));
  window.addEventListener('beforeunload',event => {
    if (changed().length || totalInputs.some(input=>input.value!==input.dataset.originalTotal) || saving) { event.preventDefault(); event.returnValue = ''; }
  });
  function requireSaved() {
    if (!changed().length && !totalInputs.some(input=>input.value!==input.dataset.originalTotal) && !saving) return true;
    saveNow();message('Дождитесь завершения автосохранения.','saving');return false;
  }
  document.querySelector('.smg-editor').addEventListener('submit',event => { if (!requireSaved()) event.preventDefault(); });
  document.querySelectorAll('[data-smg-action-header] a,#smg-more-actions a').forEach(link => link.addEventListener('click',event => {
    if (!link.getAttribute('href').startsWith('#') && !requireSaved()) event.preventDefault();
  }));
  const switcher=document.querySelector('[data-smg-month-switch]');
  switcher?.addEventListener('change',()=>{if(requireSaved())window.location.assign(switcher.value);else switcher.value=window.location.pathname;});
  const handoff=document.querySelector('[data-smg-handoff]');
  document.querySelector('[data-smg-open-handoff]')?.addEventListener('click',()=>{if(requireSaved())handoff.showModal();});
  document.querySelector('[data-smg-close-handoff]')?.addEventListener('click',()=>handoff.close());
  const rework=document.querySelector('[data-smg-rework]');
  document.querySelector('[data-smg-open-rework]')?.addEventListener('click',()=>{if(requireSaved())rework.showModal();});
  document.querySelector('[data-smg-close-rework]')?.addEventListener('click',()=>rework.close());
  const more=document.getElementById('smg-more-actions'),moreButton=document.querySelector('[popovertarget="smg-more-actions"]');
  function positionMore(){if(!more?.matches(':popover-open'))return;const rect=moreButton.getBoundingClientRect();more.style.margin='0';more.style.inset='auto';more.style.top=Math.min(rect.bottom+5,window.innerHeight-more.offsetHeight-8)+'px';more.style.left=Math.max(8,Math.min(rect.left,window.innerWidth-more.offsetWidth-8))+'px';}
  more?.addEventListener('toggle',positionMore);window.addEventListener('resize',positionMore);window.addEventListener('scroll',positionMore,{passive:true});
  function saveNow() {
    clearTimeout(saveTimer);saveTimer=null;
    if (saving) { saveQueued=true; return activeSave; }
    const edits = changed();
    if(root.querySelector('[data-smg-total-input]:invalid')){message('Проверьте итог работы за месяц.','error');return Promise.resolve(false);}
    if(root.querySelector('[data-smg-fill-month]:invalid')){message('Проверьте месячное количество: требуется целое неотрицательное число.','error');return Promise.resolve(false);}
    if (!edits.length) { message('Сохранено','saved'); return Promise.resolve(true); }
    if (edits.some(input => !input.value || !input.checkValidity())) { message('Проверьте числа: значения должны быть неотрицательными и соответствовать шагу поля.','error'); return Promise.resolve(false); }
    const entries = new Map();
    edits.forEach(input => {
      const body = input.closest('[data-smg-entry]');
      if (!entries.has(body.dataset.entryId)) entries.set(body.dataset.entryId,{id:body.dataset.entryId,revision:body.dataset.revision,changes:[]});
      entries.get(body.dataset.entryId).changes.push({date:input.dataset.date,item_id:input.dataset.item ? Number(input.dataset.item) : null,field:input.dataset.field,value:input.value});
    });
    const submitted=new Map(edits.map(input=>[input,input.value]));saving=true;message('Сохранение…','saving');
    activeSave=(async()=>{try {
      const response = await fetch(window.location.pathname,{method:'POST',headers:{'Content-Type':'application/json','X-CSRFToken':document.querySelector('.smg-editor [name="csrfmiddlewaretoken"]').value},body:JSON.stringify({entries:[...entries.values()]})});
      const result = await response.json().catch(()=>{throw new Error('Сервер не подтвердил сохранение СМГ. Повторите попытку.');});
      if (!response.ok) throw new Error(result.error || 'Не удалось сохранить СМГ.');
      root.querySelectorAll('[data-smg-entry]').forEach(body=>{const revision=result.revisions?.[body.dataset.entryId];if(revision!==undefined)body.dataset.revision=String(revision);});
      edits.forEach(input => { if(input.value===submitted.get(input))input.dataset.original=input.value; });totalInputs.forEach(input=>input.dataset.originalTotal=input.value);
      refresh();if((result.warnings||[]).length&&!changed().length)message('Сохранено с предупреждением: '+result.warnings.join(' '),'warning');
      return true;
    } catch (error) { message((error.message || 'Ошибка сохранения.')+' Изменения остаются в таблице.','error');return false; }
    finally { saving=false;activeSave=null;if(saveQueued){saveQueued=false;scheduleSave(300);} }})();
    return activeSave;
  }
  async function flush(){for(let attempt=0;attempt<5;attempt++){if(!saving&&!changed().length&&!totalInputs.some(input=>input.value!==input.dataset.originalTotal))return true;if(!await saveNow())return false;}return false;}
  if(inputs.length){status.title='Ctrl+S — сохранить сейчас';document.addEventListener('keydown',event=>{
    if(event.defaultPrevented||event.repeat||event.altKey||event.shiftKey||!(event.ctrlKey||event.metaKey)||event.key.toLowerCase()!=='s')return;
    event.preventDefault();saveNow();
  });}
  window.smgSaveUI={canLeave:requireSaved,saveNow,flush};
})();
