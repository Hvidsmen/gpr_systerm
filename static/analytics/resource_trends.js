(() => {
  const ns='http://www.w3.org/2000/svg';
  const format=v=>new Intl.NumberFormat('ru-RU',{maximumFractionDigits:1}).format(v);
  const node=(tag,attrs={},text)=>{const n=document.createElementNS(ns,tag);Object.entries(attrs).forEach(([k,v])=>n.setAttribute(k,v));if(text!==undefined)n.textContent=text;return n;};
  function draw(target){
    if(target.dataset.rendered)return;
    target.classList.remove('resource-trend-empty');
    const data=JSON.parse(target.dataset.resourceTrend);
    target.dataset.rendered='1';
    if(!data.labels.length||!data.plan.some(v=>v!==null)&&!data.fact.some(v=>v!==null)){target.textContent='Нет данных за выбранный период';target.classList.add('resource-trend-empty');return;}
    const small=target.classList.contains('resource-trend-small');
    const w=1000,h=small?130:260,left=48,right=15,top=22,bottom=32;
    const chart=node('svg',{viewBox:`0 0 ${w} ${h}`,role:'img','aria-label':target.getAttribute('aria-label')+'; план линия, факт столбцы'});
    const maximum=Math.max(1,...data.plan.filter(v=>v!==null),...data.fact.filter(v=>v!==null));
    const step=(w-left-right)/data.labels.length;
    const x=i=>left+(i+.5)*step,y=v=>h-bottom-v*(h-top-bottom)/maximum;
    [0,.5,1].forEach(part=>{const v=maximum*part;chart.append(node('line',{x1:left,x2:w-right,y1:y(v),y2:y(v),stroke:'#e4ebf4'}),node('text',{x:left-5,y:y(v)+4,'text-anchor':'end'},format(v)));});
    data.fact.forEach((value,i)=>{if(value===null)return;const bar=node('rect',{x:x(i)-step*.34,y:y(value),width:Math.max(.5,step*.68),height:Math.max(value===0?1:0,h-bottom-y(value)),fill:'#18b7a5',opacity:.75});bar.append(node('title',{},`${data.labels[i]} · Факт: ${format(value)}`));chart.append(bar);});
    let path='',connected=false;
    data.plan.forEach((value,i)=>{if(value===null){connected=false;return;}path+=(connected?'L':'M')+x(i)+' '+y(value)+' ';connected=true;});
    chart.append(node('path',{d:path,fill:'none',stroke:'#087cff','stroke-width':2.5}));
    data.plan.forEach((value,i)=>{if(value===null)return;const point=node('circle',{cx:x(i),cy:y(value),r:data.labels.length>90?1.5:3,fill:'#087cff'});point.append(node('title',{},`${data.labels[i]} · План: ${format(value)}`));chart.append(point);});
    [...new Set([0,Math.floor((data.labels.length-1)/2),data.labels.length-1])].forEach(i=>chart.append(node('text',{x:x(i),y:h-8,'text-anchor':i===0?'start':i===data.labels.length-1?'end':'middle'},data.labels[i])));
    const legend=document.createElement('div');legend.className='chart-series-legend chart-series-legend-top';
    [['План — линия','#087cff','chart-series-line'],['Факт — столбцы','#18b7a5','chart-series-bar']].forEach(([label,color,shape])=>{
      const item=document.createElement('span'),mark=document.createElement('i');mark.className=shape;mark.style.backgroundColor=color;
      item.append(mark,document.createTextNode(label));legend.append(item);
    });
    target.replaceChildren(chart,legend);
    window.GprChartTooltip?.attach(chart,point=>{
      if(point.x<left||point.x>w-right||point.y<top||point.y>h-bottom||!data.labels.length)return null;
      const index=Math.max(0,Math.min(data.labels.length-1,Math.floor((point.x-left)/step)));
      const plan=data.plan[index],fact=data.fact[index];
      const kind=target.closest('.resource-section')?.dataset.resourceKind;
      const suffix=kind==='labor'?'чел.':kind==='equipment'?'ед.':kind==='fuel'?'л':'';
      const number=new Intl.NumberFormat('ru-RU',{maximumFractionDigits:kind==='fuel'?1:0});
      const value=v=>v===null?'—':`${number.format(v)} ${suffix}`.trim();
      return `${data.labels[index]}\nПлан: ${value(plan)}\nФакт: ${value(fact)}\nОтклонение: ${value(plan!==null&&fact!==null?fact-plan:null)}`;
    });
  }
  window.addEventListener('beforeprint',()=>document.querySelectorAll('[data-resource-trend]').forEach(draw));
  const sections=document.querySelectorAll('#revenue-resources .resource-section');
  // Split a search from a saved link once so each input can be cleared separately.
  const url=new URL(location.href);
  if(sections.length&&url.searchParams.has('find_resource')){
    sections.forEach(section=>{
      const key='find_'+section.dataset.resourceKind;
      if(!url.searchParams.has(key))url.searchParams.set(key,url.searchParams.get('find_resource'));
    });
    url.searchParams.delete('find_resource');
    history.replaceState(history.state,'',url);
  }
  sections.forEach(section=>{
    const target=section.querySelector('[data-resource-trend]');
    if(!target)return;
    const content=section.querySelector('.resource-content-layout');
    const overall=target.dataset.resourceTrend;
    const reset=section.querySelector('[data-resource-reset]');
    const shareTitle=section.querySelector('[data-resource-share-title]');
    let rootTitle=shareTitle.textContent;
    const totalFields=[...section.querySelectorAll('[data-resource-total]')];
    const totalLabel=section.querySelector('[data-resource-total-label]');
    const originalTotals=totalFields.map(field=>({field,text:field.textContent,negative:field.classList.contains('text-danger'),positive:field.classList.contains('text-success')}));
    const originalTotalLabel=totalLabel?.textContent;
    function updateTotals(selected){
      if(!totalFields.length)return;
      if(!selected){
        originalTotals.forEach(({field,text,negative,positive})=>{field.textContent=text;field.classList.toggle('text-danger',negative);field.classList.toggle('text-success',positive);});
        if(totalLabel)totalLabel.textContent=originalTotalLabel;
        return;
      }
      const trend=JSON.parse(selected.dataset.resourceSelect);
      const index=trend.labels.indexOf(section.dataset.resourceCutoff);
      const plan=index>=0?trend.plan[index]:null,fact=index>=0?trend.fact[index]:null;
      const values={plan,fact,delta:plan!==null&&fact!==null?fact-plan:null};
      const digits=section.dataset.resourceKind==='fuel'?1:0;
      const number=new Intl.NumberFormat('ru-RU',{minimumFractionDigits:digits,maximumFractionDigits:digits});
      totalFields.forEach(field=>{const value=values[field.dataset.resourceTotal];field.textContent=value===null?'—':number.format(value);field.classList.toggle('text-danger',field.dataset.resourceTotal==='delta'&&value!==null&&value<0);field.classList.toggle('text-success',field.dataset.resourceTotal==='delta'&&value!==null&&value>0);});
      if(totalLabel)totalLabel.textContent=selected.dataset.resourceLabel;
    }
    let rootSites=section.querySelector('[data-resource-view]:not([hidden])');
    let current=null,shareSites=rootSites,shareMode='plan';
    function select(selected){
      current=selected;
      updateTotals(selected);
      section.querySelectorAll('[data-resource-select]').forEach(item=>{
        item.classList.toggle('resource-selected',item===selected);
        if(item===selected)item.setAttribute('aria-current','true');else item.removeAttribute('aria-current');
      });
      const label=selected?selected.dataset.resourceLabel:originalTotalLabel+' · '+reset.textContent;
      section.querySelector('[data-resource-caption]').textContent=label;
      target.setAttribute('aria-label','Динамика: '+label);
      const trend=selected?selected.dataset.resourceSelect:overall;
      if(target.dataset.resourceTrend!==trend){
        target.dataset.resourceTrend=trend;
        delete target.dataset.rendered;
        draw(target);
      }
      // When a resource is selected compare its sites, not unrelated resources.
      const site=selected?.closest('.resource-site');
      const level=site?.querySelector(':scope > .resource-sites')||site?.closest('.resource-sites')||rootSites;
      if(level!==shareSites){
        shareSites=level;
        shares(shareMode);
      }
    }
    const shareTarget=section.querySelector('[data-resource-shares]');
    function shares(mode){
      if(!shareTarget||!shareSites)return;
      shareMode=mode;
      shareTarget.replaceChildren();
      const colors=['#087cff','#18b7a5','#8247fa','#ff9800','#26bdf5','#e76588','#718399'];
      shareTitle.textContent=shareSites.hasAttribute('data-position-sites')?'Доли по проектам':rootTitle;
      const rows=[...shareSites.querySelectorAll(':scope > details > summary[data-resource-select],:scope > .resource-position > [data-resource-select]')].map(summary=>({
        summary,name:summary.dataset.shareLabel||summary.dataset.resourceLabel,
        value:Number(mode==='plan'?summary.dataset.resourcePlan:summary.dataset.resourceFact)
      })).filter(row=>Number.isFinite(row.value)&&row.value>0).sort((a,b)=>b.value-a.value);
      const total=rows.reduce((sum,row)=>sum+row.value,0);
      if(!total){shareTarget.textContent='Нет данных для диаграммы';return;}
      const chart=node('svg',{viewBox:'0 0 220 220',role:'img','aria-label':shareTitle.textContent+' · '+(mode==='plan'?'план':'факт')});
      const circumference=2*Math.PI*76;let offset=0;
      const legend=document.createElement('div');legend.className='resource-share-legend';
      rows.forEach((row,index)=>{
        const share=row.value/total,color=colors[index%colors.length];
        const choose=()=>{row.summary.closest('details').open=true;select(row.summary);};
        const segment=node('circle',{cx:110,cy:110,r:76,fill:'none',stroke:color,'stroke-width':32,'stroke-dasharray':`${share*circumference} ${circumference}`,'stroke-dashoffset':-offset*circumference,transform:'rotate(-90 110 110)',tabindex:0,role:'button','aria-label':row.name});
        segment.setAttribute('data-chart-tooltip',`${row.name}\n${mode==='plan'?'План':'Факт'}: ${format(row.value)}\nДоля: ${format(share*100)}%`);
        segment.addEventListener('click',choose);segment.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();choose();}});chart.append(segment);offset+=share;
        const button=document.createElement('button');button.type='button';button.className='resource-share-item';button.dataset.chartTooltip=segment.getAttribute('data-chart-tooltip');
        const dot=document.createElement('span');dot.className='share-color';dot.style.backgroundColor=color;
        button.append(dot,document.createTextNode(`${row.name} — ${format(row.value)} · ${format(share*100)}%`));button.addEventListener('click',choose);legend.append(button);
      });
      chart.append(node('text',{x:110,y:110,'text-anchor':'middle','font-size':22,'font-weight':700},format(total)),node('text',{x:110,y:132,'text-anchor':'middle','font-size':12},mode==='plan'?'План':'Факт'));
      shareTarget.append(chart,legend);
    }
    section.querySelectorAll('[data-resource-share-mode]').forEach(button=>button.addEventListener('click',()=>{
      section.querySelectorAll('[data-resource-share-mode]').forEach(item=>{
        item.classList.toggle('btn-primary',item===button);item.classList.toggle('btn-outline-primary',item!==button);item.setAttribute('aria-pressed',String(item===button));
      });shares(button.dataset.resourceShareMode);
    }));
    const projectTree=section.querySelector('[data-resource-view="project"]');
    const initiallyOpen=new WeakSet(projectTree.querySelectorAll(':scope > details[open]'));
    function defaultSelection(){
      if(rootSites!==projectTree||projectTree.children.length!==1)return null;
      const root=projectTree.firstElementChild;
      return root.open&&root.querySelector(':scope > .resource-sites')?root.querySelector(':scope > summary'):null;
    }
    const initialProject=defaultSelection();
    if(initialProject)select(initialProject);
    else shares('plan');
    section.addEventListener('resource-layout-change',event=>{
      const {resourceLayout,shares,reset:resetLabel}=event.detail;
      filterSection(null);
      section.querySelectorAll('[data-resource-view]').forEach(view=>{
        view.hidden=view.dataset.resourceView!==resourceLayout;
        if(!view.hidden)rootSites=view;
      });
      rootTitle=shares;
      reset.textContent=resetLabel;
      select(defaultSelection());
      applySearch();
    });
    // Programmatic <details> toggles dispatch async events. Expanding the
    // whole tree must not select the last opened resource or redraw every chart.
    const bulkToggles=new WeakSet();
    function setOpen(details,open){
      if(details.open===open)return;
      bulkToggles.add(details);
      details.open=open;
    }
    let search=null;
    function filterSection(test){
      if(!test){
        if(!search)return 0;
        content.hidden=false;
        for(const {row} of search.items)row.hidden=false;
        for(const [branch,open] of search.branches){
          branch.hidden=false;
          setOpen(branch,open);
        }
        search=null;
        return 0;
      }
      if(!search){
        // Build paths once for the current view, without totals or chart text.
        const branches=new Map([...rootSites.querySelectorAll('details')].map(d=>[d,d.open]));
        const items=[...rootSites.querySelectorAll('button[data-resource-select]')].map(button=>{
          const parents=[];
          const labels=[button.dataset.resourceLabel];
          for(let d=button.closest('details');d&&branches.has(d);d=d.parentElement.closest('details')){
            parents.push(d);
            labels.push(d.querySelector(':scope > summary').dataset.resourceLabel);
          }
          return {row:button.closest('.resource-position'),parents,path:labels.join(' ')};
        });
        search={branches,items};
      }
      const visible=new Set();
      let count=0;
      for(const {row,parents,path} of search.items){
        row.hidden=!test(path);
        if(row.hidden)continue;
        count++;
        for(const parent of parents)visible.add(parent);
      }
      for(const branch of search.branches.keys()){
        branch.hidden=!visible.has(branch);
        if(!branch.hidden)setOpen(branch,true);
      }
      content.hidden=count===0;
      return count;
    }
    const applySearch=window.GprTreeSearch('resource',filterSection,section);
    section.addEventListener('click',event=>{
      const control=event.target.closest('[data-resource-expand],[data-resource-collapse]');
      if(control){
        const open=control.hasAttribute('data-resource-expand');
        rootSites.querySelectorAll('details:not([hidden])').forEach(details=>setOpen(details,open));
        if(!open)select(null);
        return;
      }
      if(event.target.closest('[data-resource-reset]')){select(null);return;}
      const selected=event.target.closest('[data-resource-select]');
      if(selected && selected.tagName!=='SUMMARY')select(selected);
    });
    section.addEventListener('toggle',event=>{
      const details=event.target;
      if(details.tagName!=='DETAILS')return;
      const openingOnLoad=initiallyOpen.delete(details)&&details.open;
      if(bulkToggles.delete(details)||openingOnLoad||!rootSites.contains(details))return;
      const summary=details.querySelector(':scope > summary[data-resource-select]');
      if(!summary)return;
      if(details.open){select(summary);return;}
      if(!current || !details.contains(current))return;
      let parent=details.parentElement.closest('details');
      while(parent && section.contains(parent)){
        if(parent.open){
          const parentSummary=parent.querySelector(':scope > summary[data-resource-select]');
          if(parentSummary){select(parentSummary);return;}
        }
        parent=parent.parentElement.closest('details');
      }
      select(null);
    },true);
  });
  const observer=new IntersectionObserver(entries=>entries.forEach(entry=>{if(entry.isIntersecting){draw(entry.target);observer.unobserve(entry.target);}}),{rootMargin:'100px'});
  document.querySelectorAll('[data-resource-trend]').forEach(target=>observer.observe(target));
})();
