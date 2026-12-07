# HiSpark.AI Skills

本目录存放 HiSpark.AI 项目专用的 **AI Agent Skills**。每个子目录是一个独立的 skill，遵循 `SKILL.md` 约定（YAML frontmatter `name` / `description` + 正文），可被支持该约定的 coding agent 按语义匹配触发或显式调用，用于把项目特定的算子开发/验证流程整理成可复用、可检视的工作规范。

## Skills 一览

子目录命名遵循 `hs-<阶段/角色>-<对象>` 约定，`hs` 即 HiSpark，前缀同时指示该 skill 在算子交付生命周期中的阶段。

| 目录 | 阶段 | 状态 | 用途 | 典型触发 |
| ---- | ---- | ---- | ---- | ---- |
| `hs-workflow-op-debug` | 工作流 | 已落地 | 定位算子问题和 converter 失败，确认修复范围后委托实现和回归 | "问题单定位"、"converter 转换失败"、"算子回归" |
| `hs-workflow-op-development` | 工作流 | 已落地 | 默认串联算子实现、Host 测试、文档、固件构建、可选烧录与板测 | "适配算子"、"新增算子"、"支持算子"、"port operator" |
| `hs-workflow-train-op-development` | 工作流 | 已落地 | 串联训练反向算子的设计文档、GradRule/TrainNodeCoder/fp32_grad 实现、Host 训练矩阵、固件构建、可选烧录与板端验证、验证文档 | "训练算子"、"反向算子"、"backward op"、"GradRule" |
| `hs-design-op-manual` | 设计 | 已落地 | 基于冻结事实生成推理和训练算子的设计文档、验证文档及事实审计 | "只生成算子文档"、"算子规格文档" |
| `hs-dev-op-implement` | 开发 | 已落地 | 只分析、生成或修复 MindSpore Lite 算子源码并执行实现质量门禁 | "只实现算子"、"使用 hs-dev-op-implement" |
| `hs-dev-train-op-implement` | 开发 | 已落地 | 只实现或修复训练反向算子的 GradRule、TrainNodeCoder 和 NNACL FP32 梯度 kernel | "只实现训练算子"、"TrainNodeCoder"、"GradRule" |
| `hs-dev-op-performance` | 开发 | 已落地 | 算子性能评估、可信基准、WS63 实测与逐变量调优 | "算子性能"、"benchmark"、"性能调优" |
| `hs-verify-op-host` | 验证 | 已落地 | 推理用例覆盖 ONNX/TFLite、FP32/INT8 与 RISC-V 代码生成路径；训练用例覆盖 FP32 ONNX 生成的 Micro 训练 C 工程 | "只写算子测试"、"Host 验证"、"使用 hs-verify-op-host" |
| `hs-verify-op-board` | 验证 | 已落地 | 复用对应 Host PASS 用例，在真实 WS63 上采集推理 Tensor 或训练参数/输出并判定板端精度 | "只做板端精度"、"使用 hs-verify-op-board" |
| `hs-workflow-mslite-env-setup` | 工作流 | 已落地 | MindSpore Lite 工具链、模型转换与静态库构建流程 | "搭建环境"、"转换模型"、"构建静态库" |

> "规划中" 表示该 skill 目录暂为占位（仅含 `.gitkeep`），内容待补充。

## hibot 外部依赖

固件阶段按正式 Skill 名称调用 [hibot-skills 上游](https://gitcode.com/HiSpark/hibot-skills/tree/master/skills) 的能力，本仓不存放副本：

| Skill | 用途 |
| ---- | ---- |
| `hs-dev-env-prep` | 准备 fbb、芯片 SDK 和工具链 |
| `hs-dev-build` | 固件编译（`fbb build`） |
| `hs-dev-flash` | 固件烧录（`fbb flash`） |

优先按名称加载当前环境可用的 Skill；未加载时，到上游读取该 Skill 的 `SKILL.md`，不依赖本仓相邻目录。若无法获取相应 Skill 或其必需工具，记录受影响的阶段及阻塞原因，不另找一套构建或烧录实现。x86 推理和训练 Host 验证不依赖这三项固件能力。

## 目录约定

单个 skill 子目录的典型结构：

```
hs-<phase>-<topic>/
├── SKILL.md          # skill 入口：frontmatter（name/description）+ 流程正文
├── scripts/          # 配套脚本（自动检查、校验、用例生成等，CI 可直接调用）
├── references/       # 参考文档（判定准则、复用决策、编码规范等）
├── tests/            # 脚本测试
├── agents/           # 某些 agent 使用的可选 UI 元数据
└── .gitkeep          # 仅当目录暂无其它文件时用于占位（git 不追踪空目录）
```

约定：

- **入口唯一**：每个 skill 必须有且仅有一个 `SKILL.md`，其 `description` 决定 agent 的触发匹配，应列出中英文关键短语。
- **脚本只检查可自动验证的规则**：`scripts/` 下的门禁脚本（如 `gate_artifacts.py`、`audit_manual_inputs.py`）只检查格式、字段和状态等固定规则；需要理解算子语义的判断保留在 `SKILL.md`。
- **默认完整工作流、按需使用专项 Skill**：泛化的“适配/新增/支持算子”进入 `hs-workflow-op-development`；带有“训练/反向/backward/梯度/GradRule/TrainNodeCoder”的算子请求进入 `hs-workflow-train-op-development`；用户点名某个专项 Skill 或明确“只做某阶段”时，不启动完整工作流。
- **`.gitkeep` 占位**：git 只追踪文件、不追踪空目录；保留空目录时用 `.gitkeep` 占位，待放入实质内容后可删除。
- **Python 产物不入库**：`__pycache__/`、`*.pyc`、`.pytest_cache/` 不应提交（见仓库 `.gitignore`）。

## 加载机制

- **项目级源库**：仓库根 `skills/` 是 HiSpark.AI 项目纳管的 skill 源库，用于评审、版本管理和项目级加载。
- **不写入个人根目录**：`hs-*` skill 应作为项目级 skill 使用，不同步到 `/root/.codex/skills`、`~/.codex/skills` 或其它个人级 skill 根目录。
- **agent-neutral**：运行时统一用 `<skill_root>` 表示当前项目内的 skill 目录，不把某个产品的私有目录写进流程。
- 若工具链需要显式加载项目 skill，同步范围必须来自本仓 `skills/` 下的完整目录，并包含 `scripts/`、`references/`、`tests/` 和 `agents/`，不能只复制 `SKILL.md`。

## 新增 skill

1. 新建 `hs-<phase>-<topic>/` 目录，按上面的命名约定选取阶段前缀。
2. 编写 `SKILL.md`（frontmatter + 流程正文），建议借助通用 skill `skill-creator` 起草。
3. 按需补充 `scripts/`、`references/`、`tests/`；空目录放 `.gitkeep`。
4. 按当前项目级 skill 加载约定注册完整目录，并在本地验证触发与门禁；不要复制到个人级 skill 根目录。
