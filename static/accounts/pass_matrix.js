(() => {
  const form = document.querySelector('[data-pass-matrix]');
  if (!form) return;
  const update = () => {
    form.elements.executors.disabled = form.elements.mode.value === 'all';
  };
  form.addEventListener('change', update);
  update();
})();
