(() => {
  document.addEventListener('prepare-select-options', event => {
    const {optionsTemplate, place, unit} = event.target.dataset;
    if (optionsTemplate !== 'work-directory') return;
    const countUnit = Boolean(event.target.closest('td').querySelector('[data-set-confirm]'));
    const groups = Array.from({length: 10}, () => []);
    for (const option of event.detail.querySelectorAll('option[data-unit]')) {
      const linked = Boolean(option.dataset.place);
      const manual = countUnit && option.dataset.countSymbol && option.dataset.unit !== unit;
      const compatible = (option.dataset.unit === unit || manual) && (!place || linked);
      const same = place && place === option.dataset.place;
      option.disabled = !compatible;
      if (compatible && manual) {
        option.dataset.objectLabel = option.textContent + ' — проверьте объёмы, в Excel «' + unit + '»';
      } else if (!compatible) {
        const reason = place && !linked
          ? 'Нет связи с комплексным объектом'
          : 'Единица не совпадает с Excel («' + unit + '»)';
        option.dataset.objectLabel = option.textContent + ' — ' + reason;
      }
      const rank = compatible
        ? (same ? 0 : 4) + (manual ? 2 : 0) + (option.dataset.item === '1' ? 0 : 1)
        : linked ? 8 : 9;
      groups[rank].push(option);
    }
    for (const group of groups) {
      for (const option of group) event.detail.append(option);
    }
  });

  document.addEventListener('change', event => {
    const select = event.target;
    if (!select.matches('select[data-unit][data-place]')) return;
    const label = select.closest('td').querySelector('[data-set-confirm]');
    if (!label) return;
    const target = select.selectedOptions[0]?.dataset;
    label.hidden = !target?.countSymbol || target.unit === select.dataset.unit;
    label.querySelector('[data-target-unit]').textContent = target?.countSymbol || '';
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
