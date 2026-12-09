const test=require("node:test");
const assert=require("node:assert/strict");
const React=require("react");
const {create,act}=require("react-test-renderer");
const fs=require("node:fs");
const path=require("node:path");
const load=require("./helpers/load.cjs");

test("unchanged nested status replies are equal without discarding genuine progress or stale-state changes",()=>{
  const {sameStatusSnapshot}=load("statusSnapshot.ts");
  const first={state:"running",run_id:"r1",zhs_queue:{
    tasks:[{task_id:"1",state:"running",percent:15},{task_id:"2",state:"queued",percent:null}]
  }};
  assert.ok(sameStatusSnapshot(first,JSON.parse(JSON.stringify(first))));
  assert.equal(sameStatusSnapshot(first,{...first,zhs_queue:{tasks:[
    {...first.zhs_queue.tasks[0],percent:16},first.zhs_queue.tasks[1]
  ]}}),false);
  assert.equal(sameStatusSnapshot(first,{...first,state:"stopped"}),false);
  assert.equal(sameStatusSnapshot(first,{...first,zhs_queue:{tasks:[]}}),false);
  assert.ok(sameStatusSnapshot({state:"running",updated_at:"old"},
    {state:"running",updated_at:"new"},new Set(["updated_at"])));
  assert.equal(sameStatusSnapshot({state:"running",updated_at:"old"},
    {state:"error",updated_at:"new"},new Set(["updated_at"])),false);
});



test("large opaque shell surfaces do not spend compositor time on blur for every frame",()=>{
  const css=fs.readFileSync(path.join(__dirname,"../src/ui/foundation.css"),"utf8");
  for(const selector of [".sf-shell .main{",".sf-shell .sf-floating-nav{",".sf-shell .sf-workspace-header{"]){
    const i=css.indexOf(selector);
    assert.ok(i>=0,selector+" should exist");
    const block=css.slice(i,css.indexOf("}",i));
    assert.doesNotMatch(block,/backdrop-filter\s*:/,selector+" should use opaque gradient");
  }
  assert.match(css,/@keyframes sf-zhs-progress-wait\{from\{transform:translateX\(0\)\}/,
    "indeterminate status animation should be compositor-driven, not left/width layout");
});


