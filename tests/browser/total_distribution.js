const assert=require('node:assert/strict');
const {distribute,scaleProfile}=require('../../static/planning/total_distribution.js');

assert.deepEqual(distribute('100',['0','0','0'],'0.001'),['33.334','33.333','33.333']);
assert.deepEqual(distribute('120',['10','20','30'],'0.001'),['20','40','60']);
assert.deepEqual(distribute('30',['10','0'],'0.001'),['30','0']);
assert.deepEqual(distribute('40',['5','5'],'0.001',10),['15','15']);
assert.throws(()=>distribute('9',['5','5'],'0.001',10),/locked/);
assert.deepEqual(scaleProfile('1',['0','0','0'],'1'),['1','1','1']);
assert.deepEqual(scaleProfile('2',['3','3','2'],'1'),['2','2','1']);
assert.deepEqual(scaleProfile('4',['3','3','2'],'1'),['4','4','3']);
assert.deepEqual(scaleProfile('0',['3','3','2'],'1'),['0','0','0']);
assert.deepEqual(scaleProfile('3',['0','0'],'1',['2']),['0','0']);
assert.deepEqual(scaleProfile('4',['2','1'],'1',['3']),['3','1']);
assert.throws(()=>scaleProfile('2',['3','2'],'1',['3']),/locked/);
console.log('PASS: work totals distribute by sum and resource totals scale their monthly profile');
