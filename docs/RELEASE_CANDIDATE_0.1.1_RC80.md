# StudyFlow 0.1.1-rc.80

本版在 rc.79 的基础上，修复了「学习检测等测验任务点无法识别、导致不答题」的问题，并新增「把抓取到的题目导出为 Markdown（含图片）」的能力。

## 修复

- **任务点识别（核心）**：学习通的「学习检测 / 章节测验 / 随堂练习」等答题任务点在卡片懒加载（iframe 仍为 about:blank）、
  或上一个文档任务点的卡片仍残留在视口内时，会被误判成 unknown / document 而被跳过、不算完成。
  现在任务点标签（如「2学习检测」）作为答题类任务点的权威依据：
  在任务点标签表里补充「学习检测 / 检测」关键词（归为测验），并让 `task_tabs()`、`current_task_kind()` 优先采信标签，
  不再被残留卡片或未加载的 iframe 干扰。引擎日志会显示「正在作答：2学习检测」。
- **习题标签切换（补充）**：切换任务点改为优先调用学习通页面的 `changeDisplayContent`，模拟点击只作为回退；
  切换后若 cards 的 `num=` 与激活标签都未变化，会明确报错，而不是继续扫描上一个任务点后误报「没有题目」。

## 新增

- **题目导出为 Markdown**：作答前把当前测验/练习的题目抓取为 Markdown 文件，保存到**软件安装目录**下的
  `StudyFlow题目/<课程>/<章节>/题目-<时间戳>.md`，包含每题题型、题干、选项、以及 StudyFlow 的选择。
  这样即使 AI 判定失败，也能人工核对、留档。
- **题目图片也一并抓取**：题目/选项里若有图片，会下载到同目录并以 `![](...)` 引用；下载失败则写入图片 URL。
- **字体加密题**：题干被学习通字体替换（font-cxsecret / CXChineseQuote）时，Markdown 中标注「原文字形（勿直接阅读）」，
  并保留随附图片，AI 以图片为准作答。

## 构建

- 安装版：`src-tauri/target/release/bundle/inno/StudyFlow-0.1.1-rc.80-x64-setup.exe`
- 免安装：`src-tauri/target/release/bundle/portable/StudyFlow-0.1.1-rc.80-portable-x64.zip`
