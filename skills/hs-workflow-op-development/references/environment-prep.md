# 固件环境准备与专项 Skill 分流

## 目录

- [环境准备分流](#环境准备分流不修改外部环境-skill)
- [安装地址与回退](#专项-skill-安装地址)
- [可用性门禁](#环境准备-skill-的可用性门禁)

> 只有用户请求固件编译、烧录或板测时读取。算子源码、MindSpore Lite 构建和 Host-only 请求不加载本文件。
> 本文件保留环境准备的完整步骤；入口只负责选择是否进入该分支。

### 环境准备分流（不修改外部环境 Skill）

`hs-dev-env-prep` 是外部维护的环境准备专项 Skill，默认行为可能包括安装 `fbb CLI`、
构建工具链和下载芯片 SDK。算子工作流不能因为该 Skill 存在就直接调用；应先根据用户意图和已提供的路径分流：

**优先级约定：** 默认 `AUTO_ALL` 必须先由用户在 Stage0 提供
`FIRMWARE_SDK_ROOT` 绝对路径。没有路径时停在 Stage0，不自动下载或从磁盘挑选 SDK。
获取新 SDK 属于独立的环境准备请求，不在本次算子工作流中隐式执行。准备完成后，使用取得的
具体路径重新初始化本工作流。一次总确认通过后，agent 可以自动为这份 SDK 补齐工具链，
不再发起其他确认。

| 用户情况 | 工作流动作 | 是否允许调用 `hs-dev-env-prep` |
|---|---|---|
| 只想安装或检查 `fbb CLI` | 只执行 `uv`/`fbb CLI` 安装与 `fbb --version` 检查，然后结束环境准备 | 不调用 |
| 已明确提供 SDK 源码路径，且要编译/上板 | 设置 `FBB_SDK_DIR=<用户路径>`，核对 `src/build.py`、`CMakeLists.txt`、芯片描述和 `fbb describe --json`；确认后只补齐构建环境和工具链 | 自动调用时必须传入已有 SDK，禁止下载另一份 SDK |
| 没有 SDK，且明确要求编译/上板 | 停在 Stage0，要求用户提供 SDK 绝对路径；需要下载时先单独完成环境准备请求，再以实际路径开始新 run | 不在本算子 run 内调用 |
| 只做算子源码、MindSpore Lite 构建或 Host 验证 | 不检查或下载固件 SDK；只使用对应阶段自己的依赖 | 不调用 |

一次总确认同时授权为已提供的 SDK 补齐工具链。Stage5 读取该确认和冻结状态，不再询问是否安装工具链。
若环境准备 Skill 或工具链不可用，记录 `BLOCKED` 和恢复命令；用户补齐外部条件后，使用同一 `RUN_ID` 恢复。

调用环境准备前，在状态中记录用户意图、用户提供的 `FIRMWARE_SDK_ROOT`、
SDK 来源为 `USER_PROVIDED`，以及 `fbb describe --json` 的返回结果。
不得把 `fbb sdk install <chip>` 当作默认补救动作。若没有 SDK 路径，将板端阶段写为
`BLOCKED`，并记录恢复条件；后续阶段不再请求确认。

### 专项 Skill 安装地址

`hs-dev-env-prep`、`hs-dev-build` 和 `hs-dev-flash` 使用同一个 Skill 发布目录。当前使用者
缺少其中任意一个时，提示从以下地址安装对应的完整子目录：

```text
https://gitcode.com/HiSpark/hibot-skills/tree/master/skills
```

安装后分别按名称加载 `hs-dev-env-prep`、`hs-dev-build`、`hs-dev-flash`，确认各自的 `SKILL.md` 可读。
它们无需与本工作流或彼此安装在同一父目录。
当前环境未加载时，先从上述 hibot 上游读取对应的 `SKILL.md` 及所需参考，按其公开的 fbb 契约执行。
本仓不拷贝这些 Skill 或烧录后端；Host-only 不加载这三个固件依赖。

必须通过当前环境提供的实际位置或资源读取方式检查，并保留各 Skill 的 `references/`、
`scripts/` 等配套资源；不能只下载一个 `SKILL.md` 作为已安装判据。

### 环境准备 Skill 的可用性门禁

该门禁在 Stage0 检查该使用者当前会话的 Skill 环境。结果应在发起本次算子工作流的当前对话中通知，
而不是输出到串口、WSL 后台任务或开发板。分发本 workflow 不会同时安装外部 `hs-dev-env-prep`。
使用者需要在自己的 Skill 集合中安装它；若现有 `fbb CLI` 环境已经通过检查，则可直接使用 CLI 或构建专项 Skill。

1. 若用户只要求 CLI、算子源码、MindSpore Lite 工具包构建或 Host 验证，输出
   `ENV_PREP_SKILL=NOT_REQUIRED`，不检查也不要求加载 `hs-dev-env-prep`。
2. 若用户要求固件编译/烧录，先执行 `fbb --version` 和 `fbb describe --json`，并核对用户给出的
   `FIRMWARE_SDK_ROOT`以及SDK全局/目标芯片的`min_cli_version`。命令成功且 CLI 版本满足要求时，
   输出 `ENV_PREP_SKILL=NOT_REQUIRED`，直接进入 `hs-dev-build`/`hs-dev-flash`。此时现有 fbb CLI 环境已满足前置条件。
3. 若固件阶段需要补环境，按名称加载用户提供或已安装的 `hs-dev-env-prep`，
   完整读取它的 `SKILL.md`。加载不到时，必须立即在该使用者当前会话报告：

   ```text
   ENV_PREP_SKILL=UNAVAILABLE
   BOARD_STAGE=BLOCKED
   请先安装 hs-dev-env-prep：
   https://gitcode.com/HiSpark/hibot-skills/tree/master/skills
   需要能按名称加载 hs-dev-env-prep，并读取其 SKILL.md 和配套资源。
   ```

   此时环境尚未准备完成。不得启动后台 `fbb build`/`fbb flash`，也不得自行下载外部 Skill。
   将安装路径和恢复命令写入状态。用户安装或提供该 Skill 后，从 Stage0 重新检查；
   已通过的 Host 阶段不用重做。
4. 若 `hs-dev-env-prep` 可加载且用户已经给出 SDK 路径，确认通过后自动调用，并明确“只补环境和
   工具链，使用该 SDK，禁止执行 `fbb sdk install`”。如果该 Skill 不能遵守已有 SDK 约束，
   记录 `BOARD_STAGE=BLOCKED`，等待外部条件修复，不在 Stage0 之后发起新确认。

检查 `hs-dev-build` 和 `hs-dev-flash` 是否已安装：

- 已安装：Stage5、Stage6 分别调用它们。
- 未安装：先告知用户从与 `hs-dev-env-prep` 相同的地址安装：
  `https://gitcode.com/HiSpark/hibot-skills/tree/master/skills`。
  该目录包含 `hs-dev-env-prep`、`hs-dev-build` 和 `hs-dev-flash`；安装后应重新检查
  当前环境能否按名称加载对应 Skill，不得只复制 `SKILL.md`；必须保留该 Skill 目录下对应的
  `references/` 和 `scripts/` 子目录及其中脚本。
- 用户未安装或当前环境不能加载：workflow 可按两者公开约定使用 CLI 回退。构建时用
  `fbb --version`、`fbb describe --json` 或 `fbb list-targets --json` 取得真实 target，
  再执行 `fbb build --clean <target>`；烧录时用 `fbb flash <target> --json-summary`，只根据最后一行
  JSON 的 `success` 和 `error.code` 判定。CLI 回退仍须满足 clean build、target 解析和 JSON 判定要求。
  `fbb describe`/target 查询失败时，阻塞固件阶段，不猜测 target。`fbb build` 返回非零时，保留首个真实
  stderr，并按工具链、接线或生成代码分流。`fbb flash` 返回 `success=false` 时，不得宣称烧录成功。

缺少对应专项 Skill 且没有可验证的 CLI 回退时，只阻塞对应阶段，不伪造结果。

默认`BOARD_POLICY=AUTO_ALL`在Stage0必须检查用户本次请求或当前会话是否已经明确提供
`FIRMWARE_SDK_ROOT=<固件SDK仓库绝对路径>`。没有时必须向用户询问并停在Stage0，不能通过
`EXECUTION_CONFIRM_GATE`或进入Stage1；禁止通过搜索磁盘、其他任务记录、环境变量或fbb自动
选择一个可写SDK。只有用户明确切换为`BOARD_POLICY=HOST_ONLY`时，才可不提供SDK并继续
Stage1-Stage4，同时将 Stage5/Stage6 记为`NOT_REQUESTED`。用户提供后，记录对应 `FIRMWARE_SDK_SRC`，再检查
对应专项 Skill 是否安装，并执行 `fbb --version` 和 `fbb describe --json`（使用真实 target 时传入
target）。任一命令不可用、路径身份不符或SDK描述失败时，Stage5、Stage6标为环境阻塞，
并提示用户安装/运行 `hs-dev-env-prep`；不能因为build/flash skill文件存在就假定其隐含
环境已经准备好。
