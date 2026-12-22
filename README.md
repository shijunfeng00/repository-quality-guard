# Repository Quality Guard

[![Version](https://img.shields.io/github/v/tag/shijunfeng00/repository-quality-guard?label=version&sort=semver)](https://github.com/shijunfeng00/repository-quality-guard/tags)
[![Agent Skill](https://img.shields.io/badge/Agent-Skill-7654b6)](SKILL.md)
[![QG Rules](https://img.shields.io/badge/QG-Rules-167469)](references/RULES.md)
[![License](https://img.shields.io/badge/License-Apache--2.0-274e70)](LICENSE)

[English](README_en.md) · [Agent 使用指南](SKILL.md) · [开发规范](references/DEVELOP_GUIDE.md) · [审计规则](references/RULES.md)

**拒绝 Agent 在几千行 `git diff` 里夹带私货。**

不只是检查 Agent 写出的代码，而是通过可执行规则约束 Agent **应该怎样完成一次高质量代码开发与交付**：先看懂项目现有结构，先找项目里有没有现成实现，再修改代码；修改必须充分披露、解释为什么有必要，测试必须验证真正的功能，最终交付必须拿出以后可以重新检查的证据。

知识库升级后，搜索接口开始报 `KeyError: chunk_id`。Agent 给读取逻辑加了个“保险”。

```python
chunk_id = hit.get("chunk_id")
if not chunk_id:
    continue
```

**报错消失了，搜索结果也跟着消失了。** 假设这次改动让上游漏传了整批结果的必填字段，用户看到的就是“没有匹配内容”。监控里，接口依然返回 HTTP 200。

Repository Quality Guard（RQG）是一款面向 Coding Agent 的跨语言代码质量审计 Skill。它把 API 检索、静态调用图、行为测试和 Git 差分审计用在同一次修改中，帮助你发现那些让故障更难察觉的“修复”。

| 常见问题 | 让 Agent 在动手前查清什么 |
| --- | --- |
| **凭空猜测上下游** | 从结果写入处追到查询投影和消费端。`chunk_id` 在哪一步丢了？哪一层负责保证它存在？ |
| **过度防御性编程** | 外部数据在哪里校验？通过校验后，内部每一层还需要重复判空吗？ |
| **随意兜底、吞掉异常** | 上游违反契约和查询确实无匹配，调用方能区分吗？整批数据被跳过时，哪个测试会失败？ |
| **冗余实现、重复造轮子** | 仓库已有统一的结果解析器吗？新加的兼容分支会不会让两个入口对同一条数据给出不同答案？ |
| **测试绑死内部实现** | 搜索从逐条解析改成批量解析，返回的记录、顺序和异常行为都没变。为什么仅仅删掉一个私有函数，测试就全挂了？ |

**RQG 也审计测试本身。** 比如，测试读取搜索函数的源码，断言里面必须出现 `_parse_hit`。哪怕搜索结果全丢了，只要这个名字还在，测试照样通过。按 [rqgtest 测试规范](references/TEST.md)，应该给定一组已知命中，核对实际返回的 ID 和顺序。RQG 能识别部分直接读取被测源码来判定对错的写法，也会检查比较器是否忽略了实际输出。

## 安装

在项目根目录执行，选择项目级安装。

```sh
npx skills add shijunfeng00/repository-quality-guard
```

也可以直接告诉 Agent：

> 帮我在这个项目安装 RQG，初始化调用图，启用并验证 Git 推送门禁。如果已有其他推送钩子，请保留并告诉我。

`skills add` 只复制 Skill。Agent 按 [SKILL.md](SKILL.md) 完成部署和门禁检查。首次使用需要联网、Git、Python 3.11+、Node.js 18+、npm、Rust 1.99.1、Cargo 和 C/C++ 构建工具，首次编译可能需要数十分钟。

### 从 Git 克隆的源码安装

在 Linux 或 WSL2 中，先确保 Git、Python 3.11+、Node.js 18+、npm、Rust 1.99.1 和 C/C++ 编译器可用。Ubuntu 22.04 自带的 `python3` 是 3.10，请另装受支持的 Python 并显式调用。以下以 Python 3.12 为例，在刚克隆的 RQG 仓库执行。末行使用目标 Git 项目路径，也可填 `.` 先检查 RQG 自己。

```sh
python3.12 -m venv ../rqg-venv
. ../rqg-venv/bin/activate
python scripts/install_source.py
rqg --help
rqg graph stats --repo /path/to/project
```

没有 `python3.12` 时，已安装 uv 的用户可以用 `uv venv --python 3.12 --seed ../rqg-venv` 代替创建虚拟环境的命令。WSL2 请使用 Linux 版 Node.js 和 npm。用 `node -p 'process.platform'` 确认输出为 `linux`，再用 `command -v node npm cargo` 检查执行路径。

Rustup 用户可用 `rustup toolchain install 1.99.1 --profile minimal` 安装工具链，并确认 `cargo` 在 PATH 中。

首次安装会联网获取依赖，默认以 Release + Thin LTO 从源码构建 Graph。可用 `python scripts/install_source.py --build_type fat-lto` 选择 Fat LTO。更新 checkout 后重复运行安装命令。安装器记录 Graph 构建提交，仅在原生编译输入变化或二进制缺失时重新编译。使用 `rqg-bootstrap --github <项目部署目录>` 时默认跟随 GitHub 默认分支的 HEAD，也可加 `--tag v0.22.9` 固定版本。

## 常用命令

在目标项目运行。更多参数可用 `rqg COMMAND --help` 查看。

| 命令 | 用途 |
| --- | --- |
| `rqg api search order` | 检索已有接口。 `rqg api build` 显式导出索引。 |
| `rqg graph stats` | 查看图统计。 `show` 查调用，`path` 查路径，`variable` 查值来源，`contract` 查契约。 |
| `rqg test --list` | 列出测试。用 `--file` 选择文件。 |
| `rqg audit --diff-base BASE` | 审计变更并生成报告。 |
| `rqg rule QG195` | 查看规则和修复建议。 |
| `rqg verify --diff-base BASE` | 以相同范围复核源码与报告。 |

## 自定义 QG Profile

复制[示例 Profile](profiles/qg-example-profile/README.md)，在项目自己的 `profile.json` 中调整规则等级、启停、路径策略和提交规范。项目专属检查可以放在受信任的 `extension.py` 中。

```sh
rqg audit --staged --profile ./quality/profile
rqg verify --staged --profile ./quality/profile
```

Audit 和 Verify 使用相同的 Profile。完整部署时也可以把该目录传给 `runtime/deploy.py --profile`。

## 从需求到交付

可以直接把这样的任务交给 Agent。

> 用 RQG 排查搜索结果丢失。保留现有测试，验证正常命中、确实无匹配和命中项缺少必填字段三种情况。

![修改前用 API 找复用、用 Graph 查影响，修改中用 Graph 回查并验证行为，交付前审计并复核。拒绝时按原因回到代码或报告，复核通过后交付。](assets/workflow.svg)

**修改前**，你明确哪些数据允许缺字段。Agent 用 `rqg api search` 查找已有解析器，用 `rqg graph show` 查看上下游、用 `rqg graph variable` 追踪字段来源，核实实际契约。遇到外部服务或动态调用，结合源码、样本和运行测试确认。

**修改中**，若确认是查询投影漏掉了必填字段，Agent 就修复投影，立即用已知命中验证结果数量和 ID，再用 Graph 回查共享该投影的其他入口。若协议允许缺字段，则按约定处理合法例外。

## 一份 `代码质量审计报告.md`，人、Agent 和审计程序共同使用

- **RQG 审计程序**运行 Audit，按 Git 基线生成差异、源码指纹和待审项。Verify 再读取同一份报告，核对源码是否变化、证据是否匹配、待审项是否完成。
- **Coding Agent** 在原报告里逐项解释为什么改、复用了什么、影响了谁，并附上能复查的源码位置、测试命令和实际结果。
- **人**从同一份报告判断修改有没有超出需求，查看剩余风险，决定是否接受兼容性变化。

拿上面的搜索故障来说，你可以从报告里找到漏掉 `chunk_id` 的那次改动，看到 Agent 为什么修查询投影，以及哪条测试证明有效结果不再被丢弃。

## REJECT 会拦住 Git 推送

启用托管 `pre-push` 后，本地仍可 `git commit`。执行 `git push` 时，钩子检查已跟踪文件与暂存区是否干净、推送对象是否为当前 HEAD，并按项目策略检查提交作者。随后按推送基线重新执行 Verify，读取项目根目录的 `代码质量审计报告.md`。Agent 说“测试通过”不能代替这次复核。

| Verify 结果 | 推送 | 下一步 |
| --- | --- | --- |
| **ACCEPT** | 放行 | 交付变更、测试结果和报告。 |
| **REVIEW_REQUIRED** | 放行并提示 | 人工判断兼容性和风险。允许推送不等于批准合并。 |
| **REJECT** | **阻断** | 实现有误就修复、重测、重新审计。仅缺证据且源码未变就补原报告，再次 Verify。 |
| 报告缺失、失效或校验异常 | **阻断** | 核对报告、基线和运行环境，恢复验证后再推送。 |

**直接改掉检查规则也会被发现。** 完整部署会封存受保护文件的摘要。擅改已封存的 `SKILL.md` 或受保护规则文件会触发 `QG990`，推送被拒绝。本地钩子依赖可信的执行环境。团队若要求所有提交都经过验证，应在受保护分支上要求独立的 CI 检查通过。

## 支持语言

Python · JavaScript · TypeScript · Java · Go · Rust · C · C++ · CSS · HTML
