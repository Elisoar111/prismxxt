# StudyFlow 0.1.1-rc.75

## 本次修复

### 打包后浏览器渲染卡死（关键）
rc.70–rc.74 的免安装/安装包内，Python 侧车由 PyInstaller 打包，它启动系统 Edge 后浏览器进程虽在、
远程调试端口也可访问，但页面始终停在 `about:blank` / `edge://sync-confirmation-dialog/`，
所有 CDP `Runtime.evaluate` 都 `BROWSER_TIMEOUT`，导致：

- 「习题（AI 作答）」报 `BROWSER_TIMEOUT` / 无法答题；
- 应用内扫码登录报「无法启动后台登录」/ `XUEXITONG_QR_UNAVAILABLE`。

定位：同一套启动参数、同一个 Edge 可执行文件，用**源码 python** 启动时页面 `about:blank | complete` 正常，
只有 **PyInstaller 冻结进程** 启动的子 Edge 渲染进程无法完成首帧提交（浏览器级 CDP 命令可用，
页面级会话全部超时）。逐个开关二分后确认：`--no-sandbox` 可恢复冻结环境下的渲染，
`--disable-gpu-sandbox` 与 `--disable-features=RendererCodeIntegrity` 单独都无效。

修复（`src/studyflow/platforms/xuexitong/browser/launcher.py`）：
`runtime_launch_args()` 只在 `sys.frozen` 为真（打包运行）时返回 `("--no-sandbox",)`；
源码运行时保持默认沙箱。自动化浏览器与无头登录浏览器两个启动点都接入该开关。

> 说明：自动化浏览器仍然是独立的系统 Edge/Chrome、独立 StudyFlow 专属 profile、只听回环端口，
> 只是不再启用浏览器自身的进程沙箱——这是唯一能让打包产物在受限 Windows 上真正出画面的办法。
> 用户自己的浏览器配置不受影响。

其余（rc.74 已修）：默认 9333 端口被占用时不再误判为「已启动」，改用操作系统分配的临时端口 +
自持 DevToolsActivePort 校验；页面就绪判定改为等待 `document.readyState === 'complete'` 且 URL 非 about:blank。

## 验证
- Python：`python -m pytest -q` 896 passed / 1 skipped / 30 subtests（含新增 `tests/test_xuexitong_browser_launch.py`）。
- Rust：`cargo test --locked` 通过。
- 前端：`npm test` + `npx tsc --noEmit` 通过。
- 打包产物冒烟：冻结侧车启动浏览器后页面 `complete`（扫码登录页可读）；无头登录二维码可正常获取。

## 未验证
- 真实账号的手机号密码登录、扫码确认需要用户本人操作，未在自动测试中执行。
- AI 答题需要用户在「设置 → AI 答题」配置自己的提供商、模型与密钥后才能实际作答。
