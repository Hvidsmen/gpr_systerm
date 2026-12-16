// Keep the month axis independent of editor controls and autosave.
(()=>{
 'use strict';
 const root=document.querySelector('[data-month-grid]');
 if(!root)return;
 const top=root.querySelector('[data-grid-top-scroll]'),view=root.querySelector('[data-grid-header-scroll]'),views=[view,...root.querySelectorAll('[data-grid-section-scroll],[data-grid-scroll]')],action=document.querySelector('[data-plan-action-header]');let left=0,queued=false;
 function sync(source){left=source.scrollLeft;for(const target of [top,...views])if(target!==source&&target.getClientRects().length&&Math.abs(target.scrollLeft-left)>.5)target.scrollLeft=left;}
 [top,...views].forEach(el=>el.addEventListener('scroll',()=>sync(el),{passive:true}));
 function size(){queued=false;
  const add=root.querySelector('.plan-workbench-add');
  const offset=action ? (parseFloat(getComputedStyle(action).top)||0)+action.getBoundingClientRect().height+6 : 60;
  root.style.setProperty('--plan-workbench-add-top',offset+'px');
  root.style.setProperty('--month-grid-header-top',(offset+(add?add.getBoundingClientRect().height+6:0))+'px');
  root.style.setProperty('--month-grid-viewport',view.clientWidth+'px');
  const columns=view.querySelectorAll('thead th');if(columns.length>3){const widths=[...columns].slice(0,4).map(column=>column.getBoundingClientRect().width);
  root.style.setProperty('--month-grid-name-column-width',widths[0]+'px');
  root.style.setProperty('--month-grid-period-column-width',widths[1]+'px');
  root.style.setProperty('--month-grid-measure-column-width',widths[2]+'px');
  root.style.setProperty('--month-grid-label-width',(widths[0]+widths[1]+widths[2])+'px');
  root.style.setProperty('--month-grid-cell-width',widths[3]+'px');}
  top.hidden=view.scrollWidth<=view.clientWidth+1;top.firstElementChild.style.width=view.scrollWidth+'px';
  // Read every nested table position before writing offsets to avoid a layout per row.
  const offsets=[];
  for(const viewport of views.slice(1)){
    const origin=viewport.getBoundingClientRect().left-viewport.scrollLeft;
    for(const table of viewport.querySelectorAll('.month-grid-table,[data-grid-summary]')){
      if(!table.getClientRects().length)continue;
      const prior=parseFloat(table.style.getPropertyValue('--grid-inset'))||0;
      const inset=Math.max(0,table.getBoundingClientRect().left-origin+prior);
      if(Math.abs(inset-prior)>0.01)offsets.push([table,inset]);
    }
  }
  for(const [table,inset] of offsets)table.style.setProperty('--grid-inset',inset+'px');
  for(const target of [top,...views])if(target.getClientRects().length&&Math.abs(target.scrollLeft-left)>.5)target.scrollLeft=left;}
 function layout(){if(!queued){queued=true;requestAnimationFrame(size);}}
 root.addEventListener('toggle',layout,true);window.addEventListener('resize',layout);
 if(window.ResizeObserver){const observer=new ResizeObserver(layout);[root,view,action,root.querySelector('.plan-workbench-add')].filter(Boolean).forEach(el=>observer.observe(el));}size();
 try{const key='gpr-month-grid:'+location.pathname,saved=JSON.parse(sessionStorage.getItem(key)||'null');sessionStorage.removeItem(key);if(saved){root.querySelectorAll('[data-grid-fold]').forEach(node=>node.open=!(saved.folded||[]).includes(node.dataset.gridFold));requestAnimationFrame(()=>{view.scrollLeft=saved.left;sync(view);scrollTo(0,saved.top);});}}catch{}
})();
