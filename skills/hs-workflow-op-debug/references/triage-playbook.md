# MindSpore Lite Micro 定位手册

## 一、日志分层

先用日志目录判断失败停在哪一层，再深入，避免跨层误判。

| 层           | 典型文件                                            | 判定                                              |
| ------------ | --------------------------------------------------- | ------------------------------------------------- |
| 工具链构建   | 构建终端输出 / `build.log`                          | `build.sh` 是否成功、`converter_lite` 是否生成    |
| 模型转换     | `*_micro_atc.log` / `*_atc.log`                     | 是否 `CONVERT RESULT SUCCESS:0`、`micro` 是否生成 |
| 生成工程编译 | `func_output/*_func.log` / `build_output/build.log` | 是否出现 `error:`、`benchmark` 是否生成           |
| 精度         | `prec_output/*_prec.log`                            | `cos`/`ac`/`testcase pass`                        |
| 板端         | `build_output/build.log`、`serial_log.txt`          | 固件是否打包、串口是否正常                        |

注意两个易混点：

- `func_output/micro` 可能是修复前旧产物，编译失败不代表当前源码仍失败。
- 编译失败时 `prec.log` 的 `testcase pass: False` 是连带结果，不是独立精度问题；要看 `cos`/`ac` 数值。

## 二、三条通路的定位差异（定位前确认）

同一模型、同一算子在不同通路下，配置、日志和判定标准不同。**定位前必须让用户确认通路**，不要拿一条通路的结论套其他两条。

| 通路          | 开关/配置                                  | 典型日志                  | 精度口径                | 常见误判                             |
| ------------- | ------------------------------------------ | ------------------------- | ----------------------- | ------------------------------------ |
| 推理 FP32     | 无量化参数，`infer_fp32.cfg`               | `infer.log`、`*_prec.log` | 与浮点 golden 比 cos/ac | 把 int8 用例当 fp32                  |
| 推理量化 INT8 | `MSLITE_ENABLE_INT8=ON`，量化 cfg          | `quant.log`、`infer.log`  | 量化误差阈值            | 把量化误差当逻辑 bug；校准集分布不对 |
| 训练 FP32     | `MSLITE_ENABLE_TRAIN=ON`，`train_fp32.cfg` | `train.log`               | loss/梯度/训练收敛      | 用推理口径判训练结果                 |

判定步骤：

1. 先看日志目录里是 `train.log`、`quant.log` 还是 `infer.log`，反推通路。
2. 核对 converter 的量化参数、`MSLITE_ENABLE_TRAIN/INT8` 开关与 cfg 是否匹配该通路。
3. 确认问题是否只在某条通路出现；若三条都复现，优先怀疑公共 codegen/runtime，而非量化或训练专用逻辑。
4. 将推断的通路**发给用户确认**后，再进入后续定位。

## 三、错误归一流程

```bash
# 1) 哪些日志有 error
grep -rl "error:" --include="*.log" <CASE_DIR>

# 2) 错误种类计数
grep -rh "error:" --include="*.log" <CASE_DIR> | sed 's/.*error: //' | sort | uniq -c

# 3) 排除“非主错误”，确认是否存在第二类根因
for f in $(grep -rl "error:" --include="*.log" <CASE_DIR>); do
  grep -q "<主错误关键词>" "$f" || echo "$f"
done
```

若所有失败都命中同一错误文本 → 按单根因处理，并列出完整受影响用例清单。

## 四、从生成代码反推模板

1. 读报错行：
   `src/model0/model0.c:171: error: ...`
2. 查真实符号声明：
   `grep -rn "<symbol>" <MICRO_DIR>/src`
   例：`net0.c:27 const unsigned char *m0_input0 = 0;`
3. 回到模板源码，用字面量搜索生成点：
   `grep -rn "unsigned char \*buffer" <MSLITE_ROOT>/tools/converter/micro/coder/`
4. 追地址/类型来源：
   - `coder/context.cc` → `CoderContext::tensor_addr`
   - `coder/dynamic_mem_manager.cc` → `GetVarTensorAddr`
   - `coder/generator/generator.cc` → 全局变量声明
   - `coder/generator/component/common_component.cc` → predict / copy outputs
5. 搜同一字面量的所有出现位置，确认是否有多处需同步修复。

## 五、常见失败模式

### 模式 A：`-Wdiscarded-qualifiers` 被 `-Werror` 升级为错误

现象：

```c
error: initialization discards 'const' qualifier from pointer target type
unsigned char *buffer[1] = {m0_input0, };
```

机理：

- 模型输入被声明为 `const unsigned char *`（防止框架改用户输入）。
- 形状变换类算子（Flatten/Squeeze/Unsqueeze/Reshape/ExpandDims）输出直接复用输入内存，`GetVarTensorAddr` 对 graph input 返回输入变量名，于是输出 buffer 初始化时把 const 指针赋给非 const 指针。
- x86 工程用 `-Werror`，告警变错误；部分交叉工具链未开该告警，所以只在 x86 暴露。

修法：在输出 buffer 初始化处显式 `(unsigned char *)` 转换（`common_component.cc` 的 `CodeMSModelPredict` 与 `CodeCopyOutputsImplement` 两处）。不是删除输入声明的 `const`，也不建议改 `-Werror`。

### 模式 B：converter 转换失败

- 检查 `--fmk` 与模型格式是否匹配。
- 检查 `enable_micro=true`、`target` 是否支持。
- 检查算子是否已注册到 micro codegen；未注册会出现 no creator / unsupported op。
- 量化模型检查量化参数与校准集。

### 模式 C：生成工程编译失败（非 const 类）

- 缺头文件/源文件：检查 codegen 是否把新文件登记到 CMake。
- 符号未定义：检查 op 注册、`weight0.h`/`net0.h` 声明是否匹配。
- 路径错误：检查 `-D PKG_PATH` 指向的工具链目录是否存在。

### 模式 D：精度不通过

- 先确认 runtime golden 与 benchmark 的输入数据、layout、dtype 完全一致。
- `cos` 高但 `ac` 不达标：多为容差/量化误差，不是逻辑错误。
- 形状变换类算子：确认输出 shape 与内存复用没有越界。
- 量化：检查校准集分布、per-channel/per-tensor、数据类型转换。

### 模式 E：工具链构建失败

- 环境变量是否齐全（`MSLITE_ENABLE_MICRO`、编译器路径）。
- 代理变量是否干扰（`http_proxy`/`https_proxy`）。
- 增量构建缓存污染：必要时 clean 后重编。

### 模式 F：用户提供现成 converter 工具链

- 先验证可用：`--version`、`file`、`ldd | grep "not found"`。
- 对齐版本：工具链构建时间/版本必须与 `<MSLITE_ROOT>` commit 对应，否则生成的 `model0.c` 和当前源码模板可能不是同一套，定位会错位。
- 用用户工具链先复现问题；不能复现就先对齐工具链/分支，不要直接改源码。
- 工具链目录需包含 codegen 的 `tools/codegen/lib`、`tools/codegen/include`，否则生成工程编译会缺库缺头文件。
- **只给二进制、没有源码构建环境时**：可以定位并给出补丁，但不能验证；必须向用户说明并索要可重编环境或重编后的工具链。

## 六、修复分层原则（避免临时补丁）

修复前先回答“问题属于哪一层”，再决定改哪里：

1. 只在该算子/模型复现，换别的算子正常 → **算子层**，只改该算子。
2. 多个同类算子命中同一错误文本/同一模板 → **公共 codegen 层**，按公共缺陷修并全量回归。
3. 接口契约、内存、调度、类型系统本身违反约定 → **框架层**，必须先论证“框架自身缺陷”。
4. 为了通过编译/精度而关闭告警、放宽校验、改全局默认值 → **临时补丁**，不接受。

正反例：

- 反例：ReduceSum 的 axis/参数处理有 bug，却去改公共算子的调度流程、全局编解码或编译开关。这样会让其他算子承担本次改动的风险，且掩盖真正的 ReduceSum 缺陷。
- 正例：ReduceSum 问题定位到该 coder 的 axis 解析/注册/形状推导，只修该文件；若发现所有 reduce 类算子共用同一错误模板，再上升到公共层并列出全部受影响算子。
- 反例：Flatten/Reshape 编译失败就去改 `-Werror`。实际根因是公共输出 buffer 模板丢 const，应修模板。
- 正例：多个形状算子命中同一 `discarded-qualifiers`，属于公共模板缺陷，修 `common_component.cc` 两处并回归全部命中用例。

改公共层的准入条件（缺一不可）：

- 证明该缺陷位于公共代码路径，且被多个算子/模型共享；
- 列出所有受影响算子、用例、通路、平台；
- 给出修改前后的回归结果，不能只看触发问题单的那一个用例。

## 七、案例：（已修复，可作模板）

### 现象

Flatten / Squeeze / Unsqueeze / Reshape / ExpandDims 的 x86 工程编译失败，`benchmark` 生成不出来。测试包内 25 个 `*_func.log` 全部同一错误。

### 证据

```
model0.c:171:31: error: initialization discards 'const' qualifier
  from pointer target type [-Werror=discarded-qualifiers]
  unsigned char *buffer[1] = {m0_input0, };
```

- `net0.c:27`：`const unsigned char *m0_input0 = 0;`
- 生成模板：`common_component.cc` 的 `CodeCopyOutputsImplement`（约 1094 行）与 `CodeMSModelPredict`（约 940 行）
- 地址来源：`dynamic_mem_manager.cc:83 GetVarTensorAddr` 对 graph input 返回 `m0_input0`

### 结论

- 当前分支 HEAD 已包含修复 `4f754954`，TicketNo 即 `DTS2026102221496`，问题已修复。
- 修复内容：两处输出 buffer 初始化加 `(unsigned char *)` 显式转换。
- `prec.log` 的 `pass: False` 是编译失败连带结果，`cos=1.0`，编译修复后需重新生成复测。

### 复用价值

- “先查历史提交再定位”的典型：问题单编号与修复 commit 的 TicketNo 可直接对照。
- “错误归一”的典型：25 个日志同一错误，不应逐个算子分析。
- “生成代码 → 模板”的典型：从 `model0.c` 报错反查到 `common_component.cc`。