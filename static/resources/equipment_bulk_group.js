(() => {
 const button=document.querySelector('[data-equipment-bulk-group-open]'),dialog=document.querySelector('[data-equipment-bulk-group-dialog]');
 if(!button||!dialog)return;
 const selected=()=>[...document.querySelectorAll('[data-bulk-row]:checked')];
 const sync=()=>{button.disabled=!selected().length;};
 document.addEventListener('change',sync);document.addEventListener('click',sync);window.addEventListener('pageshow',sync);sync();
 button.addEventListener('click',()=>{
  const rows=selected();if(!rows.length)return;
  const container=dialog.querySelector('[data-equipment-bulk-group-selection]');container.replaceChildren();
  rows.forEach(row=>{const input=document.createElement('input');input.type='hidden';input.name='selected';input.value=row.value;container.append(input);});
  const roots=new Set(rows.map(row=>row.dataset.equipmentRoot));
  dialog.querySelector('[data-equipment-bulk-group-count]').textContent='Выбрано записей: '+rows.length+'. Будет изменено техники для планирования: '+roots.size+'.';
  dialog.showModal();
 });
 dialog.querySelectorAll('[data-equipment-bulk-group-close]').forEach(button=>button.addEventListener('click',()=>dialog.close()));
})();
