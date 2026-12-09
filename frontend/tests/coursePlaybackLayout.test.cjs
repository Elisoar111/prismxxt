const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const read=file=>fs.readFileSync(path.join(__dirname,"..","src",file),"utf8");

test("course detail opens on playback controls without a fold gate",()=>{
  const app=read("App.tsx");
  const part=app.slice(app.indexOf("const renderCourseWorkspace="),app.indexOf("const activeSelectedCourse="));
  assert.match(part,/aria-label=\{course\.title\+" · 课程工作台"\}/);
  assert.match(part,/<section className="sf-course-playback-stage" aria-label="任务模块状态">/);
  assert.doesNotMatch(part,/id=\{scope\+"runtime"\}/,"running player must not be hidden behind a fold");
  assert.match(part,/<XuexitongHeartbeatPanel\b/);
  assert.match(part,/本地心跳（无浏览器）/);
  assert.match(part,/<XuexitongAutomationPanel course=\{course\} desktop=\{desktop\}/);
  assert.match(part,/className="sf-course-catalog"/);
  assert.match(part,/title="课程章节与资源"/);
  assert.match(part,/<XuexitongCourseDetailPanel key=\{"xuexitong-catalog:"\+course\.course_id\}/);
  assert.doesNotMatch(part,/sf-course-run-log/,"run log is rendered inside the automation panel");
});

test("local heartbeat and browser automation share one run card",()=>{
  const app=read("App.tsx");
  const part=app.slice(app.indexOf("const renderCourseWorkspace="),app.indexOf("const activeSelectedCourse="));
  assert.doesNotMatch(part,/sf-course-run-switch/);
  assert.doesNotMatch(part,/courseRunMode/);
  assert.doesNotMatch(part,/id=\{scope\+"run-local"\}/);
  assert.match(part,/id=\{scope\+"run-heartbeat"\}/);
  assert.match(part,/className="sf-course-run-panel" id=\{scope\+"run-browser"\}/);
  assert.match(read("ui/foundation.css"),/\.sf-course-run-panel\+\.sf-course-run-panel\{/);
  assert.doesNotMatch(part,/浏览器自动化（高级）/,"browser automation must not sit in a separate fold");
});

test("course toolbar keeps only the chapter toggle; logs live at the bottom",()=>{
  const app=read("App.tsx");
  const part=app.slice(app.indexOf("const renderCourseWorkspace="),app.indexOf("const activeSelectedCourse="));
  const catalog=part.indexOf("sf-course-catalog-action");
  assert.ok(catalog>0);
  assert.doesNotMatch(part,/sf-course-logs-action/);
  assert.doesNotMatch(part,/sf-course-settings-action/);
});

test("platform management toolbar is hidden only while viewing a selected course",()=>{
  const app=read("App.tsx");
  const css=read("ui/foundation.css");
  assert.match(app,/!selected&&<div className="sf-platform-toolbar actions"/);
  assert.match(css,/\.sf-shell \.sf-course-playback-stage\{/);
  assert.match(css,/\.sf-shell \.sf-course-playback-stage \.legacy-playback-panel\{/);
});
