(() => {
  'use strict';
  const form = document.getElementById('pivot-form');
  const kind = form?.elements.plan_type;
  const version = form?.elements.plan_version;
  const periods = JSON.parse(document.getElementById('pivot-source-periods')?.textContent || '{}');
  kind?.addEventListener('change', () => {
    version.value = '';
    form.requestSubmit();
  });
  version?.addEventListener('change', () => {
    const period = periods[version.value];
    if (period) {
      form.elements.start.value = period.start;
      form.elements.end.value = period.end;
    }
  });

  // Keep the scope on redirect without storing it in this user's layout preset.
  const save = document.getElementById('pivot-save');
  save?.addEventListener('submit', () => {
    save.querySelectorAll('[data-source-copy]').forEach(element => element.remove());
    const data = new FormData(form);
    const selection = ['plan_type', 'plan_version', 'start', 'end', 'project', 'objects',
      'current_sheet', 'sheet_layouts', 'works_q'];
    for (const name of selection) {
      for (const value of data.getAll(name)) {
        const input = document.createElement('input');
        input.type = 'hidden';
        input.name = name;
        input.value = value;
        input.dataset.sourceCopy = '';
        save.append(input);
      }
    }
  });

  const table = document.getElementById('pivot-result');
  const viewport = table?.closest('.matrix-scroll');
  const top = document.querySelector('.pivot-top-scroll');
  if (!table || !viewport || !top) return;

  for (const [source, target] of [[top, viewport], [viewport, top]]) {
    source.addEventListener('scroll', () => {
      if (target.scrollLeft !== source.scrollLeft) target.scrollLeft = source.scrollLeft;
    });
  }
  function resize() {
    top.firstElementChild.style.width = table.scrollWidth + 'px';
    top.hidden = table.scrollWidth <= viewport.clientWidth;
    let offset = 0;
    for (const row of table.tHead.rows) {
      for (const cell of row.cells) cell.style.top = offset + 'px';
      offset += row.getBoundingClientRect().height;
    }
  }
  const sizes = new ResizeObserver(resize);
  sizes.observe(viewport);
  sizes.observe(table.tHead);
  resize();
})();
