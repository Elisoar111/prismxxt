const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");

const root=path.resolve(__dirname,"../src");
const app=fs.readFileSync(path.join(root,"App.tsx"),"utf8");
const chapters=fs.readFileSync(path.join(root,"components/XuexitongPanels.tsx"),"utf8");

test("the local heartbeat panel is mounted beside browser automation",()=>{
  // 无浏览器刷课与浏览器自动化并列提供，默认进入本地心跳。
  assert.match(app,/import \{XuexitongHeartbeatPanel\} from "\.\/components\/XuexitongHeartbeatPanel"/);
  assert.match(app,/<XuexitongHeartbeatPanel\b/);
  assert.match(app,/本地心跳（无浏览器）/);
  assert.match(app,/studyflow\.xuexitong\.runner/);
  assert.match(app,/<XuexitongAutomationPanel course=\{course\} desktop=\{desktop\}/);
  assert.doesNotMatch(chapters,/<XuexitongHeartbeatPanel\b/);
  assert.doesNotMatch(app,/执行器未接入统一控制前/);
  assert.doesNotMatch(chapters,/心跳执行模块由你自行接入/);
});
