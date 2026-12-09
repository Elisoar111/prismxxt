# 源码来源与合规记录

> prismxxt现在只支持超星学习通。下列第三方材料**已不是可运行功能**，只作为许可证与来源记录保留在仓库与安装包中。

## 知到（已移除的平台）

- 上游仓库：`07xh/zhidao-assistant`，上游为 GPL-3.0。
- 上游材料仍保留在 `legacy/zhidao/`（`LICENSE-GPL-3.0.txt`、`SOURCE.md`、官方播放器脚本、ZHS 相关 Python 脚本等），并由 Inno 安装脚本以**合规材料**形式随包携带到安装目录的 `legacy/zhidao`。
- prismxxt代码中**不再有** `src/studyflow/platforms/zhidao/`：知到登录、课程、播放器与掌握度接入已全部删除，不再提供任何知到功能。
- GPL-3.0 的分发义务（随附完整许可证与对应来源）继续履行；删除 `legacy/zhidao/` 前必须先处理这项合规义务。

## 长江雨课堂（已移除的平台）

- 上游仓库：`07xh/yuketang-heartbeat`；保留材料位于 `legacy/yuketang/`（`main.py`、`exe_entry.py`、`requirements.txt` 等）。
- `src/studyflow/platforms/yuketang/` 已删除，prismxxt不再配置雨课堂会话、不再执行原版脚本，bridge 也没有任何 `yuketang.*` 操作（调用会返回 `UNKNOWN_OPERATION`）。
- 保留的文件仅为历史与合规留档；如不再需要，应在确认许可证与来源记录后可整体移除。

## 学习通（当前唯一平台）

- `src/studyflow/platforms/xuexitong/` 为prismxxt自有实现，通过用户自己的学习通会话操作页面（DevTools 协议）或按平台参数计算心跳，不包含第三方项目的复制代码。
- 会话存 Windows 凭据管理器（DPAPI 加密）；Cookie、密钥与 HAR 一律不得提交。

## UI

- 用户提供的 `LightC-UI-源码-2.18.3.zip` 已重新取得并审查，归档 SHA-256：`bb6d3c4d48ea0d8787a29234689c32ec4a1c91d85fd03df7372e3bb3519ef3ae`。
- 其 LICENSE 为 LightC Source Available License v1.0：允许查看、学习及非商业研究/修改，但限制将修改版作为独立、改名产品发布，以及分发相应二进制或安装包。
- StudyFlow 是独立公开项目并生成自己的 Windows 安装包，因此没有把 LightC 的组件、资源或源码片段复制进仓库；现有界面为独立实现。源码级复用需先取得权利人书面许可。

## 验收规则

- 不使用模拟课程数据宣称真实平台可用。
- 正式安装包只从 StudyFlow 构建，不覆盖任何第三方原有安装目录。
- 登录凭据、Cookie、HAR 与本地缓存不得提交。
