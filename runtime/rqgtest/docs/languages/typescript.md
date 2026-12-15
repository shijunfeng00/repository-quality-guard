# TypeScript · Case

开发版 `@rqgtest/node` 要求 Node >=20；已在 TypeScript 5.8.3 下验证编译合同。当前为 ESM 包，不承诺 CJS。已提供 `TestUnit.runStateful` 和 `toResultV1`；Node 22.16.0 / TypeScript 5.8.3 / Vitest 3.2.4 和 pnpm 10.18.3 的离线消费者已完成定向验收；完整跨语言 Release 门禁仍独立执行。

```ts
import { TestCase, TestUnit } from '@rqgtest/node';
import { add } from './calculator.js';

class AddCase extends TestCase<[number, number], number> {
  get_enterpoint() { return add; }
  get_input_data(): ReadonlyArray<readonly [number, number]> { return [[2, 3]]; }
  get_output_data() { return [5]; }
  equals(expected: number, actual: number) { return expected === actual; }
}
const results = await TestUnit.run(new AddCase(), 'AddCase');
```

生产入口真实调用由 `TestUnit` 控制。编译负例与原生 SDK 边界见 [`node/test/`](../../node/test/)；不能把尚未完成的静态 Oracle 审计归入本 SDK。

原生 Vitest 按**文件**选择使用 `vitest run <test-file>`；精确 Case
选择使用 `registerVitestCases(..., selectedCaseIds)`，无匹配 ID 会明确
失败。不要只依赖 `vitest -t` 的无匹配行为（可能全部 skipped 并返回 0）。
`node/test/check-file-selection.mjs` 实际验证未选中文件不导入与不存在文件
非零退出；这是调度边界测试，不是源代码质量审计。
