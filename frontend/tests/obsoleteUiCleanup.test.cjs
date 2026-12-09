const test=require("node:test"),assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path");
const src=p=>fs.readFileSync(path.join(__dirname,"..","src",p),"utf8");


test("tasks page and its navigation entry are removed instead of mounting duplicate executors",()=>{
 const app=src("App.tsx");
 const shell=src("ui/AppShell.tsx");
 const from=app.indexOf("const renderPlatformSettings=");
 const to=app.indexOf("const renderPlatformDetail=",from);
 assert.ok(from>0&&to>from);
 const settings=app.slice(from,to);
 assert.doesNotMatch(settings,/<RuntimeTaskList/);
 assert.doesNotMatch(settings,/<LegacyPlaybackPanel/);
 assert.doesNotMatch(settings,/id="platform:(zhidao|yuketang):tasks"/);
 assert.doesNotMatch(settings,/setPage\("tasks"\)/);
 assert.doesNotMatch(app,/renderTasks|page==="tasks"/);
 assert.doesNotMatch(shell,/\{id:"tasks"|label:"学习任务"/);
});
test("orphaned old inline player and route styles are removed",()=>{
 const shell=src("ui/foundation.css"),style=src("style.css");
 assert.doesNotMatch(shell,/sf-inline-settings>\.sf-yuketang-settings-panel/);
 assert.doesNotMatch(shell,/sf-inline-settings>\.sf-zd-player-settings/);
 assert.doesNotMatch(shell,/sf-inline-settings__toggle>svg:last-child\.is-open/);
 assert.doesNotMatch(style,/sf-platform-settings-action\.is-active/);
});
