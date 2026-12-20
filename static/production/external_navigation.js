// Works and reports are panels on one page. Contractor quantities use their
// own revision-checked forms. Only visit a new page after a successful save.
(() => {
  'use strict';
  const nav = document.querySelector('[data-external-steps]');
  if (!nav) return;
  const tabs = [...nav.children];
  const works = nav.closest('[data-production-form]');
  const resources = document.querySelector('[data-external-resource]');
  const save = resources?.querySelector('[name="next_step"]');
  const previous = document.querySelector('[data-external-previous]');
  const next = document.querySelector('[data-external-next]');
  function updateActions() {
    const index = tabs.findIndex(tab => tab.getAttribute('aria-current') === 'step');
    const before = tabs[index - 1], after = tabs[index + 1];
    if (previous) {
      previous.hidden = !before;
      previous.onclick = () => before?.click();
    }
    if (next) {
      next.hidden = !after;
      next.textContent = after ? 'Далее → ' + after.dataset.label : '';
      next.onclick = () => after?.click();
    }
  }
  works?.addEventListener('production-step-change', updateActions);
  updateActions();

  function changed() {
    if (resources.hasAttribute('data-rejected')) return true;
    if (!save) return false;
    // An empty extra row should not turn a confirmed day back into a draft.
    return [...resources.querySelectorAll('fieldset input:not([type=hidden]), fieldset select, textarea')]
      .some(field => {
        if (field.tagName === 'SELECT') {
          const original = field.querySelector('option[selected]') || field.options[0];
          return field.value !== original.value;
        }
        return field.validity.badInput || field.value !== field.defaultValue;
      });
  }
  if (resources) {
    window.addEventListener('beforeunload', event => {
      if (!resources.hasAttribute('aria-busy') && changed()) {
        event.preventDefault();
        event.returnValue = '';
      }
    });
  }
  nav.addEventListener('click', async event => {
    const link = event.target.closest('a[data-target-step]');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    if (resources) {
      if (resources.hasAttribute('aria-busy') || link.getAttribute('aria-current') === 'step') {
        event.preventDefault();
      } else if (save && changed()) {
        event.preventDefault();
        save.value = link.dataset.targetStep;
        resources.requestSubmit(save);
      }
    } else if (window.productionAutoSave?.pending) {
      event.preventDefault();
      const saved = await window.productionAutoSave.flush();
      if (saved && !window.productionAutoSave.pending) location.assign(link.href);
    }
  });
})();
