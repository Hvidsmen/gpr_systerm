(() => {
  'use strict';
  const data = document.getElementById('access-group-options');
  if (!data) return;
  const config = JSON.parse(data.textContent);
  const form = document.querySelector('[data-access-form]') || document;
  const group = form.querySelector('[name=access_groups]');
  const role = form.querySelector('[name=role]');
  const objects = form.querySelector('[name=objects], [name=assigned_objects]');
  const additionalObjects = form.querySelector('[name=production_additional_objects]');
  const selectedAdditional = () => Array.from(additionalObjects?.selectedOptions || []);
  const hint = form.querySelector('[data-access-scope]');
  if (!group || !role || !objects) return;
  const limitedRoles = ['PLANNER', 'FOREMAN', 'DISPATCHER', 'PERSONNEL_DISPATCHER', 'MECHANIZATION_DISPATCHER', 'ALL_FACT_DISPATCHER', 'FUEL_WAREHOUSE'];
  let individual = null;
  const labels = select => Array.from(select.selectedOptions).map(option => option.textContent.trim());
  const selectedObjects = () => Array.from(objects.selectedOptions);
  function explain() {
    const selectedGroups = config.groups.filter(item => Array.from(group.selectedOptions).some(option => String(item.id) === option.value));
    const codes = selectedGroups.length ? selectedGroups.map(item => config.roles[String(item.role)]) : [config.roles[role.value]];
    const code = codes[0];
    const limited = codes.some(value => limitedRoles.includes(value));
    const catalog = codes.some(value => ['PERSONNEL_CATALOG_MANAGER', 'EQUIPMENT_CATALOG_MANAGER'].includes(value));
    const planner = codes.includes('PLANNER');
    const plannerEntry = planner && codes.includes('OBSERVER');
    const mechanization = codes.includes('MECHANIZATION_DISPATCHER');
    const production = codes.some(value => ['DISPATCHER', 'ALL_FACT_DISPATCHER'].includes(value));
    const primary = selectedObjects();
    const primaryIds = new Set(primary.map(option => option.value));
    const extra = selectedAdditional().filter(option => !primaryIds.has(option.value));
    const total = primary.length + extra.length;
    const allObjects = (planner || mechanization) && !total;
    let description = 'Выберите группу или роль, чтобы увидеть область доступа.';
    if (catalog) description = code === 'PERSONNEL_CATALOG_MANAGER' ? 'Только справочники сотрудников и должностей своей компании. Планы и факт недоступны.' : 'Только справочник техники своей компании. Планы и факт недоступны.';
    else if (limited) description = 'Доступ только к назначенным объектам. Если список пуст, доступа к объектам нет.';
    else if (code) description = 'Эта роль имеет доступ ко всем объектам своей компании в разрешённых ей разделах. Выбранный список объектов не ограничивает её доступ.';
    if (production) description = 'По обоим спискам можно смотреть и изменять производственный факт. Ежедневные задания создаются только по основным объектам.';
    if (allObjects) description = 'Оба списка пусты. Доступны все объекты компании в пределах роли.';
    else if (mechanization || planner) description = 'Область доступа ограничена выбранными объектами.';
    if (plannerEntry) {
      description = allObjects
        ? 'Планировщик с ролью «Наблюдатель» может вносить факт на всех объектах компании.'
        : 'Ввод факта доступен на объектах из обоих списков. На остальных объектах доступен только просмотр.';
    } else if (planner && !production && !mechanization) {
      description += ' С одной ролью «Планировщик» факт доступен только для просмотра.';
    }
    if (code === 'FUEL_WAREHOUSE') description += ' Ввод ГСМ за день; местонахождения доступны по связям с назначенными объектами. Работы, люди и техника недоступны.';
    if (hint) {
      hint.textContent = description;
      hint.classList.toggle('is-warning', limited && !allObjects && !primary.length && !((production || planner || mechanization) && extra.length));
    }
    const set = (selector, text) => { const node = form.querySelector(selector); if (node) node.textContent = text; };
    set('[data-summary-group]', group.selectedOptions.length ? labels(group).join(', ') : 'Индивидуальные права');
    set('[data-summary-role]', selectedGroups.length ? [...new Set(selectedGroups.map(item => item.role_name))].join(', ') : role.value ? labels(role)[0] : 'Пока не выбраны');
    let summary = code ? 'Все объекты компании · в пределах роли' : 'Укажите роль или выберите группу.';
    if (plannerEntry) {
      summary = allObjects ? 'Ввод факта на всех объектах компании' : 'Объектов для ввода факта — ' + total;
    } else if (!allObjects) {
      if (production) summary = 'С ежедневными заданиями: ' + primary.length + '. Можно просматривать и изменять факт.';
      else if (planner || mechanization) summary = 'Назначено объектов — ' + total;
      else if (catalog) summary = 'Работа со справочником компании';
      else if (limited) summary = primary.length ? 'Назначено объектов — ' + primary.length : 'Объекты не назначены — доступ к ним закрыт';
    }
    set('[data-summary-scope]', summary);
    set('[data-summary-additional-objects]', (production || planner || mechanization) && extra.length ? 'Дополнительно без ежедневных заданий — ' + extra.map(option => option.textContent.trim()).join(', ') : '');
    const chips = form.querySelector('[data-summary-objects]');
    if (chips) {
      chips.replaceChildren();
      if (limited) {
        for (const option of primary.slice(0, 6)) {
          const chip = document.createElement('span'); chip.textContent = option.textContent.trim(); chips.append(chip);
        }
        if (primary.length > 6) { const more = document.createElement('span'); more.textContent = 'Ещё ' + (primary.length - 6); chips.append(more); }
      }
    }
  }
  function changed(initial = false) {
    const selected = config.groups.filter(item => Array.from(group.selectedOptions).some(option => String(item.id) === option.value));
    if (selected.length) {
      if (!individual && !initial) individual = {role: role.value, objects: selectedObjects().map(option => option.value), additional: selectedAdditional().map(option => option.value)};
      role.value = String(selected.slice().sort((left, right) => left.id - right.id)[0].role);
      const ids = [...new Set(selected.flatMap(item => item.objects.map(String)))];
      for (const option of objects.options) option.selected = ids.includes(option.value);
      const additionalIds = [...new Set(selected.flatMap(item => (item.production_additional_objects || []).map(String)))];
      if (additionalObjects) for (const option of additionalObjects.options) option.selected = additionalIds.includes(option.value);
    } else if (individual) {
      role.value = individual.role;
      for (const option of objects.options) option.selected = individual.objects.includes(option.value);
      if (additionalObjects) for (const option of additionalObjects.options) option.selected = individual.additional.includes(option.value);
      individual = null;
    }
    role.disabled = Boolean(selected.length); objects.disabled = Boolean(selected.length); if (additionalObjects) additionalObjects.disabled = Boolean(selected.length);
    const note = form.querySelector('[data-inheritance-note]'); if (note) note.hidden = !selected.length;
    for (const field of [role, objects, additionalObjects].filter(Boolean)) field.dispatchEvent(new Event('change', {bubbles: true}));
    explain();
  }
  group.addEventListener('change', () => changed());
  role.addEventListener('change', explain); objects.addEventListener('change', explain);
  additionalObjects?.addEventListener('change', explain);
  changed(true);
})();
