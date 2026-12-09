---
name: hs-dev-op-implement
description: >-
  Prepare or apply MindSpore Lite Micro operator source changes for HiSpark.AI.
  Use for an explicitly source-only request or when the operator workflow delegates
  implementation. Covers inference source-entry analysis, reuse, seven-layer
  implementation and INT8, and training GradRule, TrainNodeCoder and FP32 gradient
  kernels for FP32 training. Generic or combined requests belong to
  hs-workflow-op-development. 中文触发：“只实现算子”“仅源码”“只实现训练算子”“使用 hs-dev-op-implement”。
---

# 算子源码实现

本入口只处理源码分析、计划和实现；不执行正式文档、测试、固件编译、烧录或板测。

| 请求 | 读取并执行 |
|---|---|
| `kind=inference`；无训练语义的源码请求 | [推理实现](references/inference.md) |
| `kind=training`；训练、反向、梯度或参数更新 | [训练实现](training/implementation.md) |

沿用所选分支的 `mode`、阶段顺序和门禁；父流程传入 `mode=prepare` 或 `mode=apply` 时不得合并或跳过。组合请求交给 `hs-workflow-op-development` 或其训练流程。
