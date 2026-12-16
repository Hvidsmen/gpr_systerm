(() => {
  'use strict';

  const MIN_SCALE = 0.25;
  const MAX_SCALE = 3;
  const clamp = (value, minimum, maximum) => Math.min(maximum, Math.max(minimum, value));

  function stageEditor(dialog) {
    const form = dialog.querySelector('[data-stage-form]');
    if (!form) return () => dialog.close();

    const status = dialog.querySelector('[data-stage-status]');
    const discard = dialog.querySelector('[data-stage-discard]');
    const resume = dialog.querySelector('[data-stage-continue]');
    const snapshot = () => JSON.stringify([...new FormData(form)]);
    const initial = snapshot();
    const changed = () => initial !== snapshot();
    function show(message, asking = false) {
      status.textContent = message;
      discard.hidden = resume.hidden = !asking;
    }
    const update = () => show(changed() ? 'Есть несохранённые изменения этапа' : '');
    form.addEventListener('input', update);
    form.addEventListener('change', update);
    resume.addEventListener('click', update);
    discard.addEventListener('click', () => {
      form.reset();
      show('');
      dialog.close();
    });
    function close() {
      if (!changed()) return dialog.close();
      show('Сохранить изменения этапа перед закрытием?', true);
    }
    dialog.addEventListener('cancel', event => {
      event.preventDefault();
      close();
    });
    // Pool and transition actions reload the page independently.
    dialog.addEventListener('submit', event => {
      if (event.target !== form && changed()) {
        event.preventDefault();
        event.stopPropagation();
        show('Сначала сохраните изменения этапа или отмените их.', true);
      }
    }, true);
    return close;
  }

  async function downloadGraph(svg, box, filename) {
    // Export a detached copy so panning, zoom and keyboard focus stay intact.
    const copy = svg.cloneNode(true);
    const padding = 32;
    const width = Math.ceil(box.width) + 2 * padding;
    const height = Math.ceil(box.height) + 2 * padding;
    const scale = Math.min(2, 8192 / Math.max(width, height), Math.sqrt(16000000 / (width * height)));
    const canvas = document.createElement('canvas');
    canvas.width = Math.ceil(width * scale);
    canvas.height = Math.ceil(height * scale);
    copy.setAttribute('viewBox', [box.x - padding, box.y - padding, width, height].join(' '));
    copy.setAttribute('width', canvas.width);
    copy.setAttribute('height', canvas.height);
    copy.style.fontFamily = getComputedStyle(svg).fontFamily;
    copy.querySelectorAll('[vector-effect]').forEach(node => node.removeAttribute('vector-effect'));

    const xml = new XMLSerializer().serializeToString(copy);
    const source = URL.createObjectURL(new Blob([xml], {type: 'image/svg+xml;charset=utf-8'}));
    try {
      const image = new Image();
      image.src = source;
      await image.decode();
      const context = canvas.getContext('2d');
      context.fillStyle = '#fff';
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(image, 0, 0);
      const png = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
      if (!png) throw new Error('PNG export failed');
      const link = document.createElement('a');
      link.href = URL.createObjectURL(png);
      link.download = filename + '.png';
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    } finally {
      URL.revokeObjectURL(source);
    }
  }

  function initialise(shell) {
    const viewport = shell.querySelector('[data-graph-viewport]');
    const svg = viewport?.querySelector('svg');
    const content = svg?.querySelector('[data-graph-content]');
    const label = shell.querySelector('[data-graph-reset]');
    if (!viewport || !svg || !content || !label) return;

    const storageKey = `approval-graph:${shell.dataset.graphKey || 'route'}`;
    let scale = 1;
    let view = {x: 0, y: 0, width: 1200, height: 600};
    let pan = null;

    const size = () => ({
      width: Math.max(viewport.clientWidth, 320),
      height: Math.max(viewport.clientHeight, 320),
    });

    const bounds = () => {
      const box = content.getBBox();
      if (!Number.isFinite(box.x) || box.width <= 0 || box.height <= 0) {
        return {x: 0, y: 0, width: 900, height: 420};
      }
      return box;
    };

    const save = () => {
      try {
        sessionStorage.setItem(storageKey, JSON.stringify({
          scale,
          centerX: view.x + view.width / 2,
          centerY: view.y + view.height / 2,
        }));
      } catch (_) {
        // The graph remains fully usable when browser storage is unavailable.
      }
    };

    const render = (persist = true) => {
      svg.setAttribute('viewBox', `${view.x} ${view.y} ${view.width} ${view.height}`);
      label.textContent = `${Math.round(scale * 100)}%`;
      label.setAttribute('aria-label', `Текущий масштаб ${Math.round(scale * 100)}%. Сбросить до 100%`);
      if (persist) save();
    };

    const position = (nextScale, centerX, centerY, persist = true) => {
      const viewportSize = size();
      scale = clamp(nextScale, MIN_SCALE, MAX_SCALE);
      view.width = viewportSize.width / scale;
      view.height = viewportSize.height / scale;
      view.x = centerX - view.width / 2;
      view.y = centerY - view.height / 2;
      render(persist);
    };

    const fit = (persist = true) => {
      const box = bounds();
      const viewportSize = size();
      const padding = 90;
      const nextScale = clamp(Math.min(
        viewportSize.width / (box.width + padding * 2),
        viewportSize.height / (box.height + padding * 2),
      ), MIN_SCALE, MAX_SCALE);
      position(nextScale, box.x + box.width / 2, box.y + box.height / 2, persist);
    };

    const reset = (persist = true, readable = false) => {
      const box = bounds();
      const viewportSize = size();
      const fitScale = Math.min(
        viewportSize.width / (box.width + 120),
        viewportSize.height / (box.height + 120),
      );
      const nextScale = readable ? clamp(fitScale, 1, 1.25) : 1;
      const visibleWidth = viewportSize.width / nextScale;
      const visibleHeight = viewportSize.height / nextScale;
      const centerX = box.width + 120 <= visibleWidth
        ? box.x + box.width / 2
        : box.x - 60 + visibleWidth / 2;
      const centerY = box.height + 120 <= visibleHeight
        ? box.y + box.height / 2
        : box.y - 60 + visibleHeight / 2;
      position(nextScale, centerX, centerY, persist);
    };

    const zoomAt = (nextScale, clientX, clientY) => {
      const rect = svg.getBoundingClientRect();
      const factorX = rect.width ? clamp((clientX - rect.left) / rect.width, 0, 1) : .5;
      const factorY = rect.height ? clamp((clientY - rect.top) / rect.height, 0, 1) : .5;
      const worldX = view.x + factorX * view.width;
      const worldY = view.y + factorY * view.height;
      const viewportSize = size();
      scale = clamp(nextScale, MIN_SCALE, MAX_SCALE);
      const nextWidth = viewportSize.width / scale;
      const nextHeight = viewportSize.height / scale;
      view = {
        x: worldX - factorX * nextWidth,
        y: worldY - factorY * nextHeight,
        width: nextWidth,
        height: nextHeight,
      };
      render();
    };

    shell.querySelector('[data-graph-zoom-in]')?.addEventListener('click', () => {
      const rect = svg.getBoundingClientRect();
      zoomAt(scale * 1.2, rect.left + rect.width / 2, rect.top + rect.height / 2);
    });
    shell.querySelector('[data-graph-zoom-out]')?.addEventListener('click', () => {
      const rect = svg.getBoundingClientRect();
      zoomAt(scale / 1.2, rect.left + rect.width / 2, rect.top + rect.height / 2);
    });
    const download = shell.querySelector('[data-graph-download]');
    download?.addEventListener('click', async () => {
      download.disabled = true;
      const status = shell.querySelector('[data-graph-export-status]');
      status.textContent = 'Подготовка PNG…';
      try {
        await downloadGraph(svg, bounds(), download.dataset.graphDownload);
        status.textContent = '';
      } catch (error) {
        status.textContent = 'Не удалось сохранить граф. Повторите попытку.';
      } finally {
        download.disabled = false;
      }
    });
    shell.querySelector('[data-graph-fit]')?.addEventListener('click', () => fit());
    label.addEventListener('click', () => reset());

    viewport.addEventListener('wheel', (event) => {
      event.preventDefault();
      zoomAt(scale * (event.deltaY < 0 ? 1.12 : 1 / 1.12), event.clientX, event.clientY);
    }, {passive: false});

    viewport.addEventListener('pointerdown', (event) => {
      if (event.button !== 0 || event.target.closest('.approval-graph-node')) return;
      event.preventDefault();
      pan = {pointerId: event.pointerId, clientX: event.clientX, clientY: event.clientY, x: view.x, y: view.y};
      viewport.setPointerCapture(event.pointerId);
      viewport.classList.add('is-panning');
    });
    viewport.addEventListener('pointermove', (event) => {
      if (!pan || pan.pointerId !== event.pointerId) return;
      const rect = svg.getBoundingClientRect();
      view.x = pan.x - (event.clientX - pan.clientX) * view.width / Math.max(rect.width, 1);
      view.y = pan.y - (event.clientY - pan.clientY) * view.height / Math.max(rect.height, 1);
      render(false);
    });
    const finishPan = (event) => {
      if (!pan || pan.pointerId !== event.pointerId) return;
      pan = null;
      viewport.classList.remove('is-panning');
      save();
    };
    viewport.addEventListener('pointerup', finishPan);
    viewport.addEventListener('pointercancel', finishPan);

    const editors = shell.querySelectorAll('dialog.graph-editor');
    const openEditor = (id) => {
      const dialog = document.getElementById(id);
      if (!dialog || !shell.contains(dialog) || !dialog.matches('dialog.graph-editor') || dialog.open) return;
      if (location.hash === '#' + id) {
        const body = dialog.querySelector('.graph-editor-body');
        document.querySelectorAll('.portal-messages .alert').forEach(alert => body.prepend(alert));
      }
      dialog.showModal();
      dialog.scrollTop = 0;
    };
    editors.forEach(dialog => {
      const close = stageEditor(dialog);
      dialog.querySelector('[data-close-editor]').addEventListener('click', close);
      dialog.addEventListener('click', event => {
        if (event.target !== dialog) return;
        const r = dialog.getBoundingClientRect();
        if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) close();
      });
      dialog.addEventListener('close', () => {
        if (location.hash === '#' + dialog.id) history.replaceState(history.state, '', location.pathname + location.search);
        shell.querySelector('[data-open-editor="' + dialog.id + '"]')?.focus({preventScroll:true});
      });
    });
    shell.querySelectorAll('[data-open-editor]').forEach(node => {
      let moved = false;
      node.addEventListener('click', event => {
        if (!moved || event.detail === 0) openEditor(node.dataset.openEditor);
        moved = false;
      });
      if (!node.matches('.approval-graph-node')) return;
      node.addEventListener('keydown', event => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          openEditor(node.dataset.openEditor);
        }
      });
      if (svg.dataset.graphEditable !== '1') return;
      let drag = null;
      node.addEventListener('pointerdown', event => {
        if (event.button !== 0 || !event.isPrimary) return;
        event.preventDefault();
        moved = false;
        const {e: x, f: y} = node.transform.baseVal.consolidate().matrix;
        drag = {x, y, startX: event.clientX, startY: event.clientY, id: event.pointerId};
        node.setPointerCapture(event.pointerId);
      });
      node.addEventListener('pointermove', event => {
        if (drag?.id !== event.pointerId) return;
        const dx = event.clientX - drag.startX, dy = event.clientY - drag.startY;
        if (!moved && Math.hypot(dx, dy) < 5) return;
        moved = true;
        const matrix = svg.getScreenCTM();
        drag.left = Math.round(drag.x + dx / matrix.a);
        drag.top = Math.round(drag.y + dy / matrix.d);
        node.setAttribute('transform', `translate(${drag.left} ${drag.top})`);
      });
      node.addEventListener('pointercancel', () => {
        if (drag) node.setAttribute('transform', `translate(${drag.x} ${drag.y})`);
        drag = null;
      });
      node.addEventListener('pointerup', event => {
        if (drag?.id !== event.pointerId) return;
        if (moved) {
          const form = document.getElementById(node.dataset.openEditor).querySelector('[data-node-position]');
          form.elements.x.value = Number(form.elements.x.value) + drag.left - drag.x;
          form.elements.y.value = drag.top;
          form.elements.return_anchor.value = '';
          form.requestSubmit();
        }
        drag = null;
      });
    });
    if (editors.length && /^#graph-node-\d+$/.test(location.hash)) openEditor(location.hash.slice(1));

    requestAnimationFrame(() => {
      let restored = null;
      try {
        restored = JSON.parse(sessionStorage.getItem(storageKey));
      } catch (_) {
        restored = null;
      }
      if (restored && Number.isFinite(restored.scale) && Number.isFinite(restored.centerX) && Number.isFinite(restored.centerY)) {
        position(restored.scale, restored.centerX, restored.centerY, false);
      } else {
        reset(false, true);
      }
    });

    if ('ResizeObserver' in window) {
      let previousWidth = viewport.clientWidth;
      let previousHeight = viewport.clientHeight;
      new ResizeObserver(() => {
        if (viewport.clientWidth === previousWidth && viewport.clientHeight === previousHeight) return;
        previousWidth = viewport.clientWidth;
        previousHeight = viewport.clientHeight;
        position(scale, view.x + view.width / 2, view.y + view.height / 2, false);
      }).observe(viewport);
    }
  }

  document.querySelectorAll('[data-approval-graph]').forEach(initialise);
})();
