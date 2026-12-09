const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const read=name=>fs.readFileSync(path.join(__dirname,"../src",name),"utf8");

test("browser automation no longer hosts media task options",()=>{
  const bridge=read("bridge.ts");
  const panel=read("components/XuexitongAutomationPanel.tsx");
  const css=read("components/XuexitongAutomationPanel.css");

  // 浏览器只做非媒体任务；视频/音频选项与自动播放开关已移除。
  assert.doesNotMatch(panel,/<option value="media">/);
  assert.doesNotMatch(panel,/<option value="video">/);
  assert.doesNotMatch(panel,/<option value="audio">/);
  assert.doesNotMatch(panel,/自动播放视频/);
  assert.match(panel,/<option value="all">全部其它任务<\/option>/);
  assert.match(panel,/<option value="document">仅文档<\/option>/);

  // 本地心跳继续按视频/音频任务点回传进度，前端只展示，不自行推算。
  assert.match(bridge,/export type XuexitongAutomationMedia\s*=/);
  assert.match(bridge,/media\?:XuexitongAutomationMedia\[\]/);
  assert.match(panel,/const media=status\?\.media\?\?\[\]/);
  assert.match(panel,/sf-xxt-media-list/);
  assert.match(panel,/item\.progress/);
  assert.match(panel,/aria-valuenow=\{value\}/);
  assert.match(panel,/mediaDone\}\/\{media\.length\}/);

  // 视频与音频用不同强调色，完成/跳过有明确状态；减少动态效果时不播放过渡。
  assert.match(css,/\.sf-xxt-media-bar>span/);
  assert.match(css,/kind-audio \.sf-xxt-media-bar>span/);
  assert.match(css,/state-done \.sf-xxt-media-percent/);
  assert.match(css,/prefers-reduced-motion:reduce/);

  const heartbeat=read("components/XuexitongHeartbeatPanel.tsx");
  assert.match(heartbeat,/<option value="all">视频 \+ 音频<\/option>/);
  assert.doesNotMatch(heartbeat,/习题（AI 作答）/);
  assert.match(heartbeat,/min=\{1\} max=\{8\} step=\{1\}/);
});

test("parallel chapters each get their own status card and progress bar",()=>{
  const bridge=read("bridge.ts");
  const panel=read("components/XuexitongAutomationPanel.tsx");
  const css=read("components/XuexitongAutomationPanel.css");

  // 后端为每个章节维护独立状态；并发时前端按章节卡片展示，不再共用一个标题。
  assert.match(bridge,/export type XuexitongAutomationChapter\s*=/);
  assert.match(bridge,/chapters\?:XuexitongAutomationChapter\[\]/);
  assert.match(bridge,/concurrency\?:number/);
  assert.match(panel,/const chapters=status\?\.chapters\?\?\[\]/);
  // 章节卡片只显示正在进行的章节；完成/跳过/失败不再占用卡片区。
  assert.match(panel,/const activeChapters=chapters\.filter\(item=>item\.state==="running"\)/);
  assert.match(panel,/activeChapters\.map/);
  assert.doesNotMatch(panel,/chapters\.slice\(0,16\)/);
  assert.match(panel,/sf-xxt-chapter-grid/);
  assert.match(panel,/item\.task_total/);
  assert.match(panel,/sf-xxt-chapter-bar/);
  assert.match(panel,/item\.media_total>0/);
  assert.match(css,/\.sf-xxt-chapter\.state-running/);
  assert.match(css,/\.sf-xxt-chapter\.state-done/);
});
