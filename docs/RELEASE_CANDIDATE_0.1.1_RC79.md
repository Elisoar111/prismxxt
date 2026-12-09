# StudyFlow 0.1.1-rc.79

本版在 rc.78 的基础上，修复了「习题 AI 作答仍跳到登录页」的问题，并适配了学习通新版课程页。

## 修复

- **登录态注入（核心）**：自动化浏览器使用一次性隔离 profile，用户在主窗口登录后该 profile 仍可能未登录。
  现在启动时会把「软件内已保存的登录态」直接注入该 profile（新增 `session_handoff.inject`，不再依赖磁盘 handoff 的严格绑定校验），
  验证 `_uid/UID + fid` 落地后再进入课程，日志「已把保存的登录状态载入自动化浏览器」。
- **新版课程页（fanyav3）**：课程入口已迁移到 `mooc2-ans.chaoxing.com/mooc2-ans-vue/fanyav3`，
  放开了课程/学习页 URL 识别（`_STUDY_URL_RE`/`_STUDY_URL_RE_TOP`），登录态识别增加 `mooc2-ans` 判定。
- **章节目录**：进入课程时先加载课程首页以获得章节目录，避免直接进入章节学习页导致目录 frame 被替换、报「课程中没有可读章节」。
- **注入口径**：仅覆盖「软件内已保存的登录态」。若用户只在弹出的浏览器窗口登录而软件没有保存会话，仍会提示登录。

## 构建

- 安装版：`src-tauri/target/release/bundle/inno/StudyFlow-0.1.1-rc.79-x64-setup.exe`
- 免安装：`src-tauri/target/release/bundle/portable/StudyFlow-0.1.1-rc.79-portable-x64.zip`
