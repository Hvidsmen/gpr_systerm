(() => {
  const dialog = document.getElementById('planning-branch-picker');
  if (!dialog) return;
  const options = JSON.parse(document.getElementById('planning-branch-options').textContent);
  const quickConfig = JSON.parse(document.getElementById('planning-branch-quick-catalogue')?.textContent || '{}');
  const planForm = dialog.querySelector('form');
  const select = dialog.querySelector('select[name="selection"]');
  const search = dialog.querySelector('[data-branch-search]');
  const objectFilter = dialog.querySelector('[data-branch-object]');
  const packageFilter = dialog.querySelector('[data-branch-package]');
  let currentLevel = 'object';
  const copy = {
    object: ['Добавить комплексный объект', 'Комплексный объект', 'Комплексный объект добавляется со всеми своими комплексами и работами.'],
    package: ['Добавить комплексную работу', 'Комплексная работа', 'Комплексная работа добавляется со всеми своими работами в составе своего комплексного объекта. Соседние комплексы не добавляются.'],
    work: ['Добавить работу', 'Работа', 'Работа добавляется в своём комплексе и комплексном объекте, без соседних работ. Можно выбрать и самостоятельную работу.']
  };
  const matchesObject = row => !objectFilter.value || (objectFilter.value === '__none__' ? !row.object_id : row.object_id === objectFilter.value);
  function rebuildPackages() {
    const previous = packageFilter.value;
    const rows = options.filter(row => row.level === 'package' && matchesObject(row));
    packageFilter.replaceChildren(new Option('Все комплексные работы', ''));
    rows.forEach(row => packageFilter.add(new Option(row.label, row.package_id)));
    if (rows.some(row => row.package_id === previous)) packageFilter.value = previous;
  }
  function refresh() {
    const previous = select.value;
    const terms = search.value.trim().toLocaleLowerCase('ru').split(/\s+/).filter(Boolean);
    const rows = options.filter(row => row.level === currentLevel &&
      (currentLevel === 'object' || matchesObject(row)) &&
      (currentLevel !== 'work' || !packageFilter.value || row.package_id === packageFilter.value) &&
      terms.every(term => row.label.toLocaleLowerCase('ru').includes(term)));
    select.replaceChildren(new Option(rows.length ? `Выберите: ${copy[currentLevel][1].toLowerCase()}` : 'По запросу ничего не найдено', ''));
    rows.forEach(row => select.add(new Option(row.label, row.value)));
    if (rows.some(row => row.value === previous)) select.value = previous;
    select.dispatchEvent(new Event('change', {bubbles: true}));
    dialog.querySelector('[data-branch-empty]').hidden = rows.length !== 0;
    dialog.querySelector('[data-branch-quick-actions]').hidden = rows.length !== 0 || !['package', 'work'].includes(currentLevel);
  }
  select.addEventListener('change', () => {dialog.querySelector('[data-submit-branch]').disabled = !select.value;});
  objectFilter.addEventListener('change', () => {rebuildPackages(); refresh();});
  packageFilter.addEventListener('change', refresh);
  search.addEventListener('input', refresh);
  document.querySelectorAll('[data-open-branch]').forEach(button => button.addEventListener('click', () => {
    if(window.planWorkbench&&!window.planWorkbench.canLeave())return;
    currentLevel = button.dataset.openBranch;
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
    select.value = '';
    select.required = true;
    refresh();
    dialog.showModal();
    search.focus();
  }));
  const quick = dialog.querySelector('[data-branch-quick-create]');
  if (quick) {
    const name = quick.querySelector('[data-branch-quick-name]'), section = quick.querySelector('[data-branch-quick-section]'), complexObject = quick.querySelector('[data-branch-quick-object]'), unit = quick.querySelector('[data-branch-quick-unit]'), profile = quick.querySelector('[data-branch-quick-profile]'), errors = quick.querySelector('[data-branch-quick-errors]'), save = quick.querySelector('[data-branch-quick-save]');
    let quickKind = 'simple';
    const fill = (selectNode, rows, placeholder, label) => {selectNode.replaceChildren(new Option(placeholder, ''));rows.forEach(row => selectNode.add(new Option(label(row), row.id)));};
    fill(section, quickConfig.sections || [], 'Выберите раздел', row => row.name);
    fill(complexObject, quickConfig.complex_objects || [], 'Без комплексного объекта', row => row.name);
    fill(unit, quickConfig.units || [], 'Выберите единицу', row => `${row.symbol} — ${row.name}`);
    fill(profile, quickConfig.profiles || [], 'Выберите профиль', row => row.name);
    complexObject.addEventListener('change', () => {const row=(quickConfig.complex_objects || []).find(item => String(item.id)===complexObject.value);if(row)section.value=String(row.section_id);});
    function showErrors(messages) {errors.textContent=messages.join(' ');errors.hidden=!messages.length;}
    function closeQuick() {quick.hidden=true;showErrors([]);}
    dialog.querySelectorAll('[data-branch-quick-open]').forEach(button => button.addEventListener('click', () => {
      quickKind=button.dataset.branchQuickOpen;
      quick.hidden=false;showErrors([]);name.value=search.value.trim();
      quick.querySelector('[data-branch-quick-title]').textContent=quickKind==='composite'?'Новая комплексная работа':'Новая обычная работа';
      quick.querySelector('[data-branch-quick-object-field]').hidden=quickKind!=='composite';
      quick.querySelector('[data-branch-quick-profile-field]').hidden=quickKind!=='simple';
      const selectedObject=objectFilter.value && objectFilter.value!=='__none__' ? (quickConfig.complex_objects || []).find(row => String(row.id)===objectFilter.value) : null;
      complexObject.value=quickKind==='composite' && selectedObject ? String(selectedObject.id) : '';
      if(selectedObject)section.value=String(selectedObject.section_id);
      quick.scrollIntoView({block:'nearest'});name.focus();
    }));
    quick.querySelectorAll('[data-branch-quick-cancel]').forEach(button => button.addEventListener('click', closeQuick));
    save.addEventListener('click', async () => {
      const monthInputs=[...planForm.querySelectorAll('[name="months"]')];
      const missing=[];if(!name.value.trim())missing.push('Укажите название.');if(!section.value)missing.push('Выберите раздел.');if(!unit.value)missing.push('Выберите единицу измерения.');if(quickKind==='simple'&&!profile.value)missing.push('Выберите профиль нагрузки.');if(monthInputs.length&&!monthInputs.some(input=>input.checked))missing.push('Выберите хотя бы один месяц плана.');
      if(missing.length){showErrors(missing);return;}
      const data=new FormData();data.set('csrfmiddlewaretoken',planForm.querySelector('[name=csrfmiddlewaretoken]').value);data.set('construction_object',quickConfig.object_id || '');data.set('kind',quickKind);data.set('name',name.value.trim());data.set('section',section.value);data.set('complex_object',quickKind==='composite'?complexObject.value:'');data.set('unit',unit.value);data.set('load_profile',quickKind==='simple'?profile.value:'');
      save.disabled=true;save.textContent='Создаём…';showErrors([]);
      try {
        const response=await fetch(quick.dataset.url,{method:'POST',body:data,credentials:'same-origin',headers:{'X-Requested-With':'XMLHttpRequest'}}),payload=await response.json();
        if(!response.ok){showErrors(Object.values(payload.errors || {form:['Не удалось создать работу.']}).flat());return;}
        if(!options.some(row => row.value===payload.option.value))options.push(payload.option);
        currentLevel=payload.option.level;const levelField=planForm.querySelector('[name=branch_level]');if(levelField)levelField.value=currentLevel;
        search.value='';rebuildPackages();refresh();select.value=payload.token;select.dispatchEvent(new Event('change',{bubbles:true}));closeQuick();planForm.requestSubmit(planForm.querySelector('[data-submit-branch]'));
      } catch (_) {showErrors(['Не удалось связаться с порталом. Повторите попытку.']);}
      finally {save.disabled=false;save.textContent='Создать и добавить в план';}
    });
  }
  if(dialog.dataset.openLevel)requestAnimationFrame(()=>document.querySelector('[data-open-branch="'+dialog.dataset.openLevel+'"]')?.click());
  dialog.querySelectorAll('[data-close-branch]').forEach(button => button.addEventListener('click', () => dialog.close()));
})();
