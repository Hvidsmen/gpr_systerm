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

  for (const table of document.querySelectorAll('.suzun-grid')) {
    if (!table.querySelector('[data-resource-total]')) continue;
    const updateTotals = () => {
      const groups = new Map();
      for (const row of table.tBodies[0].rows) {
        const target = row.querySelector('select').value;
        const skip = row.querySelector('[name^="skip_"]').checked;
        for (const output of row.querySelectorAll('[data-resource-total]')) {
          output.textContent = '';
          if (skip || !target) continue;
          const cell = output.closest('td');
          const value = Number(cell.querySelector('input').value.replace(/\s/g, '').replace(',', '.'));
          if (!Number.isInteger(value) || value <= 0) continue;
          const key = cell.cellIndex + ':' + target;
          if (!groups.has(key)) groups.set(key, {sum: 0, outputs: []});
          const group = groups.get(key);
          group.sum += value;
          group.outputs.push(output);
        }
      }
      for (const {sum, outputs} of groups.values()) {
        if (outputs.length > 1) {
          for (const output of outputs) output.textContent = 'Итого ' + sum;
        }
      }
    };
    table.addEventListener('input', updateTotals);
    table.addEventListener('change', updateTotals);
    updateTotals();
  }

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

(() => {
  const panel = document.querySelector('[data-reconcile]');
  if (!panel) return;
  const form = panel.closest('form');
  const invalidate = event => {
    if (!event.target.matches('[name^="month_"],[name^="map_"],[name^="amount_"],[name^="skip_"],[name^="confirm_"],[name="import_mode"]')) return;
    panel.hidden = true;
    form.querySelector('[data-recheck]').hidden = false;
    form.querySelector('button[value="apply"]').disabled = true;
    panel.querySelector('[name="replace_signature"]')?.remove();
  };
  form.addEventListener('change', invalidate);
  form.addEventListener('input', invalidate);
})();
