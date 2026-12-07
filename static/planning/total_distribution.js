((root,factory)=>{
 const api=factory();
 if(typeof module==='object'&&module.exports)module.exports=api;
 root.planTotalDistribution=api;
})(typeof globalThis!=='undefined'?globalThis:this,()=>{
 'use strict';
 function scaleFor(step){
  const value=Number(step);if(!Number.isFinite(value)||value<=0)throw new TypeError('Invalid step.');
  for(let scale=1;scale<=1000000;scale*=10)if(Math.abs(value*scale-Math.round(value*scale))<1e-8)return scale;
  return 1000000;
 }
 function numeric(value){const number=Number(String(value).replace(',','.'));if(!Number.isFinite(number)||number<0)throw new TypeError('Invalid value.');return number;}
 function text(ticks,scale){const digits=Math.round(Math.log10(scale));let value=(ticks/scale).toFixed(digits);if(value.includes('.'))value=value.replace(/0+$/,'').replace(/\.$/,'');return value||'0';}
 function distribute(total,values,step,fixed=0){
  if(!Array.isArray(values)||!values.length)throw new RangeError('No editable cells.');
  const scale=scaleFor(step),target=Math.round(numeric(total)*scale),locked=Math.round(numeric(fixed)*scale),wanted=target-locked;
  if(wanted<0)throw new RangeError('Total is below the locked value.');
  const weights=values.map(numeric),sum=weights.reduce((a,b)=>a+b,0);
  const raw=weights.map(value=>sum>0?wanted*value/sum:wanted/weights.length),ticks=raw.map(Math.floor);
  let remainder=wanted-ticks.reduce((a,b)=>a+b,0);
  const order=raw.map((value,index)=>({index,fraction:value-ticks[index]})).sort((a,b)=>b.fraction-a.fraction||a.index-b.index);
  for(let index=0;index<remainder;index++)ticks[order[index%order.length].index]++;
  return ticks.map(value=>text(value,scale));
 }
 function scaleProfile(total,values,step,fixedValues=[]){
  if(!Array.isArray(values)||!values.length)throw new RangeError('No editable cells.');
  if(!Array.isArray(fixedValues))throw new TypeError('Invalid fixed values.');
  const scale=scaleFor(step),target=Math.round(numeric(total)*scale),locked=fixedValues.map(value=>Math.round(numeric(value)*scale));
  if(locked.length&&Math.max(...locked)>target)throw new RangeError('Total is below the locked value.');
  const current=values.map(value=>Math.round(numeric(value)*scale)),peak=Math.max(...current,...locked);
  if(!peak)return current.map(()=>text(target,scale));
  return current.map(value=>text(Math.round(value*target/peak),scale));
 }
 return {distribute,scaleProfile};
});
