(() => {
  for (const note of document.querySelectorAll('[data-remembered-match]')) {
    const select = note.closest('td').querySelector('select');
    const initial = select.value;
    select.addEventListener('change', () => { note.hidden = select.value !== initial; });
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
