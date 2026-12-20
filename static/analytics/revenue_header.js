(() => {
  const table = document.querySelector('[data-revenue-sticky-header]');
  const head = table?.tHead;
  if (!head) return;
  const chart = table.closest('.revenue-work-block').querySelector('.revenue-sticky-chart');
  const navbar = document.querySelector('.navbar.fixed-top');

  // The horizontal scroller would trap position:sticky. Move the original
  // header vertically only, leaving column widths and horizontal scrolling native.
  let frame = 0;
  function update() {
    frame = 0;
    const bounds = table.getBoundingClientRect();
    const top = Math.max(0, navbar?.getBoundingClientRect().bottom || 0,
                         chart?.getBoundingClientRect().bottom || 0);
    const offset = Math.min(top - bounds.top, bounds.height - head.getBoundingClientRect().height);
    if (offset > 0) head.style.setProperty('--revenue-header-y', offset + 'px');
    else head.style.removeProperty('--revenue-header-y');
  }
  function schedule() {
    if (!frame) frame = requestAnimationFrame(update);
  }
  window.addEventListener('scroll', schedule, {passive: true});
  window.addEventListener('resize', schedule);
  const observer = new ResizeObserver(schedule);
  for (const node of [table, head, chart, navbar, table.closest('.revenue-dashboard')]) {
    if (node) observer.observe(node);
  }
  update();
})();
