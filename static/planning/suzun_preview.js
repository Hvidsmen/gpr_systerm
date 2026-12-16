(() => {
  document.addEventListener('prepare-select-options', event => {
    const {optionsTemplate, place, unit} = event.target.dataset;
    if (optionsTemplate !== 'work-directory') return;
    const groups = [[], [], [], [], [], []];
    for (const option of event.detail.querySelectorAll('option[data-unit]')) {
      const linked = Boolean(option.dataset.place);
      const manual = unit === 'шт' && option.dataset.unit === 'компл';
      const compatible = (option.dataset.unit === unit || manual) && (!place || linked);
      const same = place && place === option.dataset.place;
      option.disabled = !compatible;
      if (compatible && manual) {
        option.dataset.objectLabel = option.textContent + ' — проверьте количество комплектов';
      } else if (!compatible) {
        const reason = place && !linked
          ? 'Нет связи с комплексным объектом'
          : 'Единица не совпадает с Excel («' + unit + '»)';
        option.dataset.objectLabel = option.textContent + ' — ' + reason;
      }
      const rank = compatible ? (same ? 0 : 2) + (option.dataset.item === '1' ? 0 : 1) : linked ? 4 : 5;
      groups[rank].push(option);
    }
    for (const group of groups) {
      for (const option of group) event.detail.append(option);
    }
  });

  document.addEventListener('change', event => {
    const select = event.target;
    if (!select.matches('select[data-unit="шт"]')) return;
    const label = select.closest('td').querySelector('[data-set-confirm]');
    if (!label) return;
    label.hidden = select.selectedOptions[0]?.dataset.unit !== 'компл';
    const checkbox = label.querySelector('input');
    checkbox.checked = false;
    checkbox.value = select.value;
  });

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
