(() => {
  const preview = document.querySelector('.suzun-preview');
  const replaceAll = preview?.querySelector('[data-full-replacement]');
  if (replaceAll) {
    const apply = preview.querySelector('button[value="apply"]');
    const confirmation = preview.querySelector('[data-zero-preview]');
    const partial = preview.querySelector('[name="replace"]');
    const syncMode = () => {
      if (replaceAll.name === 'replace_all') partial.disabled = replaceAll.checked;
    };
    syncMode();
    const invalidate = event => {
      if (!event.target.matches('[data-full-replacement], [name="replace"], [name^="map_"], [name^="skip_"], [name^="amount_"], [name^="confirm_set_"]')) return;
      syncMode();
      confirmation?.remove();
      apply.textContent = replaceAll.checked ? 'Проверить замену' : apply.dataset.defaultLabel;
    };
    preview.addEventListener('change', invalidate);
    preview.addEventListener('input', invalidate);
  }
  // suzun_preview.js updates the unit confirmation first on the same event.
  if (preview) document.addEventListener('change', event => {
    if (!event.target.matches('[name^="map_"], [name^="skip_"], [name^="confirm_set_"]')) return;
    const row = event.target.closest('.suzun-grid tbody tr');
    if (!row) return;
    const select = row.querySelector('select');
    const skip = row.querySelector('[name^="skip_"]');
    const confirm = row.querySelector('[data-set-confirm]');
    const note = row.querySelector('[data-remembered-match]');
    const error = row.querySelector('[data-selection-error]');
    if (note) note.hidden = skip.checked || select.value !== note.dataset.rememberedMatch;
    const needsConfirmation = confirm && !confirm.hidden && !confirm.querySelector('input').checked;
    error.hidden = skip.checked || (Boolean(select.value) && !needsConfirmation);
    if (!error.hidden) {
      error.textContent = !select.value ? error.dataset.selectionError
        : `Подтвердите объёмы в «${confirm.querySelector('[data-target-unit]').textContent}».`;
    }
    const otherErrors = row.querySelectorAll('[data-row-error]');
    for (const other of otherErrors) other.hidden = skip.checked;
    row.classList.toggle('table-warning', !error.hidden || (!skip.checked && otherErrors.length > 0));
    const issues = preview.querySelectorAll('tbody tr.table-warning');
    preview.querySelector('#first-issue')?.removeAttribute('id');
    if (issues.length) issues[0].id = 'first-issue';
    const link = preview.querySelector('[data-issues]');
    link.hidden = !issues.length;
    link.textContent = `Требуют проверки — ${issues.length}`;
    const status = preview.querySelector('[data-check-status]');
    status.hidden = Boolean(issues.length);
    status.textContent = 'Изменения будут проверены при загрузке';
  });
  for (const error of document.querySelectorAll('[data-selection-error]')) {
    const cell = error.closest('td');
    const select = cell.querySelector('select');
    const note = cell.querySelector('[data-remembered-match]');
    if (note) note.dataset.rememberedMatch = select.value;
    error.dataset.selectionError = (!select.value && error.textContent) || 'Выберите соответствие из списка';
  }
  for (const claim of document.querySelectorAll('input[data-workspace][data-day]')) {
    const {workspace, object, day} = claim.dataset;
    claim.value = sessionStorage.getItem(`production-session:${workspace}:${object}:${day}`) || '';
    claim.disabled = !claim.value;
  }
  const form = document.getElementById('sheet-upload');
  if (!form) return;
  const {file, sheet} = form.elements;
  const {start, end} = form.elements;
  if (start && end) {
    const validate = () => {
      end.setCustomValidity(start.value && end.value && end.value < start.value
        ? 'Конец периода не может быть раньше начала.' : '');
    };
    start.addEventListener('input', validate);
    end.addEventListener('input', validate);
    validate();
  }
  const button = form.querySelector('button[name="action"][value="preview"]');
  const error = form.querySelector('[role=alert]');
  let version = 0;
  async function loadSheets() {
    const current = ++version;
    error.hidden = true;
    button.disabled = sheet.disabled = true;
    sheet.replaceChildren(new Option(file.files.length ? 'Читаем список листов…' : 'Выберите файл', ''));
    if (!file.files.length) return;
    const body = new FormData(form);
    body.set('action', 'sheets');
    try {
      const response = await fetch(location.href, {method: 'POST', body});
      const data = await response.json();
      if (current !== version) return;
      if (!response.ok) throw new Error(data.error);
      sheet.replaceChildren(new Option('Выберите лист', ''));
      for (const {name, hidden} of data.sheets) {
        sheet.add(new Option(name + (hidden ? ' (скрытый)' : ''), name));
      }
      button.disabled = sheet.disabled = false;
    } catch (e) {
      if (current !== version) return;
      sheet.replaceChildren(new Option('Загрузка не удалась', ''));
      error.textContent = e instanceof SyntaxError ? 'Не удалось прочитать ответ сервера.' : e.message;
      error.hidden = false;
    }
  }
  file.addEventListener('change', loadSheets);
  if (file.files.length) loadSheets();
})();
