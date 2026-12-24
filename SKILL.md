---
name: repository-quality-guard
description: 在新增功能、修复缺陷和重构时，先检索可复用接口、追踪调用与数据流，开发中运行受影响测试，交付前审计 Git 差异并复核修改证据。也支持裸目录审计。
metadata:
  version: "0.22.9"
  status: stable
---

# Repository Quality Guard

**开始开发任务时，必须先读取并遵循本 Skill 的 [DEVELOP_GUIDE.md](references/DEVELOP_GUIDE.md)，再分析上下游、制定实现方案或修改代码。** 按当前任务阅读项目指令和相关计划，以完整行为为单位实现和验证，最后集中审计。只做代码审查时，先确认用户指定的比较范围，保留现场，不擅自改代码。

## 入口与首次使用

已安装命令时，在目标项目运行 `rqg --help`，按需查看 `rqg graph --help`、`rqg graph show --help` 等子命令帮助。仅复制 Skill 时，将下文的 `rqg` 替换成 `python3 /实际安装目录/scripts/quality_guard.py`，工作目录仍为目标项目。

用户要求在 Git 项目中安装 RQG 时，默认由你完成下文的完整部署和托管推送门禁安装，再验证 Graph。若用户只要试用、仅复制 Skill 或明确不要钩子，按指定范围操作。单纯使用已有 Skill 不自动变更 Git 配置。裸目录无需 Git 钩子。

先执行 \`rqg install\`。首次从源码安装使用 \`python3 scripts/quality_guard.py install\`。安装负责联网准备 Tree-sitter 和其他依赖及构建 Graph。安装后执行下面的查询，看到图统计且退出码为 0 后报告成功。

```sh
python3 .agents/skills/repository-quality-guard/scripts/quality_guard.py graph stats --repo .
```


安装器优先复用当前 Python 和工具。遇到 Python 不兼容或依赖冲突时，会自动使用缓存中的专用环境。新编译默认使用 Release + Fat LTO，需要更快构建时可给安装命令传 `--build_type=thin-lto` 或 `--build_type=debug`。已封存的部署可直接用 `python3 /实际安装目录/scripts/quality_guard.py` 查询。

源码模式下，Audit 和 Verify 默认按目标项目目录名精确匹配内置 Profile，未匹配时使用通用策略。用户指定可信 Profile 时，两条命令都传入相同的 `--profile NAME` 或 `--profile /绝对路径/配置目录`。相对路径先按用户所在目录解析。

## 修改前 · 确定行为与边界

1. 读项目指令和已指定计划的当前节点，确认允许修改的范围、基线及验收条件。记录已有工作树和暂存区改动，区分用户工作与本次任务。
2. 用业务规则、协议或已确认的故障样本确定输入和独立预期。修缺陷时先复现，补一个应当放行的对照。结果不确定时先做最小实验，区分依赖缺失、调用错误、结果消费错误和环境问题。
3. 查已有实现，读定义、调用方和相关测试。核实谁产生数据、谁消费结果、谁负责资源释放。确认能复用什么、还缺什么、哪些外部行为必须保留，再开始修改。

按问题选用查询。以下 `refund`、`amount` 和文件路径替换为项目中的实际名称。

| 问题 | 命令 |
| --- | --- |
| 是否已有实现金额计算的接口？ | `rqg api search "订单金额" "order amount" --limit 5` |
| 这一行属于哪个声明，上下游是谁？ | `rqg graph show --file src/order.py --line 42` |
| 哪些地方引用了这个声明？ | `rqg graph show --symbol refund --references` |
| 从退款到计价是否存在调用路径？ | `rqg graph path --symbol refund --to price` |
| 金额来自哪个绑定？返回字典有哪些必有和可选键？ | `rqg graph variable --symbol refund --variable amount` |
| 参数受哪些契约约束？ | `rqg graph contract --symbol refund --json` |

检索无结果时试用符号原名、用户语言和英文关键词，再读源码。检索默认在项目外刷新索引，显式导出用 `rqg api build --output DIR`，检索时传相同的 `--output DIR`。

调用图默认上下各五层，用 `--depth 1` 查看相邻节点。函数箭头由调用方指向被调用方，类继承箭头由基类指向派生类。引用和调用分开核实。单个调用点有证明时，整条路径仍可能是 MAY。遇到开放边界、动态回调、截断或覆盖缺口，记录不确定性，结合源码和运行测试核实。

## 修改中 · 每完成一个行为就验证

围绕同一功能连续完成必要的上下游改动。参考[测试指南](references/TEST.md)，用 `rqg test --list` 找到受影响的入口，例如运行 `rqg test --file tests/test_order.py`。采用其他测试框架的项目使用原生测试命令。按行为选择验证时机，无需每编辑一个文件就做整库审计。

| 开发中发现 | 立即执行 |
| --- | --- |
| 准备新增接口、并行实现或默认值 | 回查复用候选和生产者契约。已有能力可用就接入。区分必填字段和真正可选字段，按约定传播错误。 |
| 共享接口、返回结构或副作用发生变化 | 回到影响分析，重查调用方、覆写和相关测试。超出授权范围时先说明影响，继续独立工作。 |
| 一个功能已可运行 | 从真实入口检查成功、失败和边界输入，核对输出与副作用。读本次 diff，移除无关改动和重复路径。 |
| 正例或反例失败 | 保存首败输入和实际结果，沿调用链定位根因，修复后先重跑失败用例，再覆盖关联调用方。 |
| 原测试与新需求冲突 | 说明原契约、新要求、受影响用例和建议差异，获得明确授权后才可更改原测试。 |

例如，整单实付 80 元却退了 100 元时，先查退款使用的是实付记录还是商品原价，再验证折扣单和无折扣单。测试的预期来自退款约定，不能从新实现反推。

可按项目选择先写测试，或先用独立依据验证再固化用例。新增测试可直接编写。未经授权不得删除、跳过、替换旧测试、放宽断言，或借夹具、辅助代码和配置改变其语义。禁止为通过验收而屏蔽规则或放宽 Profile。

## 交付前 · 审计并补充证据

按验收范围运行关联回归，再对最终变更执行 Audit。下面以双方约定的 Git 起点为例，把 `BASE` 替换为真实引用。只验暂存内容时两次都改用 `--staged`，确保测试覆盖实际暂存版本。裸目录省略 Git 参数，基线与提交建议为 N/A。Git 元数据错误需单独处理。

```sh
rqg audit --diff-base BASE
```

把 `代码质量审计报告.md` 作为审计程序、Agent 和人类审查者共用的交付记录。在 Audit 生成的原报告中填写审阅项，保留程序生成的基线、源码指纹和发现。按[规则索引](references/RULES.md)核实每项义务，向人类审查者明确指出待决事项及取舍。Verify 必须读取同一份报告。

- ADD 说明新增接口的职责、复用候选、真实调用方，以及不能删除、内联或合并的原因。
- SEM 逐项绑定当前源码证据，核对成功、失败及合法例外。规则与真实合同冲突时记录可复现的误报、漏报和对照，保留原发现。
- 完成架构复核、测试结论与减法复审，核对能否减少分支、状态、重复逻辑和转发层。Git 项目按完整补丁填写提交建议，未经授权不得执行提交或推送。
- 用 `rqg rule QG004` 查实际命中的规则，修复新增或恶化的问题，核对触达范围的历史债务。源码变化时按下表重新验证。Audit 退出 3 表示报告仍有待办，退出 0 也要复核。

## Verify · 根据原因返回对应步骤

使用 Audit 的同一范围、模式、Profile 和报告路径。Verify 只读检查报告。

```sh
rqg verify --diff-base BASE --details
```

| 结果 | 下一步 |
| --- | --- |
| 0 · ACCEPT | 交付修改范围、实际测试、报告和剩余限制。提交或推送仍需授权。 |
| 1 · REJECT | 读具体规则与证据。实现问题回到修改中，修复并重测，重新 Audit、补充新报告、再 Verify。若定位到答卷错误且源码和范围都未变，仅修正原报告后再 Verify。 |
| 3 · 报告契约未通过 | 若只缺证据，填写原报告后再 Verify，保留已有有效答卷。若源码、基线或范围已变，重新核对影响、测试和 Audit，按新证据作答。 |
| 5 · REVIEW_REQUIRED | 列出受影响接口、调用方、行为差异和待决定的取舍，交给有权审批的人。决定导致代码变化时重新进入开发流程。 |
| 2 / 4 · 执行异常 | 核实参数、环境和安装完整性，修复后重跑失败步骤。缺少环境时明确记录未验证项。 |

返回前一步只调整工作流程，保留用户的源码、暂存区和已有审查记录。相同问题再次出现时，记录最小复现与阻塞原因，避免反复执行相同命令。

默认使用 normal。仅经授权使用 ignore-diff 全量审计或 cleanup 清零模式，两者不与差分参数混用。安装托管钩子时将根目录报告加入 Git 忽略范围，报告留在本地，独立交付。若已被跟踪，告知用户，由用户决定是否移出索引。

经授权全量复审时可用 `rqg audit . --mode ignore-diff --semantic-cache` 读取同一项目的上次报告。相同快照保留已填内容。快照变化后，证据匹配的旧说明仅作草稿。核实函数、调用方和上下游契约，修复真实问题，再用当前证据逐项裁决。Verify 始终重新扫描。

### 本次 Verify 的人工延期

有权审批人可以在仓库外准备一次延期确认 JSON，再执行 `rqg verify --mode ignore-diff --review-deferral FILE`。该记录包含 `schema`（值为 `rqg-review-deferral-v1`）、当前干净 Git checkout 的完整 `commit`、当前报告 UTF-8 文本（统一换行）的 `report_sha256`、`approver`、`reason` 和要延期的 `items`（SEM ID 数组）。源码仓库的推送钩子可仅在本次推送设置 `RQG_PREPUSH_REVIEW_DEFERRAL` 指向同一文件，并用已授权的 ignore-diff 模式复验。

只允许尚待裁决的低置信度 Info 语义项。当前报告仍保留这些项目，延期不会进入审阅缓存。若其余报告证据完整，Verify 以 REVIEW_REQUIRED 返回。已标记为阻断的裁决、绝对阻断、中高置信度项目和架构审阅继续按原合同校验。

## Git 推送门禁

1. 在宿主项目根目录执行 `git rev-parse --git-path hooks/pre-push`，检查钩子内容和执行权限。若为非 RQG 钩子，保留原文件并报告冲突。发现共享 hooksPath 时先确认影响范围。RQG 源码仓库自身仅使用 `python maintainer/install_dev_hooks.py .`，不要安装宿主钩子。

   完整部署使用项目外的可信 RQG 源码。若只有 skills add 的副本，先确认来源、备份本地定制，并将完整源码复制到项目外的独立目录，避免对安装目录原地部署或跟随共享符号链接写入。缺文件时从用户认可的同版发布源恢复。部署会替换目标目录，不覆盖未获授权的本地改动。执行以下命令，替换实际路径。有可信 Profile 时将 `--profile NAME_OR_PATH` 传给安装器。

   ```sh
   RQG=/path/to/trusted-rqg-source
   DEST=.agents/skills/repository-quality-guard
   python3 "$RQG/scripts/quality_guard.py" install --destination "$DEST"
   ```

   已有完整部署的新克隆跳过上述安装命令。确认 `installed/POLICY.json` 存在且策略正确，再执行下列步骤。安装器可重复运行，更新 RQG 后也应刷新托管钩子。

   ```sh
   python3 .agents/skills/repository-quality-guard/scripts/git_hook_install.py .
   git rev-parse --git-path hooks/pre-push
   ```

   核对 READY、实际生效文件的托管标记和可执行权限，确认推送环境能找到 Python，再运行 Graph 初始化。分别报告 Skill、Graph、门禁状态。验证安装不需要向远端推送。缺少策略文件或钩子未就绪时，明确报告未启用。

2. 获授权推送前确认目标为当前 HEAD，已跟踪文件和暂存区干净。宿主钩子默认以 HEAD 和远端提交的共同祖先为基线，新分支优先与 `origin/main` 求共同祖先，否则取根提交。核对作者策略，用相同基线和已部署策略生成并填写项目根的 `代码质量审计报告.md`。暂存区预检不能替代最终 HEAD 的复核。
3. 托管 pre-push 在推送时重新执行 Verify。退出 0 放行，5 提示人工审查并放行，其他退出码均拦截。放行不授予推送或合并权限。被拒绝时保留诊断，按上表处理，不绕过钩子。
4. 受保护文件摘要不符时，保留 QG990 证据，核对可信发布源并恢复完整部署。不得修改审计工具、策略或摘要以使当前补丁通过。
