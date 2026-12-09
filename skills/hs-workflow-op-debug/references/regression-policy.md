# 算子问题修复回归策略

## 目标

修复通过只证明原始问题消失；回归通过才证明修复没有破坏其他行为。修复前保存 `BASELINE_RUN`，修复后创建新的 `FIX_RUN`，两者绑定源码、工具包、模型、输入、golden、阈值和 CaseID 指纹。

## 回归层级

| 门禁 | 最低范围 | 何时强制 |
|---|---|---|
| `ORIGINAL_CASE_REGRESSION` | 原问题单全部复现用例 | 始终 |
| `OP_SCOPE_REGRESSION` | 同算子支持的 shape、dtype、layout、默认/边界属性及已有正例 | 修改算子实现或算子 coder |
| `SHARED_PATH_REGRESSION` | 共享修改路径覆盖的其他算子/模型/生成分支 | 修改公共 codegen、runtime、内存、parser、构建或注册路径 |
| `CROSS_PATH_REGRESSION` | 受影响的 FP32、INT8、training 通路 | 根因或配置跨通路可见时 |
| `TARGET_REGRESSION` | 受影响的 x86、RISC-V/板端目标 | 目标平台适用且环境可用时 |

回归矩阵必须列出 `case_id`、算子、通路、平台、模型/输入/golden 指纹、预期结果和实际结果。不能通过删除失败用例、换 golden、缩小范围或放宽阈值消除回归失败。

## 必须保留的证据

- 修复前后源码 commit/diff 和工作区状态；
- converter/toolkit 版本或源码指纹；
- 每个 CaseID 的转换、生成工程构建、运行和比较日志；
- 退出码、产物路径、输入/golden/阈值指纹；
- 未执行项的原因、前置缺失和重跑命令。

## 判定

- `PASS`：该门禁的所有适用用例均真实执行并通过。
- `FAIL`：任何适用用例真实执行失败。
- `BLOCKED`：需要用户决定、权限、设备或环境且无法继续。
- `NOT_RUN`：前置失败导致尚未执行；必须关联前置失败。
- `NOT_REQUESTED`：用户明确排除的适用范围。

整体 `FIX_RESULT=PASS` 仅在原问题和所有必需回归门禁均为 `PASS`，且不存在 `FAIL`、未解释的 `BLOCKED` 或必要项 `NOT_RUN` 时成立。原问题通过但其他回归失败为 `FAIL`；必要回归未执行为 `INCOMPLETE`。

## 下游路由

- 推理回归：调用 `hs-verify-op-host verification_kind=inference`，获准的 WS63 板测交给 `hs-verify-op-board verification_kind=inference`，使用与本次请求匹配的 Host PASS `board_expected_matrix.json` 和对应模型、输入及参考输出。仅授权板端时，若缺少匹配的 Host 证据则阻塞；仅授权 Host 时不做固件或烧录。未执行的目标记为 `NOT_RUN`，不能用单端结果替代完整回归。传入 `FIX_RUN` 本轮构建的 MSLite 包，不用发行包或修复前的包替代。
- 训练修复回归：调用 `hs-workflow-op-development kind=training` 的对应回归阶段，按已确认范围交接训练工具包构建、Host、板端及终态证据，不重跑源码实现。对应验证由 `hs-verify-op-host` 和 `hs-verify-op-board` 的 `verification_kind=training` 分支执行。Host PASS 并导出本轮训练板端预期矩阵后，才进入获准的板端回归。只请求验证而不修复时，直接使用对应的训练验证分支，不启动开发工作流。
- 板端固件构建和烧录沿用下游板端流程对固件 Skill 的委托；Debug 不直接实现或复制固件工具链，也不因转交而放宽授权。
