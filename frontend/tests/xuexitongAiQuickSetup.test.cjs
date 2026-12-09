const test=require("node:test"),assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path");
const source=file=>fs.readFileSync(path.join(__dirname,"..","src",file),"utf8");

test("AI quiz setup keeps the everyday path to one pasted key",()=>{
 const panel=source("components/XuexitongAiSettingsPanel.tsx");
 assert.match(panel,/一键使用/);
 assert.match(panel,/免获取模型/);
 assert.match(panel,/const quickSave=async\(\)/);
 assert.match(panel,/enabled:true,notice:preset\.label/);
 assert.match(panel,/aria-label=\{aiQuickPreset\.label\+" API Key"\}/);
 assert.doesNotMatch(panel,/保存 AI 设置<\/button>/);
});

test("model discovery merges results and falls back to preset models",()=>{
 const panel=source("components/XuexitongAiSettingsPanel.tsx");
 assert.match(panel,/const matchingPreset=/);
 assert.match(panel,/已合并到模型目录/);
 assert.match(panel,/已填入 "\+matchingPreset\.label\+" 的/);
 assert.match(panel,/填入预置模型/);
 assert.doesNotMatch(panel,/remoteModels/);
 assert.doesNotMatch(panel,/选择要添加的模型/);
});

test("provider id is optional and auto-derived",()=>{
 const panel=source("components/XuexitongAiSettingsPanel.tsx");
 assert.match(panel,/内部标识（可选）/);
 assert.match(panel,/留空自动生成/);
 assert.match(panel,/const suggestProviderId =/);
 assert.match(panel,/suggestProviderId\(aiEditor\.label,baseUrl/);
});
