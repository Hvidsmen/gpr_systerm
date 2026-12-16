(() => {
  for (const header of document.querySelectorAll('[data-month-field]')) {
    const field = document.getElementById('id_' + header.dataset.monthField);
    if (!field) continue;
    const update = () => {
      const [year, month] = field.value.split('-');
      header.textContent = month ? month + '.' + year : 'Укажите дату';
    };
    field.addEventListener('input', update);
    update();
  }
})();
