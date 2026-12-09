const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const read=file=>fs.readFileSync(path.join(__dirname,"..","src",file),"utf8");

test("home lists real recently viewed courses instead of the first synced page",()=>{
  const app=read("App.tsx");
  const section=app.slice(app.indexOf("const recentCourseList="),app.indexOf("const renderCourseWorkspace="));
  assert.match(app,/const RECENT_COURSES_KEY="studyflow\.courses\.recent"/);
  assert.match(app,/setRecentCourses\(previous=>\[/);
  assert.match(section,/<h3>最近浏览<\/h3>/);
  assert.match(section,/recentCourseList\.map\(course=>/);
  assert.match(section,/暂无最近浏览的课程/);
  assert.doesNotMatch(section,/courses\.slice\(0,4\)/);
});
