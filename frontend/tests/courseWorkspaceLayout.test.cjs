const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const read=name=>fs.readFileSync(path.join(__dirname,"../src",name),"utf8");
const app=read("App.tsx");
const css=read("ui/foundation.css");
test("course workspace has one compact content heading and a back action",()=>{
 const workspace=app.slice(app.indexOf("const renderCourseWorkspace="),app.indexOf("const activeSelectedCourse="));
 assert.match(workspace,/className="sf-course-context"/);
 assert.match(workspace,/<h2 title=\{course.title\}>\{course.title\}<\/h2>/);
 assert.match(workspace,/className="secondary sf-course-back"/);
 assert.doesNotMatch(workspace,/sf-course-playback-heading/);
 assert.match(css,/\.sf-course-context\{display:flex/);
 assert.match(css,/\.sf-course-context\{flex-basis:100%/);
});
test("the single catalog panel keeps the resource heading and course-specific identity",()=>{
 const workspace=app.slice(app.indexOf("const renderCourseWorkspace="),app.indexOf("const activeSelectedCourse="));
 assert.equal((workspace.match(/title="课程章节与资源"/g)||[]).length,1);
 assert.ok(workspace.includes('key={"xuexitong-catalog:"+course.course_id}'));
 assert.ok(workspace.includes('id={scope+"chapters"}'));
});
test("the chapter catalog is a right sidebar that can be hidden",()=>{
  const workspace=app.slice(app.indexOf("const renderCourseWorkspace="),app.indexOf("const activeSelectedCourse="));
  assert.match(app,/const \[courseCatalogOpen,setCourseCatalogOpen\]/);
  assert.match(workspace,/className="sf-course-catalog"/);
  assert.match(workspace,/hidden=\{!courseCatalogOpen\}/);
  assert.match(workspace,/className="secondary sf-course-catalog-action"/);
  assert.match(workspace,/className="sf-course-catalog-backdrop"/);
  assert.match(css,/sf-course-workspace\.sf-catalog-open \.sf-course-body\{/);
  assert.match(css,/\.sf-shell \.sf-course-catalog\{/);
});
