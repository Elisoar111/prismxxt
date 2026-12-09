const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");

const read=name=>fs.readFileSync(path.join(__dirname,"..","src",name),"utf8");

test("学习平台中间页已移除，侧栏直接进入某平台",()=>{
  const app=read("App.tsx");
  const shell=read("ui/AppShell.tsx");
  assert.doesNotMatch(app,/renderPlatforms/);
  assert.doesNotMatch(app,/page==="platforms"/);
  assert.doesNotMatch(app,/setPage\("platforms"\)/);
  assert.doesNotMatch(shell,/"platforms"/);
  assert.match(shell,/\{id:"platform-xuexitong",label:"某平台",icon:BookOpen\}/);
  assert.doesNotMatch(shell,/sf-platform-nav/);
});
