# QG 真实语料与独立判断依据

日期：2026-12-12（北京时间）。用途：为新版 DAG 提供已经恢复的真实源码、Git 差分、合法控制和可审查的质量判断依据。本轮只恢复和核对输入，未运行新审计、业务编译或业务测试，未改 canonical 源码、Profile、规则或旧测试。

## 已经完成的输入恢复

用户指定的 slowjson、HY_Algorithm、端到端车牌识别模型已全部取得原件，并从原 Git 对象检出独立、干净的工作树。三份原件全部 ZIP 成员 CRC 核对通过，三仓 `git fsck --full` 均退出 0。不是只有一个待下载清单。

| 输入 | HEAD | Tree | 原件 SHA256 |
| --- | --- | --- | --- |
| slowjson | `b6b6eab4ea317f960213e6c49b0340f3c4844d76` | `0c56df7e4b5fc575b1cb223cf24d1123b8ea6df3` | `1c48771848a24ef56e5dfc17b39fa14aa87127a3f4013551f0e369f5d65bc2eb` |
| HY_Algorithm | `21f4d4309064451dc91e9472817282894da00723` | `481277abc95f45bcfafbc6604162b683f6ad9eb8` | `3b95f7b36bd3d75a69463ae534d18db56fe0a52e1d28d1aa6a09cfc59f68a62c` |
| 端到端车牌识别模型 | `55a72f53994f7ccaba3a7c53bba91cd86d465cf0` | `04f672032c18c9ab2684a02e041bb1551b6890ea` | `8389b2e0782fea70d7fa7d8e4d51b4553dbf20314aaa1eaac0efd555ce02a33c` |

恢复目录是 `/workspace/scratch/c0b03b35a49e/replan-work/real-corpora/` 下的 `slowjson`、`hy-algorithm`、`plate-recognition`。原件 ID、字节数、路径以及既有 RAG/Agent/GeekAI 五份输入在 `INDEX.json`，共八份实际项目输入。原件已持久化，不需在新源码任务包里再复制 23 MB 档案、第三方目录或工具链。

HY 原件是 Git 对象目录，车牌原件只有 `.git`，两者都已从真实提交恢复源码。ZIP 使用 XZ method 95，Python 标准 `extractall` 不支持该方法；本轮按原成员头取压缩数据、LZMA 解码，并逐项验证原 CRC 和大小，没有换源或重建 Git 身份。slowjson 原归档工作树有 CRLF，干净检出按 Git 规范化树身份使用；这不是业务修改。

### 作者与质量必须分开

三份是**用户指定的手写参考候选**。提交日期范围分别可追至 2024 年，车牌最后提交是 2025-06-10，slowjson 主线 HEAD 是 2025-09-03；这些事实不能证明从未有 AI 参与。Library 的 `model_generated=false` 只说明文件来源类型，不是代码作者证书。也不能预设手写代码完全正确，或把它们的全部告警判作误报。

RAG/Agent/GeekAI 是已有 AI 辅助业务项目候选；实际 Git 代码与前后差分已经恢复，但同样没有逐行 AI 作者证明。判断准确率以独立业务合同和缺陷后果为依据，不以作者标签为依据。

本轮 personal_context 返回 unavailable，未补出七八月逐字讨论。现有原始 Git/归档中的代码和提交可作证据；历史摘要只作检索线索，不能写成缺失的用户原话。

## 范围：不能把依赖数量当主库审计规模

| 输入 | 全部 tracked | `3rd_party/` 路径 | 非该目录路径 | 主源码候选 | 测试源码 | benchmark源码 | 另有 notebook |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| slowjson | 111 | 38 | 73 | 26 | 37 | 7 | 0 |
| HY_Algorithm | 4,605 | 4,158 | 447 | 323 | 44 | 0 | 0 |
| 端到端车牌识别模型 | 38 | 0 | 38 | 26 | 0 | 0 | 9 |

这是按当前 Git 树和明确路径/扩展名统计的输入清单，**不是 RQG 已实际解析的文件数或测试覆盖率**。HY 的非 vendor 源码共 367 路径、44,473 行；slowjson 共 70 路径、9,289 行；车牌 Python 共 26 路径、4,536 行。脚本、配置、文档仍可能参与变更事实和接口审查，不能把上表源码计数解释为全部审计对象。

`SOURCE-SCOPE.json` 列出主源码、测试和 benchmark 的路径，并记录依赖路径集合 SHA256；不逐条复制 4,158 项依赖清单。审计需分别记 diff 候选文件、上下游业务上下文、必要依赖上下文、实际解析量、缓存复用量和未支持输入。依赖按需要提供类型/协议上下文，不默认变成待整改业务代码。

**目录排除也不能机械化。** HY 的真实字体修复就在 `3rd_party/nvx/src/ComputerVision/Draw/vdcreatetextimage.hpp`。它是本仓实际修改的依赖 fork，出现在明确 diff 时必须纳入质量审查。默认排除未修改 vendor 候选与忽略已修改 fork 是两回事。

## 14 个条目的独立目的

完整 commit、blob、源码 SHA256、定位文本、行号和待裁决边界在 `CASE-ORACLES.json`。三类核心业务基准是：真实修复前后、合法易误报输入、纯协议边界。另将尚待裁决的真实疑点和自编需求模型单独标注，避免冒充已发生的 AI 缺陷。

| 条目 | 来源与业务事实 | 应如何影响 QG | 当前证据边界 |
| --- | --- | --- | --- |
| RAG 任务精简 | 真实三文件提交删除重复 watcher/admitted-call 和薄页面转调，保留 bounded worker；原有公开行为 Case 保护准入恢复与取消 | QG001 应提示具体可删职责/层，不能把 `async/create_task` 自动判合理或不合理 | 是真实业务减法；不是“所有 Task 应不报”的授权 |
| Agent 重排收敛 | 真正删除 Agent 端 LLMReranker，统一 RAG 重排，保留缺业务前提和证据复用边界 | 审查重复职责与不必要兜底；项目特有政策应进 Profile | 不能以删 1,000 行证明全补丁正确，也不能造通用 rerank 禁令 |
| HY 字体替代来源 | 2024-08-21 `83ae7d6…` 删除 `font/font.ttf`、资源目录和系统字体搜索，改从配置/启动参数来源取值 | 对未经授权的来源猜测提出问题；有业务授权的 fallback 可合法存在 | `getenv` 缺失、初始化顺序仍待核；不能用 fix 标题证明全补丁正确 |
| HY 可缺追踪 ID | `insert(track_id=std::nullopt)` 有真实省略调用、显式 ID 调用；consumer 有不同结果，原测试核对 | 不得把真实可缺参数、无匹配分支当无意义防御代码 | 本轮未重新编译执行；C++ 未覆盖应写 UNKNOWN/UNSUPPORTED |
| SlowJSON 公共模板派发 | 一行 `IDumpToString<Self>::dump` 是公开类型派发接口；`dumps` 经偏特化消费 | QG001 不得只凭短和低显式调用判无独立合同 | 仍可报告其他真实缺陷，非整个仓库免检 |
| 车牌框架 hook | `Callback` 的 `logs=None`、`Layer.get_config()` 的短方法有继承和实际组装 | 检查协议身份/外部消费者，不能按方法名白名单，也不能要求无意义内联 | 实际 Keras 版本合同未恢复，先保留待核 |
| 车牌导出吞错 | `onnx.export/export_rknn` 捕获 Exception 只 print，成功失败同样正常返回；notebook 有真实调用 | 暴露失败是否伪装成功的业务问题，不能因手写候选免报 | 是真实待裁决源码，没有虚构历史修复或声称作者是 AI |
| Agent 可缺返回注解 | `get_type_hints(func)` 合法没有 `return` 键 | QG157 不能从 Mapping 身份推出 required 字段 | 复用此前真实对拍的源码判断；本轮未重跑 |
| RAG Pydantic validator | `_freeze_capabilities` 的框架消费者 | 防止 QG001 对必要 hook 误报 | 有真实源码定位，框架边界按证据裁决 |
| Agent SQL connect hook | `_sqlite_pragmas` 是 SQLAlchemy 连接初始化回调 | 不因没有仓内直接调用判冗余 | 有真实注册点和副作用 |
| None 必要性 A/B | 既有独立需求模型：A 删默认仍 `(42,6)`，B 删默认破坏 `(0,42)` | 原目标要求区分省略/None 是否真的有消费者 | **自编需求模型**，不是两起历史 AI 缺陷；此前新旧引擎未区分，仍 OPEN |
| Mapping owner/快照/provider | 既有公开 Audit 边界，防止错来源、错快照、失败被写成空结果成功 | 保留能保护 QG 误报/漏报与报告真实性的最低边界 | **协议 Case**，不计真实业务质量收益；内部字段快照不能代替业务验收 |
| RAG 局部状态默认 | update_task 六条可见调用全部传非 None 的 status/message，内部仍有两个 None 条件 | 检查真实调用域内多余默认与分支；相邻 progress/content/error 等不得一起删除 | 真实待裁决正候选，非自编例，未运行削减补丁或正式审计 |
| Agent 调试 call 默认 | emit_debug 五条调用均显式供 call；record 却真实有省略和提供两条路径 | call 的可空/默认是候选，record 的必要可缺应保护 | 真实局部绑定证据，不是任意 Python 程序全闭域证明 |

未创建或修改任何单元测试文件。这 14 项是来源与 oracle 索引，不是 14 个新测试，也不是 14 项完成进度。后续退役旧测试时应按条目列出原文件/Case、原断言保护的 QG 行为、现在为何无效、由哪份真实材料替代；不能打包成“37 文件整理”让用户猜影响。

## 固定 diff 和对拍要求

外部仓库继续 `normal`，自审才 `ignore-diff`。三个新增候选的固定基线：

- slowjson：`e7722fdf14376ab568a6c4f4852501e0bf981b54` → `b6b6eab4ea317f960213e6c49b0340f3c4844d76`，真实 2 文件 wrapper 提取。
- HY：`c39c4a70682d6c4b7e83815e64185e596716377d` → `21f4d4309064451dc91e9472817282894da00723`，真实 6 文件发布增量。只用 HEAD^ 会只测编译脚本，无法代表算法质量。
- 车牌：`f0885266e3ad5d735393e7829347d1d4f3f12bdc` → `55a72f53994f7ccaba3a7c53bba91cd86d465cf0`，真实 8 Python 文件模型更新。

历史字体修复另有自己的真实 base/head，不能混入当前 HY 发布增量。控制条目可以从当前树提供全上下文，但只有处于所选 diff 的问题才按 normal 新增/恶化门禁记账；不在当前 diff 的合法控制不能冒称已通过该次增量审计。若需要独立规则校准，应复用源绑定摘录合同，明确是摘录测试，不重新 git init 冒用旧提交。

公开入口沿用 `scripts/quality_guard.py audit <repo> --diff-base <base>`，目标在冻结 head 的 clean checkout；完整参数与报告协议按实际引擎版本确认。不得新增 `--r1/--r2/--r3` 或只为此次验收而设的特征开关。对拍两版本时输入、base/head、Profile、scope 必须相同。旧版缺机器 JSON 的字段只能按其公开报告比较，不伪造缺失的原生数据。

核心产物是完整 `修改说明.md` 及 Finding/SEM 的解释：哪些真实坏例检出、哪些合法控制误报、哪些漏掉、哪些 UNKNOWN/UNSUPPORTED。不能把告警更少、全仓扫描更快或所有测试 PASS 单独写成准确率提高。运行耗时单独记录，并受新版主计划的完整报告性能目标与缓存合同约束。

## 编译与测试可用性

SlowJSON 有真实 CMake C++20 测试入口 `-DBUILD_TEST=ON` 和 37 个测试源码文件，默认分支引用未跟踪的 main.cpp；不能直接把默认构建失败写成库无效。已有 GCC14 兼容补丁 SHA `41b9db108424be8ab622b2836fc37daae5f5ca078a8999abaa73f8810464abe6`，只可在明确记录的派生测试副本应用，不与原始源码身份混同。本轮没有应用它或声称测试通过。

HY 有 44 个按路径识别的测试源码入口，但根 CMake 依赖平台/目标、GPU/NPU、OpenCV、Faiss 等，许多入口依赖服务/模型。文件存在不等于可以云端运行。对 QG 静态质量校准不应先强迫下载全部依赖并训练或运行整个业务系统；只为未决的具体行为运行最小必要验证。

车牌没有恢复到依赖锁或正式自动化测试套件，模型数据也不在当前输入中。训练准确率的 commit 文本不是本轮复现值。可以先分析真实源码和框架协议；不能把未运行的模型准确率作 QG oracle，9 个 notebook 未处理时必须公开覆盖缺口。

## 融入新 DAG 的施工单元

规划依据为本轮最新 `/document/engineering-planning-guide.md` §§1–6。以下是供主计划合并的**功能单元建议**，不是第二份权威账本；最终 ID、ARCH/PLAN 引用、状态以新 DAG-CHECKLIST 为准。20–30 分钟指有效实现与必要验证，外部服务/全仓审计/编译等待不计入。

| 单元 | 约束与复用入口 | 完整交付和验收 | 真实前置条件 |
| --- | --- | --- | --- |
| 接通真实语料身份与审计范围（20–25 分钟） | 复用上述 Git 身份、SOURCE-SCOPE 与现有公开 Audit；不复制语义解析器 | runner读取固定输入/差分，三项目候选数与依赖上下文分账；modified fork不漏；无源码改写 | 本轮恢复已完成；与主计划范围选择模块接线 |
| 用真实案例区分可删层与必要 hook（25–30 分钟） | RAG减法 + SlowJSON派发 + RAG/Agent已知框架控制，复用规则目的目录 | 明确每点“为什么可删/不可删”，QG001的强判定只使用足够证据，unknown不伪造结论；形成公开报告对照 | QG001证据与规则严重性合同先定；C++不足覆盖先标unsupported，不以这个节点要求新增全语言分析 |
| 用真实可缺值校准默认/required判断（25–30 分钟） | HY省略/显式ID消费 + Agent无return注解 + None需求模型；复用既有绑定/Schema事实 | 业务可缺与内部违约区分清楚；自编A/B只记合同；输出源身份和相应理由 | 值域事实/消费者接口就绪；不得另造HY专用QG |
| 裁决替代来源与吞错（20–30 分钟） | HY历史font diff + 车牌导出调用方，直接读原source/producer/consumer | 给出允许/禁止失败恢复的业务依据；能判定则纳入一般规则，不能判定则显式SEM；无fix标题循环oracle | 既有异常/返回值证据接口，必要时最小故障输入；不要求完整模型训练 |
| 接通相同输入的版本回归结论（25–30 分钟） | 沿用已有四仓报告和现有公开Audit执行器，追加三份指定候选的固定差分 | 同source/profile/scope old/new完整报告及逐点TP/FP/FN/UNKNOWN；清晰列语言/Notebook缺口，不把全vendor当负样本 | 上述规则/证据接线完成；实际运行可串行调度，等待不撑大节点 |

这些单元不承担“把整个项目都编译完才算有语料”的前置条件。无法确认的框架/语言语义阻塞对应强结论，不阻塞独立已证的 RAG 真实减法、Mapping 合法缺键等工作。没有独立 QG 结果变化或报告可靠性价值的内部图接口测试，不能用来替代这些节点。


## 补充：已经找回真实的默认 None 正候选

这两条直接来自现有 RAG/Agent Git，不再仅有自编 None A/B。它们是**待业务裁决的正候选**，没有改源码消警，也没有先造测试再为测试造规则。

### RAG：状态与消息默认值没有可见消费者

固定提交 `b6f89c21a90c5ccc568e61d80dc7f7b79275de9d`，`core/infra_parse_route.py` 的局部函数 `mount_infra_parse_route.infra_parse.update_task`：

```python
def update_task(index, status=None, progress=None, message=None, ...):
    ...
    if status is not None:
        task["status"] = status
    ...
    if message is not None:
        task["message"] = str(message)
```

当前完整词法 owner 内 **6 个名字引用全部是直接调用**，没有找到把 update_task 赋值、返回或注册出去的引用。六次调用全部传 status/message。status 都是字符串常量；message 是字符串常量、f-string 或 `str(...)`，到达调用时不会是 None。其结果进入 task 状态，再由 `snapshot` 输出 SSE 快照。

因此可提出**status/message 的默认与 None 条件是否可等价去掉**这一真实质量问题。相邻参数构成自然反例：取消/异常路径实际省略 progress，保留最后进度；多数路径没有 content/chunks/error。不能按同一个函数或 Optional 注解批量消除所有缺省语义。

真实引入线索为 `073b4b25185978e545d0f22888dfd20de61c2870`（2026-11-10）。它证明代码原先确实存在，不表示恢复了当时的 QG 对话。原提交还有其他业务修改，不能据此宣称整补丁正确。

### Agent：call 默认没有可见用途，record 默认确有用途

固定提交 `8156552efe736ad9a81a2fb43c6fca049a889cc2`，`core/tools/tools.py` 的局部 `Tools._invoke_records.emit_debug`：

```python
def emit_debug(event, call=None, record=None):
    ...
    if record is not None:
        record_summary = dict(record)
    payload = {"event": event, "call": call, "record": record_summary}
```

当前 owner 内 **5 个名字引用全部是直接调用，全部显式 `call=call`**。`Tools.calls` 生产调用记录列表；正常执行路径先读取 call 的 name/arguments/call_id 再发送调试，批次中断路径也先读取 call 的键。没有观察到向该局部函数传 None 或省略 call 的消费者。

同一函数的 record 则有真实双侧用途：工具决策的那次调用省略 record，另外四个结果路径传入真实记录，内部据此决定是否生成结果摘要。应审查 call 的默认/可空声明，保护 record 的必要缺省；这里没有 `call is None` 分支，不能声称发现或删除了不存在的分支。

真实引入线索可追至 `0006484130f8ec1a79731dea357dc95f0662603f`（2026-05-23）。这仍是源码历史，不是作者为 AI 或早期 QG 对话的证书。

### 证据能支持到哪里

这次仅执行 AST/源码/Git 的读取和定位，核对 11 个可见调用与对应局部名字引用，没有运行正式 Audit、模型、重编译或业务测试。当前两个文件不属于之前选定的 RAG 三文件精简或 Agent 0030 六文件 normal diff，不能冒称此前增量审计已测到它们。

正式分析要把“省略参数不可见”和“值不可能为 None”分开。前者靠实际绑定与可见调用覆盖，后者还需 producer/路径证据。动态替换、反射或覆盖边界不明时只能给范围受限的候选/UNKNOWN，不能宣称全 Python 闭世界。收紧这些真实候选要用原请求状态/debug载荷的公开行为验证等价性，不增加仅识别 update_task 或 emit_debug 名称的专用 QG。

## 真实身份、转换与失败传播的追加来源

现有14条保留，追加8条RAG来源后共22条。详见INDEX的followup_real_incidents和对应CASE-ORACLES；35个新锚点、5个实际历史补丁、8份原函数摘录在validation/quality-followup。诊断输入是本轮构造观察工具，原函数来自真实Git；不是历史线上响应，也不代表RQG已检出。8条旧新引擎配对均NOT_RUN，TP/TN/FP/FN未计分。
