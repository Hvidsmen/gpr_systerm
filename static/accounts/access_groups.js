(() => {
  const dialog = document.querySelector('[data-group-editor]');
  if (!dialog) return;
  document.querySelector('[data-open-group-editor]').addEventListener('click', () => {
    if (dialog.dataset.open === '1') {
      location.assign(location.pathname.split(/\d+\/$/)[0] + '?create=1');
      return;
    }
    dialog.showModal();
  });
  if (dialog.dataset.open === '1') dialog.showModal();
  dialog.addEventListener('cancel', () => {
    if (dialog.dataset.open === '1') location.assign(dialog.querySelector('header a').href);
  });
  const members = dialog.querySelector('[name=members]');
  const summary = dialog.querySelector('[data-group-member-summary]');
  function update() {
    summary.textContent = 'Участников группы после сохранения — ' + members.selectedOptions.length + '.';
  }
  members.addEventListener('change', update);
  update();

  const role = dialog.querySelector('[name=role]');
  const camps = dialog.querySelector('[name=assigned_camps]');
  const objects = dialog.querySelector('[name=assigned_objects]');
  const additional = dialog.querySelector('[name=production_additional_objects]');
  const hint = dialog.querySelector('[data-group-scope-hint]');
  const defaultHint = hint.textContent;
  function scope() {
    const commandant = role.value === role.dataset.commandantRole;
    camps.closest('.admin-field').hidden = !commandant;
    objects.closest('.admin-field').hidden = commandant;
    additional.closest('.admin-field').hidden = commandant;
    if (commandant) {
      hint.textContent = 'Для коменданта выберите местонахождения.';
    } else if (role.value === role.dataset.plannerRole || role.value === role.dataset.mechanizationDispatcherRole) {
      const empty = !objects.selectedOptions.length && !additional.selectedOptions.length;
      const access = empty ? 'Доступны все объекты компании в пределах роли.' : 'Область доступа ограничена выбранными объектами.';
      hint.textContent = role.value === role.dataset.plannerRole
        ? access + ' Для ввода факта планировщику нужна также роль «Наблюдатель».'
        : access;
    } else {
      hint.textContent = defaultHint;
    }
  }
  for (const field of [role, objects, additional]) field.addEventListener('change', scope);
  scope();
})();
