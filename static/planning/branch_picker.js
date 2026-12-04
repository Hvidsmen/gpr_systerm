(() => {
  const dialog = document.getElementById('planning-branch-picker');
  if (!dialog) return;
  let options = JSON.parse(document.getElementById('planning-branch-options').textContent);
  const quickConfig = JSON.parse(document.getElementById('planning-branch-quick-catalogue')?.textContent || '{}');
  const planForm = dialog.querySelector('form');
  const select = dialog.querySelector('select[name="selection"]');
  const search = dialog.querySelector('[data-branch-search]');
  const objectFilter = dialog.querySelector('[data-branch-object]');
  const packageFilter = dialog.querySelector('[data-branch-package]');
  const singleSelection = dialog.querySelector('[data-branch-single-selection]');
  const workMulti = dialog.querySelector('[data-branch-work-multi]');
  const workList = dialog.querySelector('[data-branch-work-list]');
  const workValues = dialog.querySelector('[data-branch-work-values]');
  const workError = dialog.querySelector('[data-branch-work-error]');
  const composition = dialog.querySelector('[data-branch-composition]');
  const checklist = dialog.querySelector('[data-branch-checklist]');
  const customized = dialog.querySelector('[data-branch-customized]');
  const checkError = dialog.querySelector('[data-branch-check-error]');
  const checkedByObject = new Map();
  const checkedWorks = new Set();
  let visibleWorkRows = [];
  let currentLevel = 'object';
  let openQuickPanel = null;
  const copy = {
    object: ['Добавить комплексный объект', 'Комплексный объект', 'Выберите объект, затем отметьте комплексы и работы, которые нужно добавить в план.'],
    package: ['Добавить комплексную работу', 'Комплексная работа', 'Выберите комплексную работу, затем отметьте работы из её состава, которые нужно добавить в план.'],
    work: ['Добавить работу', 'Работа', 'Работа добавляется в своём комплексе и комплексном объекте, без соседних работ. Можно выбрать и самостоятельную работу.']
  };
  const planLabel = row => row.label + (row.in_plan ? ' — уже в плане' : '');
  const planName = row => row.name + (row.in_plan ? ' — уже в плане' : '');
  const searchWords = value => value.toLocaleLowerCase('ru').replace(/ё/g, 'е').replace(/[^a-zа-я0-9]+/gi, ' ').trim().split(/\s+/).filter(Boolean);
  function oneEditApart(left, right) {
    if (left === right) return true;
    if (left.length < 4 || right.length < 4 || Math.abs(left.length - right.length) > 1) return false;
    let i=0,j=0,edits=0;
    while(i<left.length&&j<right.length){
      if(left[i]===right[j]){i++;j++;continue;}
      if(++edits>1)return false;
      if(left.length>right.length)i++;else if(right.length>left.length)j++;else{i++;j++;}
    }
    return edits+(i<left.length||j<right.length?1:0)<=1;
  }
  function matchesSearch(row, query) {
    const terms=searchWords(query);if(!terms.length)return true;
    const words=searchWords(row.label);
    return terms.every(term=>words.some(word=>word.includes(term)||oneEditApart(word,term)));
  }
  const matchesObject = row => !objectFilter.value || (objectFilter.value === '__none__' ? !row.object_id : row.object_id === objectFilter.value);
  function rebuildPackages() {
    const previous = packageFilter.value;
    const rows = options.filter(row => row.level === 'package' && matchesObject(row));
    packageFilter.replaceChildren(new Option('Все комплексные работы', ''));
    rows.forEach(row => packageFilter.add(new Option(planLabel(row), row.package_id)));
    if (rows.some(row => row.package_id === previous)) packageFilter.value = previous;
  }
  function refresh() {
    const rows = options.filter(row => row.level === currentLevel &&
      (currentLevel === 'object' || matchesObject(row)) &&
      (currentLevel !== 'work' || !packageFilter.value || row.package_id === packageFilter.value) &&
      matchesSearch(row,search.value));
    if (currentLevel === 'work') renderWorkChoices(rows);
    else {
      const previous = select.value;
      select.replaceChildren(new Option(rows.length ? `Выберите: ${copy[currentLevel][1].toLowerCase()}` : 'По запросу ничего не найдено', ''));
      rows.forEach(row => select.add(new Option(planLabel(row), row.value)));
      if (rows.some(row => row.value === previous)) select.value = previous;
      select.dispatchEvent(new Event('change', {bubbles: true}));
    }
    dialog.querySelector('[data-branch-empty]').hidden = rows.length !== 0;
    const quickActions=dialog.querySelector('[data-branch-quick-actions]');if(quickActions)quickActions.hidden=rows.length !== 0;
  }
  const submit = dialog.querySelector('[data-submit-branch]');
  const selectedChecks = () => [...checklist.querySelectorAll('[name="branch_selections"]:checked')];
  function syncWorkValues() {
    workValues.replaceChildren();
    checkedWorks.forEach(value => {
      const input=document.createElement('input');input.type='hidden';input.name='branch_selections';input.value=value;workValues.append(input);
    });
    const first=checkedWorks.values().next().value || '';
    select.replaceChildren(new Option(first ? 'Выбранные работы' : 'Выберите работы',''));
    if(first){select.add(new Option(first,first));select.value=first;}
    customized.value=checkedWorks.size?'1':'';
    updateSubmit();
  }
  function renderWorkChoices(rows) {
    visibleWorkRows=rows;
    composition.hidden=true;checklist.replaceChildren();checkError.hidden=true;
    workList.replaceChildren();
    rows.forEach(row=>{
      const label=document.createElement('label'),box=document.createElement('input'),name=document.createElement('span');
      label.className='branch-work-option';box.type='checkbox';box.className='form-check-input';box.checked=checkedWorks.has(row.value);name.textContent=planLabel(row);if(row.in_plan)label.classList.add('is-in-plan');
      box.addEventListener('change',()=>{if(box.checked)checkedWorks.add(row.value);else checkedWorks.delete(row.value);syncWorkValues();});
      label.append(box,name);workList.append(label);
    });
    syncWorkValues();
  }
  function updateSubmit() {
    const missingWork=currentLevel==='work'&&!checkedWorks.size;
    const missing = !composition.hidden && !selectedChecks().length;
    submit.disabled = missingWork || !select.value || missing;
    checkError.hidden = !missing;
    workError.hidden=!missingWork;
  }
  function rememberChecks(objectId) {
    checkedByObject.set(objectId,new Set(selectedChecks().map(input=>input.value)));
  }
  function renderComposition() {
    checklist.replaceChildren();composition.hidden=true;customized.value='';checkError.hidden=true;
    if(currentLevel==='work'){syncWorkValues();return;}
    const objectMode=currentLevel==='object'&&select.value.startsWith('object:'),packageMode=currentLevel==='package'&&select.value.startsWith('package:');
    if(!objectMode&&!packageMode){updateSubmit();return;}
    const scopeKey=select.value,scopeId=select.value.split(':')[1];
    const packages=objectMode?options.filter(row=>row.object_id===scopeId&&row.value.startsWith('package:')):options.filter(row=>row.value===select.value);
    if(packageMode&&!options.some(row=>row.value.startsWith('item:')&&row.package_id===scopeId)){updateSubmit();return;}
    const remembered=checkedByObject.get(scopeKey);
    packages.forEach(packageRow=>{
      const packageId=packageRow.value.split(':')[1],children=options.filter(row=>row.value.startsWith('item:')&&row.package_id===packageId);
      const block=document.createElement('div');block.className='branch-object-package';
      const packageLabel=document.createElement('label'),packageBox=document.createElement('input');packageBox.type='checkbox';packageBox.className='form-check-input';
      const packageName=document.createElement('span');packageName.textContent=planName(packageRow);if(packageRow.in_plan)packageLabel.classList.add('is-in-plan');packageLabel.append(packageBox,packageName);block.append(packageLabel);
      if(children.length){
        const childList=document.createElement('div');childList.className='branch-object-items';
        const childBoxes=children.map(row=>{
          const label=document.createElement('label'),box=document.createElement('input'),name=document.createElement('span');
          box.type='checkbox';box.className='form-check-input';box.name='branch_selections';box.value=row.value;box.dataset.itemId=row.value.split(':')[1];box.dataset.parentId=row.parent_id||'';box.checked=remembered?remembered.has(row.value):true;name.textContent=planName(row);if(row.in_plan)label.classList.add('is-in-plan');label.append(box,name);childList.append(label);return box;
        });
        const syncPackage=()=>{const count=childBoxes.filter(box=>box.checked).length;packageBox.checked=count===childBoxes.length;packageBox.indeterminate=count>0&&count<childBoxes.length;};
        const descendants=box=>{const ids=new Set([box.dataset.itemId]),result=[];let changed=true;while(changed){changed=false;childBoxes.forEach(candidate=>{if(!ids.has(candidate.dataset.itemId)&&ids.has(candidate.dataset.parentId)){ids.add(candidate.dataset.itemId);result.push(candidate);changed=true;}});}return result;};
        const ancestors=box=>{const byId=new Map(childBoxes.map(candidate=>[candidate.dataset.itemId,candidate])),result=[];let parent=box.dataset.parentId;while(parent&&byId.has(parent)){const candidate=byId.get(parent);result.push(candidate);parent=candidate.dataset.parentId;}return result;};
        childBoxes.forEach(box=>box.addEventListener('change',()=>{descendants(box).forEach(candidate=>candidate.checked=box.checked);if(!box.checked)ancestors(box).forEach(candidate=>candidate.checked=false);syncPackage();rememberChecks(scopeKey);updateSubmit();}));
        packageBox.addEventListener('change',()=>{childBoxes.forEach(box=>box.checked=packageBox.checked);packageBox.indeterminate=false;rememberChecks(scopeKey);updateSubmit();});
        syncPackage();block.append(childList);
      }else{
        packageBox.name='branch_selections';packageBox.value=packageRow.value;packageBox.checked=remembered?remembered.has(packageRow.value):true;
        packageBox.addEventListener('change',()=>{rememberChecks(scopeKey);updateSubmit();});
      }
      checklist.append(block);
    });
    composition.hidden=false;customized.value='1';rememberChecks(scopeKey);updateSubmit();
  }
  select.addEventListener('change', renderComposition);
  dialog.querySelector('[data-branch-check-all]').addEventListener('click',()=>{checklist.querySelectorAll('input[type=checkbox]').forEach(box=>{box.checked=true;box.indeterminate=false;});if(select.value)rememberChecks(select.value);updateSubmit();});
  dialog.querySelector('[data-branch-uncheck-all]').addEventListener('click',()=>{checklist.querySelectorAll('input[type=checkbox]').forEach(box=>{box.checked=false;box.indeterminate=false;});if(select.value)rememberChecks(select.value);updateSubmit();});
  dialog.querySelector('[data-branch-work-check-all]').addEventListener('click',()=>{visibleWorkRows.forEach(row=>checkedWorks.add(row.value));renderWorkChoices(visibleWorkRows);});
  dialog.querySelector('[data-branch-work-uncheck-all]').addEventListener('click',()=>{visibleWorkRows.forEach(row=>checkedWorks.delete(row.value));renderWorkChoices(visibleWorkRows);});
  planForm.addEventListener('submit',event=>{
    if(currentLevel==='work'&&!checkedWorks.size){event.preventDefault();updateSubmit();workMulti.scrollIntoView({block:'nearest'});return;}
    if(!composition.hidden&&!selectedChecks().length){event.preventDefault();updateSubmit();composition.scrollIntoView({block:'nearest'});}
  });
  objectFilter.addEventListener('change', () => {rebuildPackages(); refresh();});
  packageFilter.addEventListener('change', refresh);
  search.addEventListener('input', refresh);
  let openRequest=0;
  async function openPicker(level, quickKind = '') {
    if(window.planWorkbench&&!window.planWorkbench.canLeave())return;
    const request=++openRequest;
    try{
      const response=await fetch(dialog.dataset.optionsUrl,{headers:{Accept:'application/json'},cache:'no-store'});
      if(response.ok){const payload=await response.json();if(request!==openRequest)return;if(Array.isArray(payload.options))options=payload.options;}
    }catch(error){/* The embedded active catalogue remains a safe fallback. */}
    checkedByObject.clear();
    checkedWorks.clear();
    workValues.replaceChildren();
    currentLevel = level;
    const levelField=dialog.querySelector('[name=branch_level]');if(levelField)levelField.value=currentLevel;
    dialog.querySelector('#branch-picker-title').textContent = copy[currentLevel][0];
    dialog.querySelector('[data-branch-label]').textContent = copy[currentLevel][1];
    dialog.querySelector('[data-branch-description]').textContent = copy[currentLevel][2];
    search.value = '';
    objectFilter.replaceChildren(new Option('Все комплексные объекты', ''));
    options.filter(row => row.level === 'object').forEach(row => objectFilter.add(new Option(row.label, row.object_id)));
    if (options.some(row => row.level !== 'object' && !row.object_id)) objectFilter.add(new Option('Без комплексного объекта', '__none__'));
    objectFilter.value = '';
    packageFilter.value = '';
    rebuildPackages();
    dialog.querySelector('[data-branch-object-filter]').hidden = currentLevel === 'object';
    dialog.querySelector('[data-branch-package-filter]').hidden = currentLevel !== 'work';
    singleSelection.hidden=currentLevel==='work';
    workMulti.hidden=currentLevel!=='work';
    select.value = '';
    select.required = true;
    refresh();
    dialog.showModal();
    if (quickKind && openQuickPanel) openQuickPanel(quickKind, '');
    else search.focus();
  }
  document.querySelectorAll('[data-open-branch]').forEach(button => button.addEventListener('click', () => openPicker(button.dataset.openBranch)));
  document.querySelectorAll('[data-open-quick-work]').forEach(button => button.addEventListener('click', () => {
    const kind=button.dataset.openQuickWork;
    openPicker(kind==='object'?'object':kind==='composite'?'package':'work',kind);
  }));
  const quick = dialog.querySelector('[data-branch-quick-create]');
  if (quick) {
    const name = quick.querySelector('[data-branch-quick-name]'), section = quick.querySelector('[data-branch-quick-section]'), complexObject = quick.querySelector('[data-branch-quick-object]'), unit = quick.querySelector('[data-branch-quick-unit]'), profile = quick.querySelector('[data-branch-quick-profile]'), errors = quick.querySelector('[data-branch-quick-errors]'), status = quick.querySelector('[data-branch-quick-status]'), help = quick.querySelector('[data-branch-quick-help]'), save = quick.querySelector('[data-branch-quick-save]');
    let quickKind = 'simple';
    const fill = (selectNode, rows, placeholder, label) => {selectNode.replaceChildren(new Option(placeholder, ''));rows.forEach(row => selectNode.add(new Option(label(row), row.id)));};
    fill(section, quickConfig.sections || [], 'Выберите раздел', row => row.name);
    fill(complexObject, quickConfig.complex_objects || [], 'Без комплексного объекта', row => row.name);
    fill(unit, quickConfig.units || [], 'Выберите единицу', row => `${row.symbol} — ${row.name}`);
    fill(profile, quickConfig.profiles || [], 'Выберите профиль', row => row.name);
    complexObject.addEventListener('change', () => {const row=(quickConfig.complex_objects || []).find(item => String(item.id)===complexObject.value);if(row)section.value=String(row.section_id);});
    function showErrors(messages) {errors.textContent=messages.join(' ');errors.hidden=!messages.length;}
    function showStatus(message) {status.textContent=message;status.hidden=!message;}
    function saveLabel() {return quickKind==='object'?'Создать объект и перейти к комплексной работе':'Создать и добавить в план';}
    function openQuick(kind, initialName=search.value.trim()) {
      quickKind=kind;
      quick.hidden=false;showErrors([]);showStatus('');name.value=initialName;
      quick.querySelector('[data-branch-quick-title]').textContent=quickKind==='object'?'Новый комплексный объект':quickKind==='composite'?'Новая комплексная работа':'Новая обычная работа';
      help.textContent=quickKind==='object'?'Комплексный объект сохранится в справочнике. Затем здесь же создайте его первую комплексную работу.':'Работа сохранится в справочнике и сразу добавится в открытый план.';
      quick.querySelector('[data-branch-quick-object-field]').hidden=quickKind!=='composite';
      quick.querySelector('[data-branch-quick-profile-field]').hidden=quickKind!=='simple';
      quick.querySelector('[data-branch-quick-unit-field]').hidden=quickKind==='object';
      const selectedObject=objectFilter.value && objectFilter.value!=='__none__' ? (quickConfig.complex_objects || []).find(row => String(row.id)===objectFilter.value) : null;
      complexObject.value=quickKind==='composite' && selectedObject ? String(selectedObject.id) : '';
      if(selectedObject)section.value=String(selectedObject.section_id);
      save.textContent=saveLabel();
      quick.scrollIntoView({block:'nearest'});name.focus();
    }
    openQuickPanel=openQuick;
    function closeQuick() {quick.hidden=true;showErrors([]);showStatus('');}
    dialog.querySelectorAll('[data-branch-quick-open]').forEach(button => button.addEventListener('click', () => openQuick(button.dataset.branchQuickOpen)));
    quick.querySelectorAll('[data-branch-quick-cancel]').forEach(button => button.addEventListener('click', closeQuick));
    save.addEventListener('click', async () => {
      const monthInputs=[...planForm.querySelectorAll('[name="months"]')];
      const missing=[];if(!name.value.trim())missing.push('Укажите название.');if(!section.value)missing.push('Выберите раздел.');if(quickKind!=='object'&&!unit.value)missing.push('Выберите единицу измерения.');if(quickKind==='simple'&&!profile.value)missing.push('Выберите профиль нагрузки.');if(quickKind!=='object'&&monthInputs.length&&!monthInputs.some(input=>input.checked))missing.push('Выберите хотя бы один месяц плана.');
      if(missing.length){showErrors(missing);return;}
      const data=new FormData();data.set('csrfmiddlewaretoken',planForm.querySelector('[name=csrfmiddlewaretoken]').value);data.set('construction_object',quickConfig.object_id || '');data.set('kind',quickKind);data.set('name',name.value.trim());data.set('section',section.value);data.set('complex_object',quickKind==='composite'?complexObject.value:'');data.set('unit',quickKind==='object'?'':unit.value);data.set('load_profile',quickKind==='simple'?profile.value:'');
      save.disabled=true;save.textContent='Создаём…';showErrors([]);
      try {
        const response=await fetch(quick.dataset.url,{method:'POST',body:data,credentials:'same-origin',headers:{'X-Requested-With':'XMLHttpRequest'}}),payload=await response.json();
        if(!response.ok){showErrors(Object.values(payload.errors || {form:['Не удалось создать работу.']}).flat());return;}
        if(payload.kind==='object'){
          const objects=quickConfig.complex_objects || (quickConfig.complex_objects=[]);
          if(!objects.some(row=>String(row.id)===String(payload.object.id)))objects.push(payload.object);
          fill(complexObject,objects,'Без комплексного объекта',row=>row.name);
          openQuick('composite','');complexObject.value=String(payload.object.id);complexObject.dispatchEvent(new Event('change',{bubbles:true}));section.value=String(payload.object.section_id);
          showStatus(`Комплексный объект «${payload.object.name}» ${payload.created?'создан':'уже был в справочнике и выбран'}. Теперь создайте комплексную работу.`);
          return;
        }
        if(!options.some(row => row.value===payload.option.value))options.push(payload.option);
        currentLevel=payload.option.level;const levelField=planForm.querySelector('[name=branch_level]');if(levelField)levelField.value=currentLevel;
        search.value='';rebuildPackages();
        if(currentLevel==='work'){checkedWorks.add(payload.token);refresh();}
        else{refresh();select.value=payload.token;select.dispatchEvent(new Event('change',{bubbles:true}));}
        closeQuick();planForm.requestSubmit(planForm.querySelector('[data-submit-branch]'));
      } catch (_) {showErrors(['Не удалось связаться с порталом. Повторите попытку.']);}
      finally {save.disabled=false;save.textContent=saveLabel();}
    });
  }
  if(dialog.dataset.openLevel)requestAnimationFrame(()=>document.querySelector('[data-open-branch="'+dialog.dataset.openLevel+'"]')?.click());
  dialog.querySelectorAll('[data-close-branch]').forEach(button => button.addEventListener('click', () => dialog.close()));
})();
