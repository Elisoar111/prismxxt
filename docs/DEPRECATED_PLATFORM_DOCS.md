# 旧平台文档处置建议

> 结论先行：prismxxt已收敛为**只支持超星学习通**。下列文档记录的是已从代码中删除的知到 / 雨课堂 / U校园 平台。**这批改动只加归档说明与处置建议，没有删除任何文件**——删除与否请由维护者决定。

## 一、建议删除（整篇只讲已移除的平台，且不承载现行合规义务）

| 文档 | 为什么建议删 |
| --- | --- |
| `docs/ZHIDAO_MASTERY_HTTP.md` | 整篇是知到 AI 课程掌握度的纯 HTTP 逆向记录（HAR 样本、`secretStr`），对应源码已不存在，读者会被误导为现行能力。 |
| `docs/ZHIDAO_OFFICIAL_PROGRESS.md` | 知到真实课程进度对齐记录，平台已移除。 |
| `docs/ZHIDAO_UI_MIGRATION.md` | 知到 UI 移植过程记录，相关页面已删除。 |
| `docs/ZHS_DETAIL_ONLY_KNOWLEDGE.md` | ZHS 0.1.5 知识点细节行为分析，依赖已移除的 ZHS 运行时。 |
| `docs/ZHS_PROGRESS_RELIABILITY_FIX_20261115.md` | ZHS 进度可靠性修复记录。 |
| `docs/ZHS_RUNTIME_RELIABILITY_REVIEW.md` | ZHS 运行时可靠性评审。 |
| `docs/ZHS_UPSTREAM_SENDER_RELIABILITY.md` | ZHS 上游心跳发送可靠性分析。 |
| `docs/ZHS_VIEW_OPTIONS.md` | ZHS 视图参数记录。 |
| `docs/UCAMPUS_INTEGRATION.md` | 整篇 U校园 5.0 接入现状，平台已移除。 |
| `docs/ORIGINAL_HEARTBEAT_RESTORE.md` | 雨课堂 / 知到原版心跳保留与接入记录；学习通的心跳已在 `XUEXITONG_LOCAL_HEARTBEAT.md` 独立成文。 |
| `docs/LEGACY_COMPATIBILITY.md` | 两张表分别是知到 9 项与雨课堂 6 项接入说明，已无对应代码。 |
| `docs/OCS_STUDYFLOW_BACKGROUND_INTEGRATION_PLAN.md`、`docs/OCS_STUDYFLOW_COMPATIBILITY_AUDIT.md` | OCS 后台集成计划与兼容性审计，服务于已移除的多平台模型。 |
| `docs/LIGHTC_DASHBOARD_REBUILD.md`、`docs/LIGHTC_UI_REVIEW.md` | 早期多平台仪表盘重建与 UI 评审，界面结构已改为单平台三区分区。 |
| `docs/INTEGRATION_AUDIT.md`、`docs/CODE_CLEANUP_AUDIT_2026_11_22.md` | 全仓接入审计与旧代码清理审查，其中绝大部分条目标的是已删除代码。 |
| `docs/superpowers/plans/*zhidao*`（5 篇计划 + 1 篇 spec） | 知到实现的施工计划，已无对应源码。 |

## 二、建议保留但改写（仍含现行有效信息）

| 文档 | 处置 |
| --- | --- |
| `docs/BUILD_WINDOWS.md` | **已改写**为学习通构建与验收清单；保留 Inno Setup、CI、升级与数据保留等仍然有效的部分，并列出尚未清理的构建残留。 |
| `docs/IPC_CONTRACT.md` | **已重写**为真实的 operation 表（只含学习通、题库、更新、条款）。 |
| `docs/MIGRATION.md` | **已改写**为"源码迁移与平台收敛记录"，保留原计划并给出收敛结果表。 |
| `docs/SOURCE_PROVENANCE.md` | 建议保留：仍记录 `legacy/zhidao` 合规材料的来源与许可证义务。需注明该目录已不是可运行功能。 |
| `docs/LICENSE_PROVENANCE.md`、`docs/LICENSE_PROVENANCE.addendum.md`、`docs/licenses/*` | 保留：GPL-3.0 合规义务与安装包携带义务仍然有效。 |
| `docs/TASK_RECOVERY.md` | 断点恢复契约通用，建议保留并补充学习通心跳/自动化的恢复语义。 |
| `docs/UI_FOUNDATION.md`、`docs/UI_LIGHTC_INTERACTIONS.md`、`docs/SETTINGS_LIFECYCLE_ACCEPTANCE.md` | 界面与设置规范仍适用，需删掉"多平台"的表述。 |
| `docs/YANXI_LOCAL_QUESTION_BANK.md` | 保留，但必须写清题库**尚未接入章节测验答题链路**。 |
| `docs/XUEXITONG_*.md`（3 篇） | 保留，是当前平台的正式文档。 |
| `docs/HEARTBEAT_RUNTIME_TASK_FIX_20261115.md` | 需核对：若仍是知到/雨课堂心跳上下文则并入上文删除建议。 |

## 三、发行记录

`docs/RELEASE_CANDIDATE_0.1.1_RC1..RC68.md` 共 68 篇历史发布记录，属不可改写的发行档案，建议整体保留（可在目录说明中标注"多平台时期的历史发行记录"）。
