(() => {
  'use strict';

  const MIN_SCALE = 0.25;
  const MAX_SCALE = 3;
  const clamp = (value, minimum, maximum) => Math.min(maximum, Math.max(minimum, value));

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

    if (svg.dataset.graphEditable === '1') {
      svg.querySelectorAll('.approval-graph-node').forEach((node) => {
        let drag = null;
        const point = (event) => {
          const value = svg.createSVGPoint();
          value.x = event.clientX;
          value.y = event.clientY;
          return value.matrixTransform(svg.getScreenCTM().inverse());
        };
        node.addEventListener('pointerdown', (event) => {
          if (event.button !== 0) return;
          event.preventDefault();
          event.stopPropagation();
          const origin = point(event);
          const match = node.getAttribute('transform').match(/[-\d.]+/g);
          drag = {origin, x: Number(match?.[0] || 0), y: Number(match?.[1] || 0), moved: false};
          node.setPointerCapture(event.pointerId);
        });
        node.addEventListener('pointermove', (event) => {
          if (!drag) return;
          const current = point(event);
          const x = Math.round(drag.x + current.x - drag.origin.x);
          const y = Math.round(drag.y + current.y - drag.origin.y);
          drag.moved = drag.moved || Math.abs(current.x - drag.origin.x) + Math.abs(current.y - drag.origin.y) > 4;
          node.setAttribute('transform', `translate(${x} ${y})`);
          drag.current = {x, y};
        });
        node.addEventListener('pointerup', () => {
          const href = node.closest('a')?.getAttribute('href');
          const editor = href ? document.querySelector(href) : null;
          const moved = drag?.moved;
          if (moved && editor) {
            const form = editor.querySelector('input[value="save_graph_node"]')?.form;
            if (form) {
              form.elements.x.value = drag.current.x;
              form.elements.y.value = drag.current.y;
              form.requestSubmit();
            }
          } else if (editor) {
            editor.scrollIntoView({behavior: 'smooth', block: 'center'});
          }
          drag = null;
        });
      });
    }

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
