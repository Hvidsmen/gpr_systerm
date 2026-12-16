(() => {
  document.addEventListener('prepare-select-options', event => {
    const {optionsTemplate, place, unit} = event.target.dataset;
    if (optionsTemplate !== 'work-directory') return;
    const groups = [[], [], [], [], [], []];
    for (const option of event.detail.querySelectorAll('option[data-unit]')) {
      const linked = Boolean(option.dataset.place);
      const compatible = option.dataset.unit === unit && (!place || linked);
      const same = place && place === option.dataset.place;
      option.disabled = !compatible;
      if (!compatible) {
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
