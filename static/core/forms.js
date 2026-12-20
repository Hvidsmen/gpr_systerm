/* Searchable selects retain native form values, validation and change events. */
(() => {
  const normalize = text => String(text).toLocaleLowerCase('ru').normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/ё/g, 'е').trim();
  const matches = (text, query) => normalize(query).split(/\s+/).filter(Boolean).every(word => normalize(text).includes(word));
  if (typeof module !== 'undefined' && module.exports) module.exports = {normalize, matches};
  if (typeof document === 'undefined') return;
  const instances = new Set();
  let active = null, sequence = 0, queued = false;

  class SearchSelect {
    constructor(select) {
      this.select = select;
      this.remoteUrl = select.dataset.remoteSearchUrl || '';
      this.remotePage = 1;
      this.remotePages = 1;
      this.remoteTimer = null;
      this.remoteSequence = 0;
      this.compact = select.hasAttribute('data-compact-select') && !select.multiple;
      this.limit = 100;
      this.shell = document.createElement('div');
      this.shell.className = 'search-select-shell';
      this.button = document.createElement('button');
      this.button.type = 'button';
      this.button.className = 'search-select-button';
      this.button.setAttribute('role', 'combobox');
      this.button.setAttribute('aria-haspopup', 'listbox');
      this.button.setAttribute('aria-expanded', 'false');
      this.label = document.createElement('span');
      this.label.className = 'search-select-label';
      const arrow = document.createElement('span');
      arrow.className = 'search-select-chevron';
      arrow.setAttribute('aria-hidden', 'true');
      this.button.append(this.label, arrow);
      this.validation = document.createElement('div');
      this.validation.className = 'search-select-validation';
      this.validation.setAttribute('role', 'alert');
      this.validation.hidden = true;
      this.shell.append(this.button, this.validation);
      select.after(this.shell);
      select.classList.add('search-select-native');
      select.dataset.searchEnhanced = 'true';
      select.tabIndex = -1;
      this.popup = document.createElement('div');
      this.popup.className = 'search-select-popup';
      this.popup.classList.toggle('search-select-compact', this.compact);
      this.popup.hidden = true;
      this.search = document.createElement('input');
      this.search.type = 'search';
      this.search.autocomplete = 'off';
      this.search.placeholder = 'Поиск в списке…';
      this.search.className = 'search-select-search';
      this.search.hidden = this.compact;
      this.options = document.createElement('div');
      this.options.className = 'search-select-options';
      this.options.id = 'search-select-options-' + (++sequence);
      this.options.setAttribute('role', 'listbox');
      this.button.setAttribute('aria-controls', this.options.id);
      this.search.setAttribute('aria-controls', this.options.id);
      this.clear = document.createElement('button');
      this.clear.type = 'button';
      this.clear.className = 'search-select-clear';
      this.clear.textContent = 'Снять выбор';
      this.popup.append(this.search, this.options, this.clear);
      // Native modal dialogs live in the top layer; their dropdown must be a descendant.
      this.dialog = select.closest('dialog');
      (select.closest('dialog, .modal') || document.body).append(this.popup);
      this.onDialogClose = () => this.close();
      this.dialog?.addEventListener('close', this.onDialogClose);
      this.button.addEventListener('click', () => this.isOpen ? this.close() : this.open());
      this.button.addEventListener('keydown', event => {
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {event.preventDefault(); this.open();}
      });
      this.search.addEventListener('input', () => {
        this.limit = 100;
        if (this.remoteUrl) {
          clearTimeout(this.remoteTimer);
          this.remoteTimer = setTimeout(() => this.loadRemote(1), 250);
        } else this.render();
      });
      select.addEventListener('remote-search-refresh', () => {if (this.isOpen) this.loadRemote(1);});
      if (this.remoteUrl) {
        const form = select.form;
        const preserveSelection = new Set((select.dataset.remotePreserveSelectionFields || '').split(',').map(value => value.trim()).filter(Boolean));
        const contextFields = ['kind', 'project', 'camp', 'date', 'shift', 'building', 'position', 'positionName'].map(key => {
          const name = select.dataset['remote' + key[0].toUpperCase() + key.slice(1) + 'Field'];
          const field = name && form?.elements.namedItem(name);
          return field ? {key, field} : null;
        }).filter(Boolean);
        contextFields.forEach(({key, field}) => field.addEventListener('change', () => {
          const preserve = preserveSelection.has(key);
          if (!preserve && !select.disabled) [...select.options].forEach(option => {option.selected = false;});
          [...select.options].forEach(option => {if (option.value && (!preserve || !option.selected)) option.remove();});
          this.changed();
          if (this.isOpen) this.loadRemote(1);
        }));
      }
      this.popup.addEventListener('keydown', event => this.keydown(event));
      this.clear.addEventListener('click', () => {
        if (this.disabled()) return;
        [...select.options].forEach(option => option.selected = false);
        this.changed();
        this.search.focus();
      });
      select.addEventListener('change', () => this.sync());
      select.addEventListener('work-options-updated', () => this.sync());
      select.addEventListener('focus', () => this.button.focus());
      select.addEventListener('invalid', event => {
        event.preventDefault();
        this.shell.classList.add('search-select-invalid');
        this.validation.textContent = select.validationMessage;
        this.validation.hidden = false;
        this.button.focus();
      });
      this.observer = new MutationObserver(() => this.sync());
      this.observer.observe(select, {childList:true, subtree:true, characterData:true, attributes:true,
        attributeFilter:['disabled', 'required', 'multiple', 'selected', 'hidden', 'label', 'style', 'aria-invalid']});
      instances.add(this);
      this.sync();
    }
    disabled() {return this.select.matches(':disabled');}
    get isOpen() {return !this.popup.hidden;}
    sync(background = false) {
      if (!this.select.isConnected) {
        this.dialog?.removeEventListener('close', this.onDialogClose);
        this.close(); this.popup.remove(); this.shell.remove(); this.observer.disconnect(); instances.delete(this); return;
      }
      const selected = [...this.select.selectedOptions];
      const text = selected.map(option => option.dataset.objectPath || (!option.value && /^[-–—]+$/.test(option.textContent.trim()) ? 'Выберите значение' : option.textContent.trim()));
      const label = this.select.labels?.[0]?.textContent.trim() || this.select.getAttribute('aria-label') || 'Выбор значения';
      const placeholder = this.select.dataset.placeholder || (this.select.multiple ? 'Выберите значения' : 'Выберите значение');
      const value = this.select.multiple ? (text.length ? text.slice(0, 2).join(', ') + (text.length > 2 ? ` · ещё ${text.length - 2}` : '') : placeholder) : (text[0] || placeholder);
      if (this.label.textContent !== value) this.label.textContent = value;
      this.button.title = text.join(', ') || label;
      this.button.setAttribute('aria-label', label + ': ' + value);
      this.search.setAttribute('aria-label', 'Поиск: ' + label);
      this.options.setAttribute('aria-label', label);
      this.options.setAttribute('aria-multiselectable', String(this.select.multiple));
      this.button.setAttribute('aria-required', String(this.select.required));
      const disabled = this.disabled();
      if (this.button.disabled !== disabled) this.button.disabled = disabled;
      this.shell.hidden = this.select.hidden || this.select.style.display === 'none';
      this.clear.hidden = !this.select.multiple;
      const described = this.select.getAttribute('aria-describedby');
      if (described) this.button.setAttribute('aria-describedby', described);
      this.button.setAttribute('aria-invalid', this.select.getAttribute('aria-invalid') || String(!this.validation.hidden));
      if (this.button.disabled || this.shell.hidden) this.close();
      // Replacing a pressed button between pointerdown and click loses that
      // choice. Changes to this select still refresh it via its own observer.
      else if (this.isOpen && !(background && this.options.contains(document.activeElement))) this.render();
    }
    open() {
      this.sync();
      if (this.button.disabled || this.shell.hidden) return;
      if (active && active !== this) active.close();
      // Large import tables share a catalogue until a row is first opened.
      const source = this.select.dataset.optionsTemplate;
      if (source) {
        const template = document.getElementById(source);
        if (template instanceof HTMLTemplateElement) {
          const value = this.select.value;
          const options = template.content.cloneNode(true);
          this.select.dispatchEvent(new CustomEvent('prepare-select-options', {bubbles:true, detail:options}));
          this.select.replaceChildren(options);
          this.select.value = value;
          if (this.select.selectedIndex < 0) this.select.selectedIndex = 0;
          delete this.select.dataset.optionsTemplate;
        }
      }
      active = this;
      this.search.value = '';
      this.limit = 100;
      this.popup.hidden = false;
      this.button.setAttribute('aria-expanded', 'true');
      if (this.remoteUrl) {
        // Server-side options depend on context fields such as the selected
        // shift.  Never expose the broad choices rendered with the empty form
        // while the contextual request is still in flight.
        [...this.select.options].forEach(option => {if (!option.selected && option.value) option.remove();});
        this.options.replaceChildren();
        const loading = document.createElement('div'); loading.className = 'search-select-empty'; loading.textContent = 'Загрузка…';
        this.options.append(loading); this.position(); this.loadRemote(1);
      } else {this.render(); this.position();}
      const focus = this.compact ? (this.options.querySelector('[aria-selected="true"]:not(:disabled)') || this.options.querySelector('[role="option"]:not(:disabled)')) : this.search;
      focus?.focus({preventScroll:true});
    }
    close(returnFocus = false) {
      this.popup.hidden = true;
      this.button.setAttribute('aria-expanded', 'false');
      if (active === this) active = null;
      if (returnFocus) this.button.focus({preventScroll:true});
    }
    position() {
      if (!this.isOpen) return;
      const rect = this.button.getBoundingClientRect();
      if (!rect.width || !rect.height) {this.close(); return;}
      const width = Math.min(Math.max(rect.width, this.compact ? 140 : 280), window.innerWidth - 20);
      const below = window.innerHeight - rect.bottom - 16;
      const above = rect.top - 16;
      const upwards = below < 180 && above > below;
      const height = Math.min(360, Math.max(120, upwards ? above : below));
      this.popup.style.width = width + 'px';
      this.popup.style.maxHeight = height + 'px';
      this.popup.style.left = Math.max(10, Math.min(rect.left, window.innerWidth - width - 10)) + 'px';
      this.popup.style.top = upwards ? 'auto' : Math.max(10, rect.bottom + 5) + 'px';
      this.popup.style.bottom = upwards ? Math.max(10, window.innerHeight - rect.top + 5) + 'px' : 'auto';
    }
    changed() {
      this.shell.classList.remove('search-select-invalid');
      this.validation.hidden = true;
      this.select.dispatchEvent(new Event('input', {bubbles:true}));
      this.select.dispatchEvent(new Event('change', {bubbles:true}));
      this.sync();
    }
    async loadRemote(page) {
      const sequence = ++this.remoteSequence;
      const url = new URL(this.remoteUrl, window.location.href);
      url.searchParams.set('q', this.search.value.trim());
      url.searchParams.set('page', String(page));
      if (this.select.dataset.remoteIncludeArchived === 'true') url.searchParams.set('active', '0');
      if (this.select.dataset.remoteScope) url.searchParams.set('scope', this.select.dataset.remoteScope);
      const form = this.select.form;
      for (const key of ['kind', 'project', 'camp', 'date', 'shift', 'building', 'position', 'positionName']) {
        const fieldName = this.select.dataset['remote' + key[0].toUpperCase() + key.slice(1) + 'Field'];
        const field = fieldName && form?.elements.namedItem(fieldName);
        const values = field instanceof HTMLSelectElement && field.multiple
          ? [...field.selectedOptions].map(option => option.value).filter(Boolean)
          : field?.value ? [field.value] : [];
        values.forEach(value => url.searchParams.append(key.replace(/[A-Z]/g, letter => '_' + letter.toLowerCase()), value));
      }
      this.search.setAttribute('aria-busy', 'true');
      try {
        const response = await fetch(url, {headers:{'X-Requested-With':'XMLHttpRequest'}});
        if (!response.ok) throw new Error('search failed');
        const payload = await response.json();
        if (sequence !== this.remoteSequence) return;
        const selected = new Map([...this.select.selectedOptions].map(option => [String(option.value), option]));
        if (page === 1) [...this.select.options].forEach(option => {if (!option.selected && option.value) option.remove();});
        (payload.items || []).forEach(item => {
          const value = String(item.id);
          let option = [...this.select.options].find(row => String(row.value) === value);
          if (!option) {option = document.createElement('option'); option.value = value; this.select.append(option);}
          option.textContent = item.label || item.text;
          if (Object.hasOwn(item, 'staff_group')) option.dataset.employeeStaffGroup = item.staff_group || 'Без группы';
          if (Object.hasOwn(item, 'position_label')) option.dataset.employeePositionLabel = item.position_label || 'Должность не указана';
          if (Object.hasOwn(item, 'position')) option.dataset.employeePosition = item.position || '';
          if (Object.hasOwn(item, 'phone')) option.dataset.employeePhone = item.phone || '';
          if (Object.hasOwn(item, 'disabled')) option.disabled = Boolean(item.disabled);
          option.selected = selected.has(value);
        });
        this.remotePage = Number(payload.page || page);
        this.remotePages = Number(payload.pages || this.remotePage);
        this.select.dispatchEvent(new CustomEvent('remote-search-loaded', {bubbles:true}));
        this.render();
      } catch (error) {
        if (sequence === this.remoteSequence) {
          this.options.replaceChildren();
          const message = document.createElement('div'); message.className = 'search-select-empty';
          message.setAttribute('role', 'alert'); message.textContent = 'Не удалось загрузить список. Повторите поиск.';
          this.options.append(message);
        }
      } finally {
        if (sequence === this.remoteSequence) this.search.removeAttribute('aria-busy');
      }
    }
    render() {
      const focusedIndex = this.compact && this.options.contains(document.activeElement) ? document.activeElement.dataset.optionIndex : null;
      const all = [...this.select.options].filter(option => !option.hidden);
      let options = all.filter(option => matches((option.dataset.objectPath || option.textContent) + ' ' + (option.dataset.searchAliases || '') + ' ' + (option.parentElement.tagName === 'OPTGROUP' ? option.parentElement.label : ''), this.search.value));
      const ancestors = new Set(options.flatMap(option => JSON.parse(option.dataset.objectAncestors || '[]')).map(String));
      const matched = new Set(options);
      options = all.filter(option => matched.has(option) || ancestors.has(option.dataset.objectId));
      const siblings = new Map();
      options.filter(option => option.dataset.objectId).forEach(option => {
        const path = JSON.parse(option.dataset.objectAncestors || '[]'), parent = String(path.at(-1) || '');
        if (!siblings.has(parent)) siblings.set(parent,[]);
        siblings.get(parent).push(option.dataset.objectId);
      });
      this.options.replaceChildren();
      let previousGroup = null;
      options.slice(0, this.limit).forEach(option => {
        const group = option.parentElement.tagName === 'OPTGROUP' ? option.parentElement : null;
        if (group && group !== previousGroup) {
          const heading = document.createElement('div'); heading.className = 'search-select-group'; heading.textContent = group.label;
          heading.setAttribute('role', 'presentation'); this.options.append(heading);
        }
        previousGroup = group;
        const item = document.createElement('button');
        item.type = 'button'; item.className = 'search-select-option'; item.tabIndex = -1;
        item.setAttribute('role', 'option'); item.setAttribute('aria-selected', String(option.selected));
        if (this.compact) item.dataset.optionIndex = String(option.index);
        item.disabled = option.disabled || Boolean(group?.disabled);
        const mark = document.createElement('span'); mark.className = 'search-select-mark'; mark.textContent = option.selected ? '✓' : ''; mark.setAttribute('aria-hidden', 'true');
        const text = document.createElement('span'); text.textContent = option.dataset.objectLabel || (!option.value && /^[-–—]+$/.test(option.textContent.trim()) ? 'Не выбрано' : (option.textContent || 'Не выбрано'));
        if((this.select.hasAttribute('data-highlight-leaf')||this.select.closest('[data-production-form]')&&/-((project_work)|(work_item))$/.test(this.select.name))&&option.value){
          const parts=(option.textContent||'').split(' → ');if(parts.length>1){text.replaceChildren(document.createTextNode(parts.slice(0,-1).join(' → ')+' → '));const title=document.createElement('strong');title.textContent=parts.at(-1);text.append(title);}
        }
        item.append(mark);
        if (option.dataset.objectId) {
          item.classList.add('search-select-tree-node'); item.title = option.dataset.objectPath;
          const path = [...JSON.parse(option.dataset.objectAncestors || '[]').map(String),option.dataset.objectId];
          const guides = document.createElement('span');guides.className='search-select-tree-guides';guides.setAttribute('aria-hidden','true');
          for (let level=1;level<path.length;level++) {
            const guide=document.createElement('span');guide.className='search-select-tree-guide';
            if (level===path.length-1)guide.classList.add('tree-elbow');
            if (siblings.get(path[level-1])?.at(-1)===path[level])guide.classList.add('tree-last');
            guides.append(guide);
          }
          item.append(guides);
          if (siblings.has(option.dataset.objectId))item.classList.add('tree-parent');
          if (option.dataset.objectContext)item.classList.add('tree-context');
        }
        item.append(text);
        item.addEventListener('click', () => {
          if (this.disabled() || item.disabled) return;
          if (this.select.multiple) option.selected = !option.selected;
          else this.select.selectedIndex = option.index;
          this.changed();
          if (this.select.multiple) this.search.focus({preventScroll:true});
          else this.close(true);
        });
        this.options.append(item);
      });
      if (!options.length) {
        const empty = document.createElement('div'); empty.className = 'search-select-empty'; empty.setAttribute('role', 'status'); empty.textContent = 'Ничего не найдено'; this.options.append(empty);
      } else if (options.length > this.limit) {
        const more = document.createElement('button'); more.type = 'button'; more.className = 'search-select-more';
        more.textContent = `Показать ещё · найдено ${options.length}`;
        more.addEventListener('click', () => {this.limit += 100; this.render();}); this.options.append(more);
      }
      if (this.remoteUrl && this.remotePage < this.remotePages) {
        const more = document.createElement('button'); more.type = 'button'; more.className = 'search-select-more';
        more.textContent = 'Показать ещё 50';
        more.addEventListener('click', () => this.loadRemote(this.remotePage + 1));
        this.options.append(more);
      }
      this.position();
      if (focusedIndex != null) this.options.querySelector(`[data-option-index="${focusedIndex}"]:not(:disabled)`)?.focus({preventScroll:true});
    }
    keydown(event) {
      if (event.key === 'Tab') {this.close(true); return;}
      if (event.key === 'Escape') {event.preventDefault(); this.close(true); return;}
      const items = [...this.options.querySelectorAll('[role="option"]:not(:disabled)')];
      const index = items.indexOf(document.activeElement);
      if (event.key === 'ArrowDown') {event.preventDefault(); items[Math.min(index + 1, items.length - 1)]?.focus();}
      else if (event.key === 'ArrowUp') {event.preventDefault(); index <= 0 ? (this.compact ? items[0] : this.search)?.focus() : items[index - 1].focus();}
      else if (event.key === 'Enter' && event.target === this.search) {event.preventDefault(); items[0]?.click();}
      else if (event.target !== this.search && event.key === 'Home') {event.preventDefault(); items[0]?.focus();}
      else if (event.target !== this.search && event.key === 'End') {event.preventDefault(); items.at(-1)?.focus();}
    }
  }

  function styleControls(root) {
    root.querySelectorAll('input:not([type="hidden"]), textarea').forEach(input => {
      if (input.closest('.search-select-popup')) return;
      const check = ['checkbox', 'radio'].includes(input.type);
      input.classList.add(check ? 'form-check-input' : 'form-control');
    });
    root.querySelectorAll('form button:not([class])').forEach(button => button.classList.add('btn', 'btn-primary'));
    root.querySelectorAll('select:not([data-search-enhanced]):not([data-native-select])').forEach(select => {if(!select.closest('[data-plan-native]'))new SearchSelect(select);});
    root.querySelectorAll('.app-form-fields').forEach(fields => {
      const form = fields.closest('form');
      if (form?.parentElement.classList.contains('main-content') && !form.classList.contains('card')) form.classList.add('app-form-card');
    });
  }
  function syncAll() {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {queued = false; instances.forEach(instance => instance.sync(true));});
  }
  function initialize() {
    const main = document.querySelector('.main-content');
    if (!main) return;
    styleControls(main);
    new MutationObserver(mutations => {
      mutations.forEach(mutation => {
        if (mutation.target.nodeType === 1 && mutation.target.closest('.search-select-popup')) return;
        if (mutation.type === 'attributes') {syncAll(); return;}
        mutation.addedNodes.forEach(node => {
          if (node.nodeType !== 1 || node.closest('.search-select-popup,[data-plan-native]')) return;
          if (node.tagName === 'SELECT' && !node.dataset.searchEnhanced && !node.hasAttribute('data-native-select')) new SearchSelect(node);
          styleControls(node);
        });
        if (mutation.removedNodes.length) syncAll();
      });
    }).observe(main, {childList:true, subtree:true, attributes:true, attributeFilter:['disabled']});
    document.addEventListener('change', syncAll, true);
    document.addEventListener('click', syncAll, true);
    document.addEventListener('reset', () => setTimeout(syncAll, 0), true);
    document.addEventListener('pointerdown', event => {
      if (active && !active.shell.contains(event.target) && !active.popup.contains(event.target)) active.close();
    });
    document.addEventListener('focusin', event => {
      if (active && !active.shell.contains(event.target) && !active.popup.contains(event.target)) active.close();
    });
    window.addEventListener('resize', () => active?.position());
    window.addEventListener('scroll', () => active?.position(), true);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initialize);
  else initialize();
})();
