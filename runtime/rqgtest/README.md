# rqgtest 0.3.2 (independent Python package)

Python 3.10+ 单元测试框架。测试类声明真实入口、输入和独立预期值；`TestUnit` 负责调用、比较、进程池调度与结果报告。

## 目录

1. [安装与运行](#安装与运行)
2. [编写 TestCase](#编写-testcase)
3. [状态与多组数据](#状态与多组数据)
4. [异常和执行配置](#异常和执行配置)
5. [命令行与结果](#命令行与结果)

## 安装与运行

在 RQG 仓库根目录激活虚拟环境，执行 `python scripts/install_source.py`。只安装测试框架时使用 `python -m pip install ./runtime/rqgtest`。两种方式均使用本仓库内的 Python 包源码。

项目目录：

```text
project/
├── calculator.py
└── tests/
    ├── test_calculator.py
    └── cases/                  # 测试数据与源码样本，不作为 Case 模块加载
```

`calculator.py`：

```python
def add(a, b):
    return a + b
```

`tests/test_calculator.py`：

```python
from calculator import add
from rqgtest import TestCase

class AddCase(TestCase):
    def get_enterpoint(self):
        return add

    def get_input_data(self):
        return ((2, 3),)

    def get_output_data(self):
        return 5

    def equals(self, expected, actual):
        return expected == actual
```

在项目根目录运行 `python -m rqgtest.run`。预期 `TestUnit: 1/1 PASS`。

全量发现允许测试根内任意目录放共享辅助代码。工具模块不会作为 Case 加载，显式选择工具文件会失败。可从源码确认的 Case 仍需放入 `test_*.py`。数据继续放在 `cases/`，加载器约束保持现行合同。

`rqg test` 和 `python -m rqgtest.run` 在读取输入前验证被测对象的源码归属，全量与定向执行采用相同检查。测试根内定义的函数、类和包装器会被拒绝。测试工具可以转导生产模块的原对象。来源无法核实时，结果为 `INVALID` 并附上诊断。
发现 Case 仍由 `--tests-root` 选择。用 `--test-source-root DIR` 加入其他测试源码根，可重复指定。额外根仅用于判断入口归属，全量与定向执行均检查所有声明的根。RQG 主命令同时读取目标项目的 `[tool.repo_quality_guard].test_roots` 和 pytest `testpaths`。独立 SDK 通过命令行声明额外根。


RQG Audit 的 JSON 在 `scan.test_summary.entrypoints` 提供静态来源证据。`TEST_SOURCE` 表示已证明定义来自测试范围，`OUTSIDE_TEST_SOURCE` 表示引用指向测试范围之外的源码，`UNKNOWN` 表示静态证据不足。此字段供核对入口来源使用，最终 QG 与放行结果沿用现行规则。

需要跨语言协议结果时可添加 `--report-v1 output.json`；RQG 只消费正式 `rqgtest/result/v1` 和实际源码 SHA256，不再接受早期实验性 `rqgtest.result.v1` 格式。

## 编写 TestCase

`ITestCase` 是唯一抽象接口，定义下列四个方法。业务测试直接继承 `TestCase` 或 `StatefulTestCase`，类名以 `Case` 结尾。

| 方法 | 职责 |
| --- | --- |
| `get_enterpoint(self)` | 返回生产函数、可调用对象或类对象本身 |
| `get_input_data(self)` | 返回 `(args,)` 或 `(args, kwargs)`，多组样本逐项提供 |
| `get_output_data(self)` | 提供独立确定的预期值，或与输入逐项对应的预期值 |
| `equals(self, expected, actual)` | 消费执行器传入的实际结果，返回 `bool` |

例如调用 `f({"a": 1})`，输入写作 `(({"a": 1},), {})`。类的构造调用也使用普通 `TestCase`，`get_enterpoint()` 返回类本身。

**只有 `TestUnit` 执行生产入口。** 四个 Case 方法只负责提供入口、数据和比较，不主动调用受测函数，不在测试目录定义自有 Runner，也不使用 lambda 包装入口。

## 状态与多组数据

多组独立输入使用 `TestCase`：

```python
def get_input_data(self):
    yield ((2, 3),)
    yield ((-2, 1),)

def get_output_data(self):
    yield 5
    yield -1
```

### 类的实例方法

`get_enterpoint()` 返回未绑定方法；`get_input_data()` 提供实例和方法参数，`TestUnit` 执行实际调用。例：

```python
# 生产代码：Calculator(c).calculate(a, b) -> (a + b) * c
class CalculatorMethodCase(TestCase):
    def get_enterpoint(self):
        return Calculator.calculate

    def get_input_data(self):
        return ((Calculator(10), 2, 3),)

    def get_output_data(self):
        return 50

    def equals(self, expected, actual):
        return expected == actual
```

连续调用同一个实例时，使用 `StatefulTestCase`；每个输入对应一项预期：

```python
class CalculatorSequenceCase(StatefulTestCase):
    def get_enterpoint(self):
        return Calculator.calculate

    def get_input_data(self):
        calculator = Calculator(10)
        yield calculator, (2, 3)
        yield calculator, (4, 5)

    def get_output_data(self):
        yield 50
        yield 90

    def equals(self, expected, actual):
        return expected == actual
```

实例方法和异步入口的可运行示例见 同仓库 `runtime/rqgtest/examples/quickstart`。

输入和预期数据可由 `JSONDataLoader`、`JSONLDataLoader`、`CSVDataLoader`、`PickleDataLoader` 读取 JSON、JSONL、CSV 或可信的单文件 Pickle 序列化记录；Loader 原样输出记录，不自动展开记录内部列表或字典。只接受明确的文件路径，不扫描目录。可选 `preprocessing(source, output)` 由具体项目定义，按需生成 `tests/cases/.cache/` 缓存；输入、预期组数必须相等。

## 异常和执行配置

默认 `Outcome.RETURN` 和 `CaseConfig(process="pool")`。预期异常使用：

```python
from rqgtest import Outcome, CaseConfig

def __init__(self):
    super().__init__(type=Outcome.EXCEPTION, config=CaseConfig(process="main"))
```

此时 `equals` 的 `actual` 为捕获到的异常实例。`process="pool"` 使用本次运行共享的、按可用 CPU 调度的进程池；`process="main"` 在协调进程执行。Stateful 每次操作的预期值若为异常类（如 `ValueError`），该操作按预期异常处理。

## 命令行与结果

```bash
python -m rqgtest.run                                    # 全部测试
python -m rqgtest.run --list                             # 列出 Case
python -m rqgtest.run --file tests/test_calculator.py    # 单文件
python -m rqgtest.run --files tests/test_a.py tests/test_b.py # 多文件
python -m rqgtest.run --case tests/test_calculator.py::AddCase
python -m rqgtest.run --report test-results.json         # 输出 JSON 账本
python -m rqgtest.run --rebuild-cache                    # 清理或强制覆盖本次测试范围的预处理缓存
python -m rqgtest.run --help                             # 其他选项
```

定向选择只加载所选文件，并完整检查被选文件；全量运行严格检查整个测试目录。空匹配、无效合同、输入预期不等长均失败。报告包含 PASS、FAIL、INVALID 及样本结果；源码运行期间被修改则标记 INVALID。

异步入口：`TestCase` 和 `StatefulTestCase` 自动等待 `async def` 返回的 Awaitable，支持同步/异步 Case 混跑，不需要 `is_async` 或新基类。Stateful 的异步状态操作共享事件循环，详情见 同仓库 `runtime/rqgtest/examples/quickstart`。

## 行为协议

一组数据说明一个可观察行为。固定真实入口、输入、预期返回值或异常和比较方式。用例名与样本序号标识执行记录，源码样本保留来源或摘要。预期来自业务合同或独立对照，不能复制当前执行结果。

| 场景 | 判定 |
|---|---|
| 多组独立输入 | 分别执行、分别比较。 |
| 有状态操作 | 按顺序验证，首次不符时停止当前序列。 |
| 非预期异常或结果不符 | 失败，保留样本与实际结果。 |
| 缺输入、预期或合法比较器 | 用例无效，修复测试定义后重新执行。 |
| 缺能力或证据 | 记录未执行或无法判定，不计通过。 |

迁移旧测试时保留真实场景与判定标准。改写仅绑定私有实现的断言、删除重复用例或更换预期前，先说明影响并取得授权。使用 `--report-v1 result.json` 导出跨语言结果。按各语言 SDK 的原生入口执行，保留各自的状态名。

### 检测器示例

同一规则至少准备一个应报和一个不应报的样本。两者都符合预期才算通过。未分析的样本不能充当真阴性。

RQG 使用 `tests/cases/qg/<language>/` 中的源码项目和 `tests/test_qg_corpus.py` 中的语言 Case。通过公开 Audit 的 `--json-output` 比对规则编号、证据、覆盖范围与报告。图算法和执行器协议分别在 Graph 和 rqgtest 自己的测试中验证。

## 其他语言与 SDK 安装

在 rqgtest 源码根目录可用 `python -m pip install .`。Python、C、C++、Java、JavaScript、TypeScript、Go 和 Rust 的入口及最小示例见 `runtime/rqgtest/` 下的 `docs/languages/README.md`。测试数据由项目提供，运行时版本以目标项目的依赖锁为准。

独立 SDK 另有按语言安装的工具。从 SDK 根目录运行 `bash install.sh --project /path/to/project --doctor` 检查工具链。使用独立下载的 SDK 介质时，可运行 `bash install.sh --project /path/to/project --language cpp --offline /path/to/bundle`。Windows 使用 `install.ps1`。这些命令不要求 RQG 仓库自带任何离线依赖。
