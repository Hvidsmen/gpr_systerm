/* Range selection is confined to the report. Native copying elsewhere stays intact. */
(() => {
  const table = document.querySelector('#pivot-result[data-sheet-grid]');
  const viewport = table?.closest('.matrix-scroll');
  const body = table?.tBodies[0];
  if (!viewport || !body) return;

  const copyButton = document.querySelector('[data-sheet-copy]');
  const status = document.querySelector('[data-sheet-status]');
  const hint = status?.textContent || '';
  const format = new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 6});
  let anchor, active, drag, scrollFrame;
  let highlighted = new Set();
  const focusTarget = table.hasAttribute('tabindex') ? table : viewport;
  if (!focusTarget.hasAttribute('tabindex')) focusTarget.tabIndex = 0;

  function numeric(cell) {
    const raw = cell.dataset.value?.trim().replace(',', '.');
    return raw && /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(raw) && Number.isFinite(Number(raw))
      ? raw : null;
  }

  function cellText(cell) {
    if (cell.hasAttribute('data-value')) {
      const value = numeric(cell);
      return value === null ? '' : value.replace('.', ',') + (cell.dataset.unit === '%' ? '%' : '');
    }
    const toggle = cell.querySelector('[data-pivot-node]');
    const text = toggle ? cell.innerText.replace(toggle.innerText, '') : cell.innerText;
    const label = text
      .replace(/[\u0000-\u001f\u007f\u2028\u2029]/g, ' ').trim();
    // Text from the catalogue must not become a spreadsheet formula or another TSV cell.
    return /^[\s\u200b-\u200f\ufeff]*[=+@\-＝＋＠－]/u.test(label) ? "'" + label : label;
  }

  function headers() {
    // Reserve blank positions for merged cells so the next header lines up with its data.
    const rows = Array.from(table.tHead?.rows || []);
    const result = rows.map(() => []);
    rows.forEach((row, i) => {
      let col = 0;
      for (const cell of row.cells) {
        while (result[i][col] !== undefined) col++;
        const end = Math.min(rows.length, i + (cell.rowSpan || rows.length));
        for (let j = i; j < end; j++) {
          for (let k = col; k < col + cell.colSpan; k++) result[j][k] = '';
        }
        result[i][col] = cellText(cell);
        col += cell.colSpan;
      }
    });
    return result;
  }

  function rangeRows() {
    const start = Math.min(anchor.parentElement.sectionRowIndex, active.parentElement.sectionRowIndex);
    const end = Math.max(anchor.parentElement.sectionRowIndex, active.parentElement.sectionRowIndex);
    const left = Math.min(anchor.cellIndex, active.cellIndex);
    const right = Math.max(anchor.cellIndex, active.cellIndex);
    const result = [];
    for (let i = start; i <= end; i++) {
      const row = body.rows[i];
      if (!row.hidden) result.push(Array.prototype.slice.call(row.cells, left, right + 1));
    }
    return result;
  }

  function clipboardText() {
    const rows = active ? rangeRows() : Array.from(body.rows).filter(row => !row.hidden).map(row => row.cells);
    if (!rows.length) return '';
    const data = rows.map(row => Array.from(row, cellText));
    return (active ? data : headers().concat(data)).map(row => row.join('\t')).join('\n');
  }

  function say(message) {
    if (status) status.textContent = message;
  }

  function clear() {
    for (const cell of highlighted) cell.classList.remove('is-sheet-selected', 'is-sheet-active');
    highlighted.clear();
    active = anchor = drag = null;
    say(hint);
  }

  function select(cell, extend) {
    if (!cell || (cell === active && (extend || cell === anchor))) return;
    if (!extend || !anchor) anchor = cell;
    active?.classList.remove('is-sheet-active');
    active = cell;
    active.classList.add('is-sheet-active');
    const next = new Set();
    const sums = new Map();
    let count = 0;
    for (const row of rangeRows()) {
      for (const current of row) {
        next.add(current);
        if (!highlighted.delete(current)) current.classList.add('is-sheet-selected');
        const value = numeric(current);
        if (value === null) continue;
        count++;
        const unit = current.dataset.unit || '';
        sums.set(unit, (sums.get(unit) || 0) + Number(value));
      }
    }
    for (const old of highlighted) old.classList.remove('is-sheet-selected');
    highlighted = next;
    const totals = Array.from(sums, ([unit, sum]) => (format.format(sum) + ' ' + unit).trim());
    say('Выделено ячеек ' + next.size + ' · Чисел ' + count + (count ? ' · Сумма ' + totals.join(' / ') : ''));
  }

  // Never include rows hidden by a new search or a collapsed branch in an old range.
  new MutationObserver(() => { if (active) clear(); })
    .observe(body, {attributes: true, attributeFilter: ['hidden'], subtree: true});

  body.addEventListener('pointerdown', event => {
    if (event.button !== 0 || !event.isPrimary || event.pointerType === 'touch' ||
        event.target.closest('button, a, input, select, textarea, [contenteditable]')) return;
    const cell = event.target.closest('td, th');
    if (!cell) return;
    event.preventDefault();
    window.getSelection()?.removeAllRanges();
    focusTarget.focus({preventScroll: true});
    select(cell, event.shiftKey);
    drag = event.pointerId;
    viewport.setPointerCapture(drag);
  });
  // Extend the range past the currently visible columns/rows when dragging outside.
  function extendTo(x, y) {
    if (drag == null) return;
    const box = viewport.getBoundingClientRect();
    const right = box.left + viewport.clientWidth;
    const bottom = box.top + viewport.clientHeight;
    const top = box.top + (table.tHead?.offsetHeight || 0);
    const beforeX = viewport.scrollLeft, beforeY = viewport.scrollTop;
    if (x > right || x < box.left) viewport.scrollLeft += x > right ? 24 : -24;
    if (y > bottom || y < top) viewport.scrollTop += y > bottom ? 14 : -14;
    const cell = document.elementFromPoint(
      Math.max(box.left + 2, Math.min(x, right - 2)),
      Math.max(top + 2, Math.min(y, bottom - 2))
    )?.closest('td, th');
    if (cell && body.contains(cell)) select(cell, true);
    if (beforeX !== viewport.scrollLeft || beforeY !== viewport.scrollTop) {
      scrollFrame = requestAnimationFrame(() => extendTo(x, y));
    }
  }
  viewport.addEventListener('pointermove', event => {
    if (drag !== event.pointerId) return;
    cancelAnimationFrame(scrollFrame);
    extendTo(event.clientX, event.clientY);
  });
  viewport.addEventListener('lostpointercapture', () => {
    cancelAnimationFrame(scrollFrame);
    drag = null;
  });

  function reveal(cell) {
    const box = viewport.getBoundingClientRect();
    const rect = cell.getBoundingClientRect();
    const top = box.top + (table.tHead?.offsetHeight || 0);
    const first = cell.parentElement.cells[0];
    const left = first !== cell && getComputedStyle(first).position === 'sticky'
      ? first.getBoundingClientRect().right : box.left;
    if (rect.top < top) viewport.scrollTop -= top - rect.top;
    else if (rect.bottom > box.top + viewport.clientHeight) viewport.scrollTop += rect.bottom - box.top - viewport.clientHeight;
    if (rect.left < left) viewport.scrollLeft -= left - rect.left;
    else if (rect.right > box.left + viewport.clientWidth) viewport.scrollLeft += rect.right - box.left - viewport.clientWidth;
  }

  viewport.addEventListener('keydown', event => {
    if (event.target !== focusTarget || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === 'Escape') { clear(); return; }
    if (!['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(event.key)) return;
    event.preventDefault();
    let row = active?.parentElement || body.querySelector('tr:not([hidden])');
    if (!row) return;
    let col = active?.cellIndex || 0;
    if (active && (event.key === 'ArrowUp' || event.key === 'ArrowDown')) {
      const direction = event.key === 'ArrowUp' ? 'previousElementSibling' : 'nextElementSibling';
      let next = row[direction];
      while (next?.hidden) next = next[direction];
      if (next) row = next;
    } else if (active) {
      col += event.key === 'ArrowLeft' ? -1 : 1;
    }
    const cell = row.cells[Math.max(0, Math.min(row.cells.length - 1, col))];
    select(cell, event.shiftKey);
    reveal(cell);
  });

  // Keyboard copy uses the browser's native event, including on HTTP intranets.
  viewport.addEventListener('copy', event => {
    if (!active || event.target !== focusTarget || !window.getSelection()?.isCollapsed || !event.clipboardData) return;
    event.clipboardData.setData('text/plain', clipboardText());
    event.preventDefault();
  });

  // The portal is also used on HTTP, where the modern clipboard API may be absent.
  function legacyCopy(text) {
    const previous = document.activeElement;
    const field = document.createElement('textarea');
    field.value = text;
    field.style.cssText = 'position:fixed;left:-10000px;top:0';
    document.body.append(field);
    try {
      field.select();
      return document.execCommand('copy');
    } finally {
      field.remove();
      previous?.focus({preventScroll: true});
    }
  }

  copyButton?.addEventListener('click', async () => {
    const text = clipboardText();
    if (!active && !text) { say('Нет видимых строк для копирования.'); return; }
    try {
      if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
      else if (!legacyCopy(text)) throw new Error();
      say(active ? 'Выделенный диапазон скопирован.' : 'Таблица с заголовками скопирована.');
    } catch {
      say('Не удалось скопировать. Проверьте разрешение на доступ к буферу обмена.');
    }
  });
})();
