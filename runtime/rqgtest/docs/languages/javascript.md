# JavaScript · 当前边界

使用与 TypeScript 相同的 `@rqgtest/node` ESM 运行时及 `TestCase`、`TestUnit`；普通 JS 类必须直接继承标准 Case 根类。

JavaScript 通过 `// @ts-check` 与 JSDoc `@extends {TestCase<[Input], Expected>}` 建立静态签名合同；需显式运行 `tsc --allowJs --checkJs --noEmit --strict`，否则**只证明了运行期 Case 校验，不能宣称静态合同通过**。正反例见 `node/test/fixtures/js/`，在 Node 22.16.0 / TypeScript 5.8.3 的独立 JS 项目中已验证静态正反例；未执行 checkJs 的项目不可声称静态约束成立。

当前可复现运行时样本为 [`node/test/fixtures/behavior.mjs`](../../node/test/fixtures/behavior.mjs)。`TestUnit.runStateful` 可执行异步有状态 Case；`toResultV1` 只投影已执行账本，不再次执行生产代码。不需要 Python、JNI 或 C 共享库；Vitest 只承担原生发现与调度。同步/异步操作由 TestUnit 执行；执行超时应由上层调度器配置，不在 TestUnit 内部强制实现。
