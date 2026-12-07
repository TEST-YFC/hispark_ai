---
name: hs-workflow-op-development
description: >-
  Orchestrate end-to-end HiSpark.AI MindSpore Lite Micro operator development
  for inference or training (FP32 training): scope, document-first planning,
  implementation, toolchain build, validation and final documentation. Use for
  generic or combined requests to add, adapt, port, support or run operators.
  Explicit source-only, validation-only, documentation-only, build-only or
  flash-only requests go to the corresponding specialist. 中文触发：“生成算子”“适配/新增/支持/移植算子”“训练算子”“反向算子”“完整流程”。
---

# 算子开发工作流

选择一条完整流程，不混用阶段、状态、构建 profile 或验证证据：

| 请求 | 读取并执行 |
|---|---|
| `kind=inference` 或无训练语义的通用算子开发 | [推理开发](references/inference.md) |
| `kind=training` 或涉及训练、反向传播、梯度或参数更新 | [训练开发](training/workflow.md) |

阶段顺序、人工确认、文档门禁和终态由对应分支定义。只做实现、验证或文档时走专项入口；不把完整开发请求降级为专项操作。
