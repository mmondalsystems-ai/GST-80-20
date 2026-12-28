// Verify row selections deduplicate repeated vouchers and guard empty submits.
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const form = {handlers:{}, addEventListener(name, fn) {this.handlers[name] = fn;}};
const all = {checked:false, indeterminate:false, disabled:false, handlers:{}, addEventListener(name, fn) {this.handlers[name] = fn;}};
const count = {textContent:''};
const items = {children:[], replaceChildren(){this.children=[];}, appendChild(item){this.children.push(item);}, querySelectorAll(){return this.children;}};
const boxes = ['1,2','1,2','3'].map(value => ({dataset:{reviewIds:value}, checked:false, handlers:{}, addEventListener(name, fn){this.handlers[name]=fn;}}));
const document = {getElementById(id){return {'calculation-bulk-form':form,'calculation-select-all':all,'calculation-bulk-count':count,'calculation-bulk-items':items}[id];},
  querySelectorAll(){return boxes;}, createElement(){return {};}};
vm.runInNewContext(fs.readFileSync('app/static/review-bulk.js','utf8'), {document, window:{confirm:()=>true}, Set});
boxes[0].checked=true; boxes[0].handlers.change();
assert.equal(boxes[1].checked,true);
assert.deepEqual(items.children.map(x=>x.value), ['1','2']);
assert.equal(count.textContent,'2 review items selected');
all.checked=true; all.handlers.change();
assert.deepEqual(items.children.map(x=>x.value), ['1','2','3']);
all.checked=false; all.handlers.change();
let prevented=false; form.handlers.submit({preventDefault(){prevented=true;}});
assert.equal(prevented,true);
console.log('PASS: bulk row selection, deduplication and empty-submit guard');
