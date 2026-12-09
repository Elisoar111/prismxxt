# prismxxt

**prismxxt** 是面向个人学习场景的 Windows 桌面客户端，只接入**某平台（xuexitong）**一个平台，使用 React + Tauri 2 界面、平台导航、账号管理与 Python sidecar。

prismxxt 不做"新写一套模拟实现"：学习任务全部发生在用户**已登录的真实某平台会话**里——要么在真实浏览器窗口中通过 Chrome DevTools 协议操作页面，要么由本机 sidecar 生成平台心跳包。平台是否认可，只以平台自己的页面状态与服务端响应为准。

> **平台范围已收敛**：知到（ZHS 0.1.5、官方 WebView2 播放器）、长江雨课堂、U校园 的源码、IPC 操作与前端页面均已移除。`src/studyflow/platforms/` 下只剩 `xuexitong`，bridge 只服务某平台操作。

## 两条执行路径

prismxxt 提供两种互不替代的执行方式，都在本机完成，都没有云端中转：

| 路径 | 做什么 | 在哪启动 |
| --- | --- | --- |
| **浏览器自动化** | 打开真实的课程/章节页，按页面结构播放视频、阅读文档并处理页面内测验 | 平台设置 →「高级管理」的自动化面板，或课程页 |
| **本机心跳** | 只针对视频任务点：用服务端返回的 `dtoken/enc` 参数在本机生成并发送心跳包，不打开播放器 | 课程页的心跳面板 |

两条路径都要求先有可用的某平台会话（见下一节）。

## 登录某平台

登录与连接集中在「学习平台 → 平台设置 → 账号与连接」（前端组件 `XuexitongLoginPanel`）。面板提供两种方式。

### 方式一：手机号 + 密码

prismxxt 用**本机已安装的 Edge 或 Chrome**（找不到 Edge 再找 Chrome）打开某平台登录页——不是另装一个浏览器内核，也不会动用户自己的浏览配置：

- 启动参数带 **prismxxt 专属配置目录**（沿用 `%LOCALAPPDATA%/StudyFlow` 下的专用 profile 目录以保留既有会话）和**仅回环地址的远程调试端口**，因此不会读取、也不会改写用户日常浏览器的登录状态与历史。
- 登录页地址为 `https://passport2.chaoxing.com/login`。点「换账号登录」会走 `force` 分支：先清空该专属 profile 下的浏览器 Cookie 再打开登录页，避免旧会话串号。
- 某平台登录页会**静默丢弃"看起来像自动填充"的值**，所以 prismxxt 用页面自身的输入事件逐字填表，填完后**回读输入框内容校验**，不一致就重填（最多 3 次，间隔 0.6 秒），仍不一致则报 `XUEXITONG_LOGIN_INPUT_REJECTED`。
- 提交前自动勾选页面上的**隐私政策与用户协议**勾选框（未勾选时登录按钮无效）。
- 提交后等待跳转。超时后会读取页面提示：若弹出验证码/安全验证，返回 `XUEXITONG_LOGIN_REJECTED`（原因 `captcha`），此时需要用户自行在浏览器窗口中人工完成，prismxxt 不代解验证码。
- 成功后只把 **chaoxing.com 域下的会话 Cookie 加密保存到 Windows 凭据管理器**（DPAPI）；密码只在内存中存在一次，不写盘、不写日志、不进入操作日志。
- 可选勾选「在 Windows 凭据管理器中记住账号与密码」：手机号与密码会被一起加密保存，下次点「使用已记住的账号」即可一键登录。不勾选则不保存密码。
- 保存前会校验 Cookie：必须包含 `_uid` 或 `UID`，否则视为未登录成功。

### 方式二：粘贴 Cookie

自动化登录失败（页面改版、验证码、网络受限）时的兜底：把浏览器里**已登录某平台**的 Cookie 文本粘贴进来保存即可。prismxxt 会做同样的格式与关键字段校验（长度、键名、必须含 `_uid`/`UID`），通过后加密存入凭据管理器。

- 「保存登录会话」= 粘贴 Cookie 方式保存；「清除」只删除prismxxt 自己保存的凭据，不退出用户浏览器里的某平台。
- 切换或清除会话时，prismxxt 会先停掉上一账号正在运行的心跳/自动化任务；若在时限内停不下来，返回 `XUEXITONG_TASK_STOP_TIMEOUT`，不会带着旧账号继续跑。

### 登录失败码

| 错误码 | 含义与下一步 |
| --- | --- |
| `INVALID_XUEXITONG_LOGIN` | 提交的账号/密码不合法：手机号或账号需 5–64 个字符，密码需 1–128 个字符。检查后重填。 |
| `XUEXITONG_LOGIN_BUSY` | 已有一个登录流程在执行（进程内非阻塞锁）。等它结束后重试，不要连点。 |
| `XUEXITONG_LOGIN_PAGE_UNAVAILABLE` | 登录页没能打开或加载失败（浏览器启动异常、网络不通）。先确认「启动浏览器」可用，再重试。 |
| `XUEXITONG_LOGIN_FORM_UNAVAILABLE` | 页面打开了，但找不到手机号/密码输入框——通常是登录页改版或请求被拦截替换成了其他页面。改用粘贴 Cookie，并反馈该问题。 |
| `XUEXITONG_LOGIN_INPUT_REJECTED` | 填表后回读校验连续 3 次不一致（页面把输入清空了）。改用粘贴 Cookie，并反馈该问题。 |
| `XUEXITONG_LOGIN_REJECTED` | 平台拒绝了这次登录：密码错误、账号需验证，或出现验证码/安全验证。原因可能是 `captcha`（需人工处理）或页面提示文本。 |
| `XUEXITONG_LOGIN_NO_SESSION` | 流程跑完但没有拿到含 `_uid`/`UID` 的某平台会话 Cookie，因此不认为已登录。稍后重试或改用粘贴 Cookie。 |
| `XUEXITONG_CREDENTIAL_STORAGE_FAILED` | Windows 凭据管理器写入失败（权限、服务异常）。此时登录可能成功但会话未保存。 |
| `XUEXITONG_LOGIN_FAILED` | 未归入以上分支的其他失败，UI 只展示公开错误码，不含原始异常。 |
| `BROWSER_NOT_INSTALLED` / `BROWSER_LAUNCH_FAILED` | 本机没检测到 Edge/Chrome（消息为「未检测到 Edge 或 Chrome」），或浏览器进程启动失败。自动化与手机号登录都依赖它。 |

## 界面结构

- **学习平台**：某平台课程浏览与课程详情，进入章节后查看任务点。
- **平台设置**分三个分区：
  - **账号与连接**：手机号密码登录、粘贴 Cookie、已记住的账号、当前账号与连接状态。
  - **平台默认参数**：默认播放速度（0.25–2.0）、并发数（1–4）、跳过已完成任务、完成后复核。保存在本机 JSON，损坏的配置不会被覆盖。这些默认值由本机心跳的执行队列读取（并发即工作线程数、跳过已完成对应断点续跑）；自动化面板里另有自己的播放速度与开关。
  - **高级管理**：浏览器状态（启动/打开课程页/关闭）、自动化面板（播放速度、答题模式、自动播放视频、自动阅读文档、开始/暂停/继续/停止、进度）、本机心跳面板、AI 答题通道设置。
- **全局设置**：题库服务、更新、同意条款等。

课程进度与任务状态来自 status 轮询（`run_id`、当前章节、任务序号与类型、当前 URL、统计：已完成章节/任务/测验/跳过）。暂停、继续、停止都是对正在运行的 worker 的控制指令，不是重新开始。

## 视频与文档任务点

- **视频**：只把 DOM 上 `data-ch-target="1"` 的播放器当作"当前视频"，不会误播章节里的其他视频与预告。播放器会因窗口失焦、切到后台、指针移出画面或平台空闲检测而自行暂停，prismxxt 用宿主循环加页面内保活（300ms 间隔恢复 `play()`）双重兜底；保活不重置播放倍速。
- **完成判定**：只认任务点卡片上的 `ans-job-finished` 类。播放时长只是候选信号，需要确认后才计完成，避免把"播到相似位置"当成看完。多次卡死会重试（seek + play），仍失败则记为 `ERROR_VIDEO_STALLED`。
- **文档**：两种推进方式——内层滚动容器逐步 `scrollTop`（每步 800ms，步数按页面高度计算，12–60 步），或在 frame 内发真实鼠标拖拽（合成事件会被页面忽略，所以走 DevTools 的真实输入事件）。先把 `loading="lazy"` 图片强制改成立即加载，否则"滚动到底"可能是假到底。两种方式都不存在时记为 `unsupported`，留给用户手动完成。

## 章节测验与弹题

- **章节测验/作业**：测验在独立标签页的 iframe 里，prismxxt 逐 frame 定位题目。答案只来自 AI 答题通道，且必须返回**唯一明确的一个选项字母**（或明确的填空文本）才填，否则跳过并计入覆盖率统计。
  - 答题模式 `assist`：只把答案填进页面，**不交卷**，由你检查后自己提交。
  - 答题模式 `auto`：覆盖率达标（不低于 80%）才交卷——低于门槛时宁可留给你，也不把已知错答交上去。只有页面显示成功后，才报告"已提交"。
  - 多选题、选项为图片或字体替换的题一律留给用户处理。
- **视频弹题**：视频播放中弹出的浮层，靠控件存在与否判断流程，不做文字识别。提交后继续按钮（`#videoquiz-continue`）出现才算通过，点击"继续学习"由页面自行恢复播放——prismxxt 不在弹题流程里强行恢复播放。答题模式为 `off`（不处理）/ `assist`（辅助）/ `auto`（自动）。
- **AI 答题通道**：可接入任意 OpenAI 兼容的 `/chat/completions` 接口（接口地址、模型、API Key）。回复不是唯一明确的选项字母时返回"无答案"，**绝不猜 A**。API Key 只保存在本机设置文件，不回显、不进日志。

## 本机心跳（不播视频那条路径）

心跳链路完全在本机进程内：读取加密会话 → 抓取课程的视频任务点 → 用平台的 `dtoken/enc` 参数本地计算并发送心跳 → 并发队列执行（可暂停/恢复）→ 状态留档支持断点续跑 → 写入本机日志中心。

- 心跳地址形如 `https://mooc1.chaoxing.com/mooc-ans/multimedia/log/a/{cpi}/{dtoken}`，`enc` 由 `clazzId/userid/jobid/objectId/playingTime/duration` 等字段计算 MD5。
- 因为 Rust 侧每次 IPC 都会 spawn 一次性子进程，心跳靠一个**常驻的长驻 bridge 进程**维持，守护线程才不会随请求消失。
- 面板状态：`pending / not_started / running / paused / succeeded / failed / stopped / interrupted`；发送结果另有 `confirmed / reported / forbidden(风控 403) / captcha / session_expired / protocol_error / http_error / network_error / invalid_target`。
- **"本机最近记录"不等于平台确认完成**：只有服务端回执确认（`succeeded`/`confirmed`）才算数，其余只是本机事件。

## 题库服务（现状）

全局设置里的题库只提供一个服务（言溪题库），可保存多个 token、选择调用 token、轮换策略（固定 / 轮询）、检测 token 有效性（有效/无效/未知）与余额。

**当前题库还没有接入章节测验的答题链路**：测验的答案只来自 AI 答题通道，`browser/searcher.py`、`tiku.py`、`vision_search.py` 在代码库里仍隔离着（有单元测试），但 `engine.py` / `quiz.py` 都不导入它们。请不要把它当成"自动搜题答题"功能。

## 进度证据与边界

- prismxxt**不用目录计数器猜进度**，章节完成只认页面上 `is_chapter_finished` 这类平台自己的标记。
- 每个任务点最终只会落入四类之一：已完成、留给用户、不支持、出错——不允许"静默跳过"。
- prismxxt 不在 `chaoxing` API 上直接发业务请求绕过页面（心跳路径除外，且只发心跳）；自动化侧全部在用户已登录的浏览器窗口内通过 DevTools 操作。
- 扫码、图形验证码、人脸识别、安全验证、反爬整页接管，prismxxt**只上报不处理**（`BLOCK_LOGIN / BLOCK_VERIFY / BLOCK_NOTICE`），由用户自行完成。
- 本机播放位置、本机心跳发送记录、平台返回回执是不同证据，UI 不会把前两者显示成平台已完成。

## 构建与验收

Windows 本地构建（Python 3.13、Node.js 22、Rust stable、VS C++ Build Tools）：

```powershell
powershell -NoProfile -File .\scripts\build-windows.ps1
```

脚本依次安装锁定的根目录与前端依赖（统一 `npm ci`）、跑 Python 测试、用 PyInstaller 打包 sidecar、生成图标、`cargo test --locked`，最后由 Tauri 的 `beforeBuildCommand` 构建前端并打包 NSIS 安装包，输出在 `src-tauri/target/release/bundle/nsis/`。

本机若因 `%TEMP%` 权限导致 NSIS 初始化失败，可用 Inno Setup 7 打包：

```powershell
powershell -NoProfile -File .\scripts\build-inno.ps1
```

**CI 构建成功不等于真实平台验收成功。** 正式发布前仍需在干净 Windows 环境用真实账号验证：登录某平台、课程/章节/任务点读取、视频与文档任务推进、章节测验覆盖率门槛、心跳回执、安装/升级/卸载与本地数据保留。

## 本地 IPC 契约

Rust 每次请求启动一次 `bin/studyflow-bridge/studyflow-bridge.exe`，按行读写 JSON（`{"id","version":1,"operation",...}`），无对外监听端口；Rust 侧维护 `fail-closed` 操作白名单，未知操作返回 `UNKNOWN_OPERATION`，`version != 1` 返回 `UNSUPPORTED_VERSION`。响应只含公开错误码，不输出 Cookie、Session ID 或原始异常。完整操作表见 [本地 IPC 契约](docs/IPC_CONTRACT.md)。

## 文档

- [Windows 打包与验收](docs/BUILD_WINDOWS.md)
- [本地 IPC 契约](docs/IPC_CONTRACT.md)
- [某平台本机心跳：包结构与 enc 算法](docs/XUEXITONG_LOCAL_HEARTBEAT.md)
- [某平台心跳接线](docs/XUEXITONG_HEARTBEAT_INTEGRATION.md)
- [某平台只读接入验收](docs/XUEXITONG_READONLY_ACCEPTANCE.md)
- [题库服务（言溪）说明](docs/YANXI_LOCAL_QUESTION_BANK.md)
- [更新与镜像](docs/cloud-updates.md)、[更新镜像清单](docs/update-mirrors.md)
- [旧平台文档处置建议](docs/DEPRECATED_PLATFORM_DOCS.md)

## 上游与许可证

- 界面设计参考 LightC-UI；prismxxt 保留自己的实现，只借用设计思路，不把设计参考当作本项目业务代码。
- 已移除的知到相关材料（含 ZHS 上游 GPL-3.0 全文）仍随安装包以合规材料形式保留在安装目录的 `legacy/zhidao` 下；这部分**不再是可运行功能**。
- 本项目不代表某平台官方产品。

## 使用须知

prismxxt 只在你自己的账号与已选课程范围内执行任务，是否使用、用在哪些课程由你决定，请遵守学校与平台的学习规范。任何本机状态都不等于平台已确认的学习结果。
