# StudyFlow 本地 IPC 契约 v1（Tauri 2 + Python）

Rust 桌面壳用固定路径启动随安装程序打包的 `bin/studyflow-bridge/studyflow-bridge.exe`。输入输出都是每行一个 JSON，每个请求使用独立进程。无对外 HTTP 监听端口。

> **只服务超星学习通。** 知到（ZHS）、长江雨课堂、U校园 的操作已从 dispatch 与 Rust allow-list 中删除，再调用会返回 `UNKNOWN_OPERATION`。

示例请求：

```json
{"id":"test-1","version":1,"operation":"platform.status"}
```

## 操作表

### 基础

| 操作 | 输入 | 返回 |
| --- | --- | --- |
| `ping` | 无 | `{version:1, service:"studyflow"}` |
| `platform.status` | 无 | 固定单个平台：`[{platform:"xuexitong", connected, message}]` |
| `studyflow.consent.status` / `studyflow.consent.accept` | 无 | 首次使用条款状态与记录 |

### 课程与章节

| 操作 | 输入 | 返回 |
| --- | --- | --- |
| `courses.list` | `platform`（必须是 `xuexitong`，否则 `UNKNOWN_PLATFORM`） | 真实课程记录；平台未就绪 `PLATFORM_NOT_READY` |
| `xuexitong.chapters.list` | `course_id` | 章节列表 |
| `xuexitong.quiz.answer` | mode? (`assist`/`auto`) | 一次性回答当前已打开的学习通页面：不启动浏览器、不导航、不提交学习进度，返回 mode/status/answered/total/reason。先走选择器引擎；只有页面读不出题（`no_questions`/`answer_failed`/`no_confident_answer`/`ai_unavailable`）时才交给视觉智能体（`agent/`，受步数与时间预算约束、遇「开始练习」会先点开），走智能体时额外返回 `fallback: "agent"` |
| `xuexitong.course.pending` | `course_id` | 只读剩余任务统计：`source: "course_counter"` 是学习通课程进度的精确差值；`source: "chapter_scan"` 仅为有界探测下限（`truncated: true`），其中 `tasks` 最多 20 项，不限定 `pending` 下限。另返回 `checked_chapters`、`pending_chapters`（官方统计时为 `null`）及 `errors`。 |
| `xuexitong.chapter.tasks` | `course_id`, `chapter_id` | 该章任务点 |

`course_id` 必须是 `<数字>:<数字>:<数字>`（各段 1–24 位），`chapter_id` 必须是纯数字，否则按非法参数拒绝。

### 会话与登录

桌面界面使用独立的 Tauri 原生命令 `studyflow_official_login_open`、`studyflow_official_login_poll`、`studyflow_official_login_cancel`。它们只接受主窗口调用；打开的私有 WebView2 固定指向学习通官方页面，不授予远程页面应用权限。用户本人完成验证后，原生层才从固定的官方域名读取会话并通过私有侧车 IPC 核实身份；前端只得到尝试编号、状态和账号摘要，不接收密码或会话 Cookie。

| 操作 | 输入 | 返回 |
| --- | --- | --- |
| `xuexitong.session.login` | `phone`, `password`, `remember`, `force` | 手机号+密码登录；`force` 先清 Cookie 再登录 |
| `xuexitong.session.login.saved` | 无 | 用凭据管理器里记住的账号密码再登录 |
| `xuexitong.session.configure` | `cookie` | 校验并加密保存粘贴的 Cookie |
| `xuexitong.session.clear` | 无 | 删除prismxxt保存的会话 |
| `xuexitong.session.account` | 无 | `{remembered, phone(脱敏), connected, uid, display_name, avatar_url}` |
| `xuexitong.session.profile` | `refresh`(可选布尔) | 读取缓存的页头姓名与头像；`refresh` 为真时回到已登录页面重新抓取 |
| `xuexitong.session.qr.start` | 无 | 后台打开平台登录页，返回 `{state:"pending", image:"data:image/png;base64,…", attempt_id}` |
| `xuexitong.session.qr.poll` | `attempt_id` | 轮询指定尝试，回显 `attempt_id`；`pending` 带二维码，`confirmed` 带账号，`expired` 需刷新 |
| `xuexitong.session.qr.cancel` | `attempt_id` | 仅取消对应尝试，返回 `{cancelled: boolean}` |

- 手机号与扫码均在隔离的无窗口环境运行，仍需本机有 Edge 或 Chrome。扫码尝试 3 分钟后停止；切换方式、退出、取消或刷新也回收旧尝试。
- 登录失败返回 `INVALID_XUEXITONG_LOGIN`、`XUEXITONG_LOGIN_REJECTED`、`XUEXITONG_LOGIN_PAGE_UNAVAILABLE`、`XUEXITONG_LOGIN_FORM_UNAVAILABLE`、`XUEXITONG_LOGIN_INPUT_REJECTED`、`XUEXITONG_LOGIN_BUSY`、`XUEXITONG_LOGIN_NO_SESSION`、`XUEXITONG_LOGIN_CAPTCHA_REQUIRED` 等公开码；遇平台验证可改用学习通 App 扫码，不尝试绕过验证。
- Cookie 非法：`INVALID_XUEXITONG_COOKIE`（必须含 `_uid` 或 `UID`，长度与键名受校验）；存储失败：`XUEXITONG_CREDENTIAL_STORAGE_FAILED`。
- `configure` / `clear` 会先停掉上一账号正在运行的任务；停不下来返回 `XUEXITONG_TASK_STOP_TIMEOUT`。

### 平台参数

| 操作 | 输入 | 返回 |
| --- | --- | --- |
| `xuexitong.settings.get` / `xuexitong.settings.save` | 无 / `settings` | `{playback_speed(0.25–2.0), concurrency(1–8), skip_completed, verify_after_run}` |

### 浏览器与自动化

| 操作 | 输入 | 返回 |
| --- | --- | --- |
| `xuexitong.browser.status` | 无 | `{running, port, url, browser, profile_dir, installed, message}` |
| `xuexitong.browser.launch` | 无 | 启动本机 Edge/Chrome（prismxxt专属 profile、回环调试端口） |
| `xuexitong.browser.open` | `url` | 在受控窗口打开课程页，仅允许 `https` + `chaoxing.com` 及其子域 |
| `xuexitong.browser.close` | 无 | 关闭受控浏览器 |
| `xuexitong.automation.start` | `course_id`、`chapter_id` 可选、`options`（`playback_speed` 1–4、`quiz_mode`=off/assist/auto、`task_mode`=all/document/quiz） | 启动自动化，返回 `run_id`；浏览器只处理文档、测验等非媒体任务，视频/音频固定由本地心跳执行；`task_mode=quiz` 只做章节测验与练习，缺少可用 AI 配置时不会启动；已有运行返回 `XUEXITONG_AUTOMATION_RUNNING` |
| `xuexitong.automation.status` | 无 | `run_id/state/course_id/task_mode/course_title/chapter_title/task_index/task_total/task_kind/task_progress/current_url/started_at/finished_at/message/error/stats` |
| `xuexitong.automation.pause` / `.resume` / `.stop` | `run_id` | 只控制匹配的运行；旧 ID 返回 `XUEXITONG_RUN_ID_MISMATCH` |
| `xuexitong.automation.logs` | `limit`（1–500） | `run_id` 与该运行的日志 `entries` |

浏览器错误码：`BROWSER_NOT_INSTALLED`、`BROWSER_LAUNCH_FAILED`。带账号密码的 URL 一律拒绝。

### 本机心跳

| 操作 | 输入 | 返回 |
| --- | --- | --- |
| `xuexitong.heartbeat.start` | `course_id` 等 | 启动本机心跳任务 |
| `xuexitong.heartbeat.status` | 无 | 任务状态（`pending/not_started/running/paused/succeeded/failed/stopped/interrupted`）与发送结果（`confirmed/reported/forbidden/captcha/session_expired/protocol_error/http_error/network_error/invalid_target`） |
| `xuexitong.heartbeat.pause` / `.resume` / `.stop` | `run_id` | 控制心跳任务；`stop` 在 Rust 侧属 graceful 关闭，用于 worker 回收 |
| `xuexitong.heartbeat.logs` | `limit` | 心跳日志 |

心跳由常驻的 JSONL bridge 进程承载（Rust 普通 IPC 每次 spawn 子进程，守护线程会随之消失）。

### AI 答题通道

| 操作 | 输入 | 返回 |
| --- | --- | --- |
| `xuexitong.ai.settings.get` / `.save` | 无 / `settings: {enabled, provider_id, model, providers[]}` | 多提供商 AI 配置；非法 `XUEXITONG_AI_INVALID`、存储不可写 `XUEXITONG_AI_STORAGE_FAILED`、不可读 `XUEXITONG_AI_UNAVAILABLE` |
| `xuexitong.ai.models.list` | `provider: {id, base_url, protocol?, api_key?}` | 请求提供商的 OpenAI 兼容 `GET /models`（不跟随重定向），只返回 `{models: string[]}`，最多 200 个；不保存当前草稿 |

`providers` 每项为 `{id, label, base_url, protocol, models[], api_key}`：`id` 须匹配 `^[a-z][a-z0-9_-]{0,31}$`，最多 12 个提供商，每个最多 20 个模型，`base_url` 必须是 https，`protocol` 只支持 `openai`（OpenAI Chat Completions）。`api_key` 省略或留空时，只使用同 ID、同 API 地址、同协议的已保存密钥；模型目录查询与设置回包不会返回密钥。

返回体固定包含 `{enabled, provider_id, model, has_api_key, providers[], presets[]}`：`has_api_key` 只报"有没有"，**密钥永不回传**；`presets` 是只读内置模板（目前只有 DeepSeek：`https://api.deepseek.com`，模型 `deepseek-flash` / `deepseek-v4-pro` / `deepseek-v4-flash`），用户添加后才会落盘成 provider。

旧版单接口配置（`base_url` + `model` + `api_key`）仍然接受：升级时自动迁移成一个 id 为 `custom` 的提供商，密钥不丢。

API Key 只保存在本机设置文件（`%LOCALAPPDATA%\StudyFlow\*.json`，0600），不回显、不入日志。

### 题库服务

| 操作 | 输入 | 返回 |
| --- | --- | --- |
| `questionbank.providers` | 无 | 已支持的服务（当前只有 `yanxi`） |
| `questionbank.tokens.list` / `.add` / `.select` / `.remove` / `.import` | token 相关 | token 管理与导入 |
| `questionbank.tokens.rotation` | `fixed` / `round_robin` | 轮换策略 |
| `questionbank.tokens.check` | 无 | 有效性（`valid/invalid/unknown`）与余额 |
| `questionbank.query` | `question` | 题库查询结果 |

**注意**：章节测验的答题链路目前**没有**调用题库，题库只提供设置、token 与查询能力。

### 更新

| 操作 | 输入 | 返回 |
| --- | --- | --- |
| `updates.settings.get` / `updates.settings.save` | 无 / 设置 | 更新偏好 |
| `updates.check` / `updates.download` / `updates.changelog` / `updates.latest` / `updates.sources` | 视操作而定 | 检查、下载、更新说明、最新版本与镜像源 |

## 约束

- Rust 限制操作白名单、输入大小与 sidecar 路径；UI 不能执行任意 shell 命令。未知操作 `UNKNOWN_OPERATION`，`version != 1` 为 `UNSUPPORTED_VERSION`，单行上限 600000 字符。
- 响应只提供公开错误码，不输出原始异常、Session ID、Cookie 或网络 URL。
- 会话只接受当前用户主动提供或主动登录得到的凭据，存放在 Windows 凭据管理器（DPAPI）。
- Python 子进程 stdout 只用于 JSON 协议，业务日志不得混入。
- 课程进度只有真实平台返回才可展示；未知为 `null`。不存在假登录或假课程。
