# 算子问题修复报告模板

```markdown
# 算子问题修复报告

## 1. 问题与范围
- ticket / run_id：
- 入口：问题单 / 手动 converter 命令
- 通路：推理 FP32 / 推理 INT8 / 训练 FP32
- 代码仓、分支、commit、工作区状态：
- 执行环境、converter/toolkit 指纹：

## 2. 故障分层
| 层级 | 状态 | 命令/cwd/退出码 | 证据 |
|---|---|---|---|
| TOOLCHAIN_BUILD | PASS/FAIL/NOT_RUN/BLOCKED | | |
| MODEL_CONVERT | PASS/FAIL/NOT_RUN/BLOCKED | | |
| GENERATED_PROJECT_BUILD | PASS/FAIL/NOT_RUN/BLOCKED | | |
| HOST_NUMERICAL | PASS/FAIL/NOT_RUN/BLOCKED | | |
| BOARD_NUMERICAL | PASS/FAIL/NOT_RUN/BLOCKED | | |
| TRAINING_NUMERICAL | PASS/FAIL/NOT_RUN/BLOCKED | | |

## 3. 根因
- 一句话原因：
- 证据链：报错 → 生成代码 → 模板/算子源码 → 共享路径：
- 影响算子、模型、通路和平台：

## 4. 用户确认与修复
- 用户确认原文/证据路径：
- 调用的实现 Skill 和 `mode`：
- 允许修改文件：
- 修改文件及前后行为：
- 为什么改这里、为什么不是其他层：
- 修复前后源码/工具包指纹：

## 5. 回归结果
- 调用的验证入口、`verification_kind`、验证范围及下游汇总路径：

| 门禁 | 适用范围 | 状态 | case 数 | 证据 |
|---|---|---|---:|---|
| ORIGINAL_CASE_REGRESSION | | | | |
| OP_SCOPE_REGRESSION | | | | |
| SHARED_PATH_REGRESSION | | | | |
| CROSS_PATH_REGRESSION | | | | |
| TARGET_REGRESSION | | | | |

## 6. 未验证项与风险
- 项目：
- 状态和原因：
- 恢复条件/重跑命令：

## 7. 最终结论
- FIX_RESULT：PASS / FAIL / INCOMPLETE / BLOCKED / NOT_RUN
- 不能用未执行项替代通过；不能用局部 target 结果代替全量结果。
```
