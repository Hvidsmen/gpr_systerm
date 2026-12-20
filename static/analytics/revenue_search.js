// Local searches share the same controls but keep independent tree state.
window.GprTreeSearch = (kind, filter, scope = document) => {
  const field = scope.querySelector(`[data-${kind}-search]`);
  if (!field) return;
  const clear = scope.querySelector(`[data-${kind}-search-clear]`);
  const status = scope.querySelector(`[data-${kind}-search-status]`);
  const param = 'find_' + (scope.dataset?.resourceKind || kind);
  const normalize = text => text.toLowerCase().replace(/ё/g, 'е').replace(/[‐‑–—]/g, '-');
  const initial = new URL(location.href).searchParams.get(param);
  if (initial) field.value = initial.slice(0, field.maxLength);

  function apply() {
    const terms = normalize(field.value).trim().split(/\s+/).filter(Boolean);
    const count = filter(terms.length ? text => {
      const path = normalize(text);
      return terms.every(term => path.includes(term));
    } : null);
    clear.hidden = !field.value;
    status.classList.toggle('is-empty', !!terms.length && !count);
    status.textContent = !terms.length ? '' : (count ? 'Найдено позиций — ' + count + '.' : 'Ничего не найдено.') +
      ' Поиск не меняет итоги и выгрузку Excel.';
  }
  function update() {
    apply();
    // Work layouts navigate to another server-rendered tree. Carry both
    // searches across those links without changing the report or Excel URLs.
    const updateUrl = url => {
      if (field.value.trim()) url.searchParams.set(param, field.value);
      else url.searchParams.delete(param);
      return url;
    };
    document.querySelectorAll('a[data-layout]').forEach(link => {
      link.href = updateUrl(new URL(link.href));
    });
    const next = updateUrl(new URL(location.href));
    if (next.href !== location.href) history.replaceState(history.state, '', next);
  }
  function reset() {
    field.value = '';
    update();
    field.focus({preventScroll:true});
  }
  field.addEventListener('input', update);
  field.addEventListener('keydown', event => {
    if (event.key === 'Escape' && field.value) {
      event.preventDefault();
      reset();
    }
  });
  clear.addEventListener('click', reset);
  if (field.value) update();
  return apply;
};
