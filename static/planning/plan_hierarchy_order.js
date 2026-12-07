(() => {
 'use strict';
 const select=document.querySelector('[data-plan-hierarchy-order]');if(!select)return;
 const key='planning-work-hierarchy-order',params=new URLSearchParams(location.search);
 let saved='';try{saved=localStorage.getItem(key)||'';}catch{}
 const explicit=params.get('work_order');
 if(!explicit&&saved&&saved!==select.value){params.set('work_order',saved);location.replace(location.pathname+'?'+params+location.hash);return;}
 if(explicit){try{localStorage.setItem(key,select.value);}catch{}}
 select.addEventListener('change',async()=>{
  const flush=window.planMonthAutosave?.flush||window.smgSaveUI?.flush;
  if(flush&&!await flush())return;
  if(!flush&&window.planWorkbench&&!window.planWorkbench.canLeave())return;
  try{localStorage.setItem(key,select.value);}catch{}
  const next=new URLSearchParams(location.search);next.set('work_order',select.value);
  location.assign(location.pathname+'?'+next+location.hash);
 });
})();
