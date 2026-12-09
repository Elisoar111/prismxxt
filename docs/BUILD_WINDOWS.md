# StudyFlow Windows 打包与真实数据验收

> 平台范围：本仓库现在**只支持超星学习通**。知到、长江雨课堂、U校园 的源码、IPC 操作与前端页面已移除；构建与验收清单只针对学习通。

## 兼容性原则

- prismxxt的会话、任务与日志只出现在自己的目录里，**不覆盖、不删除**任何第三方原有的安装目录、旧 EXE 或用户数据。
- 学习通会话存入 Windows 凭据管理器（DPAPI 加密），不写进源码、不写进前端本地存储、不写进操作日志。
- 没有平台确认的进度显示为「暂无服务端确认数据」；本机事件（播放位置、心跳发送记录）不当作平台完成。
- 自动化浏览器使用本机已安装的 Edge/Chrome，配prismxxt专属 profile 与仅回环的调试端口，不读写用户自己的浏览器配置。

## 本地 Windows 11 构建

需要 Python 3.13、Node.js 22、Rust stable、Visual Studio C++ Build Tools。

```powershell
powershell -NoProfile -File .\scripts\build-windows.ps1
```

脚本依次安装已锁定的根目录与前端依赖（统一 `npm ci`）、运行 Python 测试、用 PyInstaller 编译 sidecar、生成本项目图标、执行 `cargo test --locked`，然后由 Tauri 2 的 `beforeBuildCommand` **只构建一次前端**并生成 release 可执行文件（`bundle.active=false`，Tauri 打包器不产出 NSIS），最后由 `scripts/build-inno.ps1` 用 Inno Setup 7 生成安装程序。

输出目录：`src-tauri/target/release/bundle/inno/`

（Tauri 的 WebView2 运行时检查仍保留在安装包里：桌面壳本身是 WebView2 应用。学习通播放器不再依赖任何额外播放器运行时，"WebView2 播放器"随知到一起移除。）

## Inno Setup 7 安装包（本机分发用）

本机实测：**未签名的可执行文件只能在本仓库工作目录内创建目录**，在其他位置（含 `%TEMP%`、`C:\Windows\Temp`、`D:\tmpout`）一律返回 `拒绝访问 (os error 5)`；已签名的 python.exe / PowerShell 不受限制。本机正在运行 `CodexSandboxService.OpenAI.Codex`，这是最可能的拦截者。NSIS 安装包双击后弹出的 "NSIS Error / Error writing temporary file" 与解包时的临时目录被拒属于同一现象；Inno 安装包同样依赖 `%TEMP%` 解包，因此**必须在一个不受该限制的桌面会话里运行**。构建侧的对策：整套构建时把 `TEMP`/`TMP` 指向 `build/tmp`（PyInstaller 自检与 ISCC 都在该目录内工作）。运行期已不受该限制影响：sidecar 用 `--onedir` 目录形式分发（`bin/studyflow-bridge/`），不再像 `--onefile` 那样先解包到 `%TEMP%`——后者的失败现象是 sidecar 一启动就死，桌面壳读到空行并弹出「Python Sidecar 返回无效数据，本次读取已停止」（`BRIDGE_RESPONSE_INVALID`）。安装包自身仍会在 `%TEMP%` 解包，所以安装这一步依旧需要可写的临时目录。Tauri 的 `bundle.active` 已设为 `false`，不再产出 NSIS。 绕过办法（需管理员 PowerShell）：`Stop-Service -Name 'CodexSandboxService.OpenAI.Codex' -Force` 后再双击安装包；或先 `Set-Service -Name 'CodexSandboxService.OpenAI.Codex' -StartupType Disabled` 永久关掉该沙箱服务。构建侧不受影响，因为构建脚本把 `TEMP` 指向工作区。

- 脚本：`packaging/inno/studyflow.iss`（AppId、版本、语言、sidecar 占用重试保护均在其内）。
- 构建：`powershell -File scripts/build-inno.ps1`，默认调用 `D:\Program Files\Inno Setup 7\ISCC.exe`，可用 `-Compiler` 覆盖。
- 产物：`src-tauri/target/release/bundle/inno/StudyFlow-<version>-x64-setup.exe`。
- 安装内容：`studyflow.exe`、`bin/studyflow-bridge/`（PyInstaller 目录，含 `studyflow-bridge.exe`）、`legal/*`、`icon.ico`，以及 `legacy/zhidao/*`——后者是**已移除平台的许可证与源码合规材料**（含 GPL-3.0 全文），不再是可运行功能；开始菜单与可选桌面快捷方式；卸载项写入 HKLM（显示名 "prismxxt StudyFlow"）。
- 权限：`PrivilegesRequired=admin`，安装到 `C:\Program Files\prismxxt StudyFlow`；静默安装（`/VERYSILENT`）必须从已提权或 `-Verb RunAs` 启动，否则 Inno 无法在静默模式提权并以退出码 1 结束。
- 卸载仅删除安装目录内的文件与子目录，不触碰 `%APPDATA%`、`%LOCALAPPDATA%` 下的账号与课程数据。

## GitHub Actions

- `workflow_dispatch` 可手动启动完整 Windows 打包；涉及打包的主分支提交亦可触发构建。
- Python 回归在 Pull Request、主分支 push 和手动触发时运行；主分支 Windows 打包与前端门禁由独立的 Build Windows EXE 工作流负责。
- Pull Request 的 Windows 安装包验收使用 windows-latest：安装、升级、正常退出、卸载以及原始数据保留均需通过。
- 只有工作流实际成功且上传 artifact 后，才能称为"Windows EXE 构建成功"；只有对应 GitHub Release 存在且含可安装产物，才能称为"已发布"。

## 真实验收清单（学习通）

1. 在仅安装prismxxt的全新 Windows 用户环境中，用手机号+密码登录学习通，确认成功提示给出脱敏账号，并且重启软件后仍为已连接（会话来自凭据管理器）。
2. 勾选「记住账号与密码」后点「使用已记住的账号」能再次登录；点「换账号登录」必须清除配置目录 Cookie，旧账号不应串号。
3. 粘贴 Cookie 方式：导入一份有效的手机会话，确认「保存登录会话」成功；导入缺少 `_uid`/`UID` 的内容必须报 `INVALID_XUEXITONG_COOKIE`。
4. `courses.list` 返回真实课程（不是预览假课程）；课程 → 章节 → 任务点逐级可达；无凭据时报 `XUEXITONG_SESSION_MISSING`，会话过期时报 `XUEXITONG_SESSION_EXPIRED`。
5. 自动化：启动浏览器 → 打开课程页 → 开始自动化，确认视频任务点完成后任务卡片出现 `ans-job-finished`；文档任务点滚动到底后同样完成；章节测验与练习（随堂练习先点「开始练习」闸门）在覆盖率达标前不得交卷。
6. 本机心跳：启动心跳后确认任务状态从 `pending` 走到 `succeeded`（服务端回执确认），风控 403 必须显示 `forbidden` 而不是成功。
7. 安装、升级、正常退出、卸载后，`%LOCALAPPDATA%/StudyFlow` 下的设置、凭据与日志不被清空。

## 当前尚未实测的事项

冻结运行时与安装包由 CI 检查，**真实学习通账号的登录、课程读取与任务完成仍需在用户电脑上验收**；离线 CI 不等于平台服务器认证成功。

## 已退役但仍留在仓库的构建残留（待清理）

只改文档的这批改动没有动代码，以下残留仍然存在，请不要依据它们判断"平台还在"：

- `scripts/` 下仍有 `run_zhs_tests.py`、`verify_zhs_mastery.py`、`zhs_mastery_probe.py`（知到时代脚本，已无对应平台代码）。
- `scripts/build-sidecar.ps1` 里仍保留若干 `--*-env-check` 步骤，其中一项用已退役的 `yuketang.settings.get` 探测 `UNKNOWN_OPERATION`，用来证明旧操作确实不再被接受。
- `scripts/test-windows-install.ps1` 的数据保留标记仍包含 `zhidao/` 目录名。
- `packaging/inno/studyflow.iss` 仍打包 `legacy/zhidao/*` 作为合规材料。
- `pyproject.toml` 的 `desktop` 额外依赖仍列出 `zhs==0.1.5`、`keyring`、`websocket-client`；`[project].description` 仍写着四个平台。

以上都应在后续代码清理中处理，文档不宣称它们已经移除。

## 依赖与可重复构建

- Python 依赖与 PyInstaller 构建统一以 `pyproject.toml` 为来源：`scripts/build-windows.ps1` 执行 `python -m pip install -e '.[desktop,dev]'`。
- 前端使用 `frontend/package-lock.json`，Windows 构建、PR CI 与主分支门禁统一 `npm ci`；根目录 `package-lock.json` 同样纳入提交，供 Tauri CLI 使用。
- `tests/test_build_dependency_contract.py` 核对 Python 清单、前端锁文件与三处构建入口；它只保证清单一致，能否安装、打包和保留数据仍由 Windows CI 与实机验收决定。

## 真正的旧版本升级与数据保留验收

- 旧版安装与同版本重装不是一回事：同一临时目录内两次安装同一个 NSIS 只能验证覆盖重装。
- `scripts/fetch-previous-installer.ps1` 依据 `src-tauri/tauri.conf.json` 的 RC 版本解析紧邻的前一 RC，从官方 GitHub Release 下载唯一 x64 安装包并校验 `sha256:` 摘要；不匹配立即失败。PR 与发布两个工作流均先执行此检查。
- `scripts/test-windows-install.ps1` 收到 `STUDYFLOW_PREVIOUS_INSTALLER` 后先安装上一版到独立临时目录，再用当前包执行真实跨版本升级，然后做同版本重装、运行时 IPC 探针、被占用文件阻断、正常 UI 退出与卸载；本地无旧版包时明确标注只检查全新安装与同版本重装。
- 测试前创建随机非敏感保留标记，覆盖 `%LOCALAPPDATA%/StudyFlow` 根目录、`zhidao/`、`question-bank/`、`legacy-logs/`、`updates/`，升级/重装/阻断/卸载后均检查内容不变，最后只清理 CI 自己建立的文件。
- **验收边界**：这只证明安装脚本在受控 CI 用户下不会清空这些目录的测试文件，仍不能代替真实用户的 Windows 凭据管理器、学习通会话、课程缓存与平台服务端数据升级验证。

## 真机验收记录（尚未执行）

| 检查项 | 通过标准 | 状态 |
| --- | --- | --- |
| 真实用户安装/升级 | 启动正常，本地设置与已保存的学习通会话可用；不覆盖第三方目录 | 待验收 |
| 学习通课程浏览 | 当前账号课程、章节、任务点与平台一致；空数据、过期会话显示正确 | 待验收 |
| 登录（手机号/凭据/Cookie） | 三种入口都能得到含 `_uid`/`UID` 的会话；失败码与提示对应 | 待验收 |
| 自动化任务 | 视频、文档任务点完成判定与平台一致；测验未达覆盖率不交卷 | 待验收 |
| 本机心跳 | 服务端回执确认才显示成功；403 显示风控而非成功 | 待验收 |
| 设置与日志 | 焦点返回、取消与保存反馈、筛选、清空确认正确 | 待验收 |
| 缩放及主题 | 100%/125%/150% DPI、最小窗口与深浅主题可读，无异常横向溢出 | 待验收 |
| 托盘及退出 | 窗口恢复、正常退出与本机进程清理正确 | 待验收 |

任何本地状态都不等于平台已确认的学习结果；最终发行仍需独立的发布门禁和真实用户交互验收。
