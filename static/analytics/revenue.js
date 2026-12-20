(() => {
  const filters = document.getElementById('revenue-filters');
  if (filters) {
    const versions = filters.querySelector('[data-gpr-versions]');
    const {mode, project, objects, consolidated} = filters.elements;
    project.addEventListener('change', () => {
      // The default branch must not follow the user into a different project.
      for (const option of objects.options) {
        const owner = option.dataset.objectProject;
        if (!owner) continue;
        option.hidden = Boolean(project.value && project.value !== owner);
        if (option.hidden) option.selected = false;
      }
      objects.dispatchEvent(new Event('change', {bubbles:true}));
    });
    function syncVersions() {
      versions.hidden = versions.disabled = mode.value !== 'gpr';
      const selected = new Set([...objects.selectedOptions].map(option => option.value));
      versions.querySelectorAll('[data-version-object]').forEach(container => {
        container.hidden = selected.size > 0 && !selected.has(container.dataset.versionObject);
        container.querySelector('select').disabled = container.hidden || !!consolidated.value;
      });
    }
    for (const field of [mode, objects, consolidated]) field.addEventListener('change', syncVersions);
    window.addEventListener('pageshow', syncVersions);
    syncVersions();
    const hierarchy = [filters.elements.work_sections, filters.elements.complex_objects,
      filters.elements.packages, filters.elements.work_items];
    const errors = filters.querySelector('[data-filter-error]');
    const selectedIds = field => new Set(Array.from(field.selectedOptions, option => option.value));
    function syncHierarchy() {
      const parents = {};
      hierarchy.forEach((field, index) => {
        let changed = false;
        for (const option of field.options) {
          const hidden = Object.entries(parents).some(([level, ids]) =>
            ids.size && !ids.has(option.dataset[level]));
          if (option.hidden !== hidden) option.hidden = hidden;
          if (hidden && option.selected) {
            option.selected = false;
            changed = true;
          }
        }
        if (changed) field.dispatchEvent(new Event('work-options-updated'));
        if (index < 3) parents[['section', 'facility', 'package'][index]] = selectedIds(field);
      });
    }
    let loading;
    async function reloadHierarchy() {
      loading?.abort();
      const request = loading = new AbortController();
      const params = new URLSearchParams({filter_options:'1', project:project.value, mode:mode.value});
      for (const id of selectedIds(objects)) params.append('objects', id);
      const submit = filters.querySelector('button.btn-primary');
      submit.disabled = true;
      for (const field of hierarchy) field.disabled = true;
      errors.textContent = '';
      try {
        const response = await fetch('?' + params, {signal:request.signal});
        if (!response.ok) throw new Error();
        const page = new DOMParser().parseFromString(await response.text(), 'text/html');
        if (request.signal.aborted) return;
        for (const field of [objects, ...hierarchy]) {
          const next = page.getElementById(field.id);
          const selected = selectedIds(field);
          for (const option of next.options) option.selected = selected.has(option.value);
          field.replaceChildren(...next.children);
        }
        syncVersions();
        syncHierarchy();
      } catch (error) {
        if (request.signal.aborted) return;
        errors.textContent = 'Не удалось обновить списки работ. Нажмите «Применить», чтобы загрузить их заново.';
        for (const field of hierarchy) field.replaceChildren();
      } finally {
        if (!request.signal.aborted) {
          submit.disabled = false;
          for (const field of hierarchy) field.disabled = false;
        }
      }
    }
    for (const field of [mode, objects]) field.addEventListener('change', reloadHierarchy);
    for (const field of hierarchy.slice(0, -1)) field.addEventListener('change', syncHierarchy);
    window.addEventListener('pageshow', syncHierarchy);
    syncHierarchy();
    filters.querySelector('[data-reset-revenue-filters]').addEventListener('click', () => {
      for (const field of filters.querySelectorAll('[data-revenue-filters] select, [data-revenue-filters] input')) {
        if (field.multiple) field.selectedIndex = -1;
        else field.value = '';
        field.dispatchEvent(new Event('change', {bubbles:true}));
      }
      syncHierarchy();
    });
    function setReportOption(key, value) {
      const update = url => {
        if (value) url.searchParams.set(key, value);
        else url.searchParams.delete(key);
        return url;
      };
      const report = update(new URL(location.href));
      history.replaceState(history.state, '', report);
      const downloads = 'a[data-revenue-export],a[data-resource-export],a[data-resource-section-export]';
      document.querySelectorAll(`.revenue-table a[href],a[data-layout],${downloads},.revenue-dashboard a[href*="return_to="]`).forEach(link => {
        const url = new URL(link.href);
        if (url.pathname === report.pathname || link.matches(downloads)) {
          link.href = update(url);
        } else if (url.searchParams.has('return_to')) {
          url.searchParams.set('return_to', report.pathname + report.search);
          link.href = url;
        }
      });
    }
    document.querySelectorAll('[data-resource-layout]').forEach(button => button.addEventListener('click', () => {
      if (button.getAttribute('aria-pressed') === 'true') return;
      const section = button.closest('[data-resource-kind]');
      const layout = button.dataset.resourceLayout;
      section.querySelectorAll('[data-resource-layout]').forEach(item => {
        item.classList.toggle('btn-primary', item === button);
        item.classList.toggle('btn-outline-primary', item !== button);
        item.setAttribute('aria-pressed', String(item === button));
      });
      const field = filters.elements[section.dataset.resourceKind + '_layout'];
      field.value = layout;
      field.disabled = layout === filters.elements.resource_layout.value;
      section.querySelector('[data-resource-path]').textContent = button.title;
      setReportOption(field.name, field.disabled ? null : layout);
      section.dispatchEvent(new CustomEvent('resource-layout-change', {detail: button.dataset}));
    }));
    const support = document.querySelector('[data-include-support]');
    if (support) {
      function syncProductivity() {
        filters.elements.staff.disabled = support.checked;
        const scope = support.checked ? 'all' : 'direct';
        document.querySelectorAll('[data-productivity-scope]').forEach(block => {
          block.hidden = block.dataset.productivityScope !== scope;
        });
      }
      support.addEventListener('change', () => {
        syncProductivity();
        setReportOption('staff', support.checked ? null : 'direct');
      });
      window.addEventListener('pageshow', syncProductivity);
      syncProductivity();
    }
  }
  const element = document.getElementById('revenue-data');
  if (!element) return;
  const data = JSON.parse(element.textContent);
  if (!data) return;
  const colors = ['#087cff','#06b5aa','#8247fa','#ff9800','#26bdf5','#96a0b1'];
  const ns='http://www.w3.org/2000/svg';
  const format=value => new Intl.NumberFormat('ru-RU',{maximumFractionDigits:2}).format(value);
  function svg(tag, attrs={}, text) {
    const node=document.createElementNS(ns,tag);
    Object.entries(attrs).forEach(([k,v])=>node.setAttribute(k,v));
    if(text !== undefined)node.textContent=text;
    return node;
  }
  function lineChart(chartData=data, targetId="revenue-line", divisor=1e6, unit="Млн ₽") {
    const target=document.getElementById(targetId);
    if (!target) return;
    const canvas=svg('svg',{viewBox:'0 0 1100 270',role:'img','aria-label':chartData.label||'Накопительная выручка: план и факт'});
    const width=1000,height=210,left=70,top=10;
    const maximum=Math.max(1,...chartData.plan.filter(v=>v!==null),...chartData.fact.filter(v=>v!==null));
    if(unit==='Млн ₽' && maximum < 100000) {
      divisor=1;
      unit='₽';
    }
    const x=i=>left+i*width/Math.max(1,chartData.labels.length-1), y=v=>top+height-v*height/maximum;
    for(let i=0;i<=4;i++) {
      const value=maximum*i/4;
      canvas.append(svg('line',{x1:left,x2:left+width,y1:y(value),y2:y(value),stroke:'#e2e9f2'}));
      canvas.append(svg('text',{x:left-8,y:y(value)+4,'text-anchor':'end'},format(value/divisor)));
    }
    canvas.append(svg('text',{x:left,y:top+height+43},unit));
    const positions=[...new Set([0,Math.floor((chartData.labels.length-1)/2),chartData.labels.length-1])];
    positions.forEach(i=>canvas.append(svg('text',{x:x(i),y:top+height+22,'text-anchor':'middle'},chartData.labels[i])));
    [['plan',colors[0],'План'],['fact',colors[1],'Факт']].forEach(([key,color,label],seriesIndex)=>{
      let path='',previous=false;
      chartData[key].forEach((value,i)=>{
        if(value===null){previous=false;return;}
        path+=(previous?'L':'M')+x(i)+' '+y(value)+' ';previous=true;
      });
      canvas.append(svg('path',{d:path,fill:'none',stroke:color,'stroke-width':3}));
      chartData[key].forEach((value,i)=>{
        if(value===null)return;
        const dot=svg('circle',{cx:x(i),cy:y(value),r:3,fill:color});
        dot.append(svg('title',{},`${chartData.labels[i]} · ${label}: ${format(value)} ${unit === "Млн ₽" ? "₽" : unit}`));canvas.append(dot);
      });

    });
    const last=chartData.fact.map((v,i)=>v!==null?i:-1).filter(i=>i>=0).pop();
    if(last!==undefined){canvas.append(svg('line',{x1:x(last),x2:x(last),y1:top,y2:top+height,stroke:'#8699b0','stroke-dasharray':'4 4'}));}
    const legend=document.createElement('div');legend.className='chart-series-legend';
    [['План',colors[0]],['Факт',colors[1]]].forEach(([label,color])=>{
      const item=document.createElement('span'),mark=document.createElement('i');
      mark.className='chart-series-line';mark.style.backgroundColor=color;
      item.append(mark,document.createTextNode(label));legend.append(item);
    });
    target.replaceChildren(canvas,legend);
    window.GprChartTooltip?.attach(canvas,point=>{
      if(point.x<left||point.x>left+width||point.y<top||point.y>top+height||!chartData.labels.length)return null;
      const index=Math.max(0,Math.min(chartData.labels.length-1,Math.round((point.x-left)/width*Math.max(1,chartData.labels.length-1))));
      const plan=chartData.plan[index],fact=chartData.fact[index],suffix=unit==='Млн ₽'?'₽':unit;
      const value=v=>v===null?'—':`${format(v)} ${suffix}`;
      return `${chartData.labels[index]}\nПлан: ${value(plan)}\nФакт: ${value(fact)}\nОтклонение: ${value(plan!==null&&fact!==null?fact-plan:null)}`;
    });
  }
  function shareChart(targetId, rows, mode, limit, unit="₽") {
    const target=document.getElementById(targetId);target.replaceChildren();
    const all=rows.filter(r=>r[mode]>0).sort((a,b)=>b[mode]-a[mode]);
    const total=all.reduce((sum,r)=>sum+r[mode],0);
    if(!total){target.textContent='Нет данных для расчёта долей';return;}
    const shown=limit?all.slice(0,limit):all;
    const others=limit?all.slice(limit):[];
    if(others.length)shown.push({name:'Прочие', [mode]:others.reduce((sum,r)=>sum+r[mode],0), others});
    const canvas=svg('svg',{viewBox:'0 0 200 200',role:'img','aria-label':'Доли выручки'});
    const radius=70,circumference=2*Math.PI*radius;
    let offset=0;
    const legend=document.createElement('div');legend.className='share-legend';
    shown.forEach((row,i)=>{
      const share=row[mode]/total,color=colors[i%colors.length];
      const ring=svg('circle',{cx:100,cy:100,r:radius,fill:'none',stroke:color,'stroke-width':38,'stroke-dasharray':`${share*circumference} ${circumference}`,'stroke-dashoffset':-offset*circumference,transform:'rotate(-90 100 100)'});
      ring.setAttribute('data-chart-tooltip',`${row.name}\n${mode==='plan'?'План':'Факт'}: ${format(row[mode])} ${unit}\nДоля: ${format(share*100)}%`);ring.setAttribute('aria-label',ring.getAttribute('data-chart-tooltip'));
      if(row.key){ring.setAttribute('tabindex','0');ring.setAttribute('role','button');ring.style.cursor='pointer';ring.addEventListener('click',()=>selectRevenue(row.key));ring.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();selectRevenue(row.key);}});}canvas.append(ring);
      offset+=share;
      const entry=document.createElement(row.others?'details':'a');
      const label=document.createElement(row.others?'summary':'span');
      const dot=document.createElement('span');dot.className='share-color';dot.style.backgroundColor=color;label.append(dot);
      label.append(document.createTextNode(`${row.name} — ${format(share*100)}%`));entry.append(label);
      entry.dataset.chartTooltip=ring.getAttribute('data-chart-tooltip');
      if(row.key){entry.href='#';entry.addEventListener('click',event=>{event.preventDefault();selectRevenue(row.key);});}
      if(row.others)row.others.forEach(other=>{const a=document.createElement('a');a.href=other.url;a.style.display='block';a.textContent=`${other.name} — ${format(other[mode]/total*100)}%`;entry.append(a);});
      legend.append(entry);
    });
    const millions=unit==="₽" && total >= 100000;
    canvas.append(svg('text',{x:100,y:96,'text-anchor':'middle','font-size':20,'font-weight':700},format(millions?total/1e6:total)));
    canvas.append(svg('text',{x:100,y:117,'text-anchor':'middle','font-size':12},millions?'млн ₽':unit));
    target.append(canvas,legend);
  }
  let shareMode='fact';
  function shares(mode){
    shareMode=mode;
    const trend=currentKey?data.selections?.[currentKey]:null;
    document.querySelector('[data-share-caption]').textContent=trend?.volume?'Доли объёма':'Доли выручки';
    shareChart('revenue-shares',trend?.shares||data.shares||[],mode,undefined,trend?.volume?trend.unit:'₽');
  }
  document.querySelectorAll('[data-share-mode]').forEach(button=>button.addEventListener('click',()=>{
    document.querySelectorAll('[data-share-mode]').forEach(b=>{b.classList.toggle('btn-primary',b===button);b.classList.toggle('btn-outline-primary',b!==button);b.setAttribute('aria-pressed',String(b===button));});
    shares(button.dataset.shareMode);
  }));
  let currentKey=null;
  function selectRevenue(key){
    const trend=key?data.selections?.[key]:null;
    if(key&&!trend)return;
    currentKey=key;
    document.querySelectorAll('[data-revenue-select]').forEach(item=>{
      item.classList.toggle('revenue-selected',item.dataset.revenueSelect===key);
      if(item.dataset.revenueSelect===key)item.setAttribute('aria-current','true');else item.removeAttribute('aria-current');
    });
    document.querySelector('[data-revenue-caption]').textContent=trend?
      `${trend.label} · ${trend.volume?'Объём':'Выручка'} · накопительно`:'Выручка за период · накопительно';
    lineChart(trend?{...trend,labels:data.labels}:data,'revenue-line',trend?.volume?1:1e6,trend?.volume?trend.unit:'Млн ₽');
    shares(shareMode);
  }
  document.querySelectorAll('[data-revenue-select]').forEach(item=>item.addEventListener('click',event=>{
    if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
    event.preventDefault();selectRevenue(item.dataset.revenueSelect);
  }));
  document.querySelector('[data-revenue-reset]')?.addEventListener('click',()=>selectRevenue(null));
  const tree = new Map([...document.querySelectorAll('tr[data-tree-key]')].map(row => [
    row.dataset.treeKey, {row, parent:row.dataset.treeParent, toggle:row.querySelector('[data-tree-toggle]')}
  ]));
  let matches=null, beforeSearch=null;
  function syncRows(){
    const expanded=new Set();
    tree.forEach(({row,parent,toggle},key)=>{
      row.hidden=(matches!==null&&!matches.has(key)) || (!!parent&&!expanded.has(parent));
      if(!row.hidden&&toggle?.getAttribute('aria-expanded')==='true') expanded.add(key);
    });
  }
  function expand(toggle,open){
    toggle.setAttribute('aria-expanded',String(open));
    toggle.textContent=open?'▾':'▸';
  }
  tree.forEach(({parent,toggle},key)=>{
    toggle?.addEventListener('click',()=>{
      const open=toggle.getAttribute('aria-expanded')!=='true';
      expand(toggle,open);
      syncRows();
      if(open)selectRevenue(key);
      else if(currentKey===key||tree.get(currentKey)?.row.hidden)selectRevenue(parent||null);
    });
  });
  function expandAll(open){
    tree.forEach(({toggle})=>{if(toggle)expand(toggle,open);});
    syncRows();
    if(!open)selectRevenue(null);
  }
  document.querySelector('[data-tree-expand]')?.addEventListener('click',()=>expandAll(true));
  document.querySelector('[data-tree-collapse]')?.addEventListener('click',()=>expandAll(false));
  syncRows();
  window.GprTreeSearch('work', test => {
    if (!test) {
      if (!beforeSearch) return 0;
      beforeSearch.forEach((open, toggle) => expand(toggle, open));
      beforeSearch = matches = null;
      syncRows();
      return 0;
    }
    if (!beforeSearch) {
      beforeSearch = new Map();
      tree.forEach(({toggle}) => {
        if (toggle) beforeSearch.set(toggle, toggle.getAttribute('aria-expanded') === 'true');
      });
    }
    // Each leaf caption contains its full path in the current layout.
    // Include all ancestors once, without selecting them on the chart.
    matches = new Set();
    let count = 0;
    tree.forEach(({toggle}, key) => {
      if (toggle || !test(data.selections[key].label)) return;
      count++;
      while (key && !matches.has(key)) {
        matches.add(key);
        const node = tree.get(key);
        if (node.toggle) expand(node.toggle, true);
        key = node.parent;
      }
    });
    syncRows();
    return count;
  });
  lineChart();
  if(data.detail && data.detail.labels.length)lineChart(data.detail,'work-trend',1,'Объём');
  shares('fact');
})();
