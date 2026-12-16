---
name: repository-quality-guard
description: 审计 Git 与源码目录的代码质量、接口契约和真实测试行为。用于代码新增、重构、质量治理及合并交付前的证据审计与验收。
metadata:
  version: "0.22.7"
  status: stable
---

# Repository Quality Guard

先查已有实现与影响范围，再验证行为，最后完成质量审计。下文旧脚本示例从 Skill 根目录执行，示例中的 `/repo` 是目标项目，`BASE` 是双方约定的 Git 起点。

## 从项目目录使用 rqg

安装源码时，在专用虚拟环境运行 `python scripts/install_source.py`。完整部署也会把 `rqg` 安装到同一环境的 bin（Windows 为 Scripts）。激活这个环境后，在项目目录或子目录运行。仅复制 Skill 时，可直接用 `python /path/to/skill/scripts/quality_guard.py` 替换命令中的 `rqg`。多份安装互相冲突时，用 `--repo PATH` 选择已部署的项目。

先用 `rqg --help` 了解流程，再用 `rqg graph --help` 选动作，用 `rqg graph show --help` 查参数。以下符号和文件名替换为实际项目内容。

```sh
rqg --help
rqg api search "订单金额" --terms "order amount" --limit 5 --json
rqg graph show --file src/order.py --line 42
rqg graph show --symbol price --references
rqg graph path --symbol order --to price
rqg graph variable --symbol price --variable tax
rqg graph contract --symbol price --json
rqg graph stats
rqg test --list
rqg test --file tests/test_order.py
rqg audit --staged
rqg rule QG195 QG004
rqg verify --staged --details
```

默认从目标上下游各追五层，`--depth 1` 只看相邻节点。单个调用点有静态证明时，整条路径仍可能为 MAY。查询加 `--json` 后可直接解析标准输出，诊断在标准错误。API 检索默认只在项目外更新索引。用 `rqg api build --output /tmp/catalog` 显式导出，检索时传入同一 `--output` 即可复用。

Audit 退出 3 时，按报告填写待办，再用同一范围和 Profile 运行 Verify。`--details` 展开全部问题。

## 首次使用

已有 Skill 时直接验证。需要安装时，在目标项目根目录运行 `npx skills add shijunfeng00/repository-quality-guard` 并选择项目级安装。Codex 无交互终端可运行以下命令。

```sh
npx --yes skills add shijunfeng00/repository-quality-guard --agent codex -y
```

先完成一次 Graph 初始化，再执行其他查询。用实际安装路径执行以下命令，看到图统计且退出码为 0 后报告安装成功。

```sh
python .agents/skills/repository-quality-guard/scripts/quality_guard.py evidence --repo . --graph-stats
```


用 `npx skills add` 安装或直接克隆后，照常执行 `python scripts/quality_guard.py` 子命令。启动器复用当前虚拟环境，或自动在用户缓存中创建环境并安装锁定依赖和 rqgtest。首次审计或查询图关系时，缺少 Graph 会提示并自动编译，完成后继续原命令。直接运行 rqgtest 时使用同一环境的 Python。已封存部署使用部署时的环境。

若用户要求特定编译方式，在首次审计前激活专用虚拟环境并运行 `python scripts/install_source.py --build_type=thin-lto`，也可选择 `debug` 或 `fat-lto`。

源码模式下，Audit 和 Verify 默认按目标项目目录名精确匹配内置 Profile，未匹配时使用通用策略。用户指定可信 Profile 时，两条命令都传入相同的 `--profile NAME` 或 `--profile /绝对路径/配置目录`。相对路径先按用户所在目录解析。

## 修改前

读项目指令和[开发指南](references/DEVELOP_GUIDE.md)。明确目标、验收行为与允许修改的范围。已有项目先找能力所有者，沿真实调用点阅读相关源码。根据问题选择查询，不要求逐条执行。

| 要回答的问题 | `python scripts/quality_guard.py` 后接的命令 |
|---|---|
| 有哪些接口可以复用？ | `doc-search /repo "订单计税" --limit 5` |
| 调用方和下游分别是谁？ | `evidence --repo /repo --symbol calculate_tax --trace --direction both --depth 5` |
| 这一行属于哪个声明？ | `evidence --repo /repo --file src/tax.py --line 42` |
| 两个声明之间有静态路径吗？ | `evidence --repo /repo --symbol checkout --to calculate_tax --direction callees` |
| 值从哪里来？ | `evidence --repo /repo --symbol calculate_tax --variable amount` |
| 有什么参数契约证据？ | `evidence --repo /repo --symbol calculate_tax --contract-evidence` |
| 哪些关系尚未解析？ | `evidence --repo /repo --graph-stats` |

类名也可直接作为 `--symbol`。箭头从基类指向派生类，菱形继承保留经过不同父类的路径。函数箭头从调用方指向被调用方。当前节点入度和出度只数已观察到的不同直接邻居，同一调用者的多个调用点保留行号但只计一次。单向查询的另一侧为 `?`。换用相邻声明的限定名可继续以它为中心追踪。

查询声明被谁引用用 `--symbol calculate_tax --references`。终端默认显示定义、紧邻注释、调用点和行号。用 `--context 2` 展开定义周围的源码，用 `--snippet-lines 1` 展开调用点。需要核对证明时加 `--full`，输出较大，建议重定向到项目外。契约查询仍输出 JSON。

同名时先限定文件，再补行号。只查上游用 `callers`，下游用 `callees`。默认上下游各 5 层，用 `--depth 1` 到 `--depth 5` 指定。每行从调用方读到被调方，当前帧上方是上游，下方是下游。变量按原生形参与实参绑定追踪，遇到不能证明的传递关系停止。每侧边数用 `--max-edges` 限定在 1–80。接口检索会刷新目录，需要显式重建时用 `doc-generate /repo`。未召回时继续阅读源码。

静态调用关系不能证明某次运行实际经过的调用栈。遇到动态派发、外部回调、截断或开放边界，保留未确定结论。沿生产者、字段约束、消费者与实际副作用核对行为。需要参数细节时用 `evidence --help`。

## 修改中

先确定输入和独立预期，再改生产实现。冻结测试的输入、预期和比较逻辑，修改旧测试前说明差异并取得授权。按[测试指南](references/TEST.md)在目标项目运行受影响的用例。

```bash
python -m rqgtest.run --list
python -m rqgtest.run --file tests/test_tax.py
```

## 交付前

```bash
python scripts/quality_guard.py audit /repo --diff-base BASE --json-output /tmp/findings.json
python scripts/quality_guard.py evidence --rule QG004
```

阅读 `修改说明.md`。源码、基线、哈希和机器发现由工具生成。按[规则索引](references/RULES.md)核实报告要求的每项审阅义务。

- ADD 说明新增接口的职责、复用候选、真实调用方，以及不能删除、内联或合并的原因。
- SEM 逐项绑定当前源码证据，核对成功、失败及合法例外。规则与真实合同冲突时记录可复现的误报、漏报和对照，保留原发现。
- 完成架构复核、测试结论与减法复审，核对能否减少分支、状态、重复逻辑和转发层。Git 项目按完整补丁填写提交建议，未经授权不得执行提交或推送。
- 修复新增或恶化的问题，核对触达范围的历史债务。源码变化后重测并重新生成报告。只缺答卷时填写现有报告，避免覆盖已完成的裁决。

用相同范围、模式、Profile 和报告路径只读复核。

```bash
python scripts/quality_guard.py verify /repo --diff-base BASE
```

| 结果 | 下一步 |
|---|---|
| Audit 0 / 3 | 已可复核 / 尚待填写。两者都需要 Verify。 |
| Verify 0 | ACCEPT，交付实际范围、测试结果、报告和剩余限制。 |
| Verify 1 / 3 | 拒绝或报告不完整，按诊断修复。 |
| Verify 5 | REVIEW_REQUIRED，保留兼容性、协议或 Profile 指定的审批。 |
| 2 / 4 | 核实参数、环境或完整性错误。 |

默认使用 normal。仅经授权使用 ignore-diff 全量审计或 cleanup 清零模式，两者不与差分参数混用。裸目录省略 Git 参数，基线和提交建议为 N/A。Git 元数据错误不得冒充裸目录。审计报告独立交付，默认不入 Git。项目使用托管 pre-push 时，确认钩子有效，不覆盖外部钩子或绕过检查。
