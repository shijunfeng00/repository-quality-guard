# @rqgtest/node

Native JavaScript/TypeScript SDK for rqgtest. **ESM-only**, Node.js >=20; no production dependencies or Python/RQG runtime requirement. The SDK implements standard `TestCase`, `StatefulTestCase` and `TestUnit` contracts, not a replacement for Vitest.

Build from source using TypeScript 5.8.3 and Node 22 type declarations (`@types/node` 22.19.7): `npm run build`. In a separate project, install a packaged `.tgz` using `npm install --offline ./rqgtest-node-0.2.6-dev.0.tgz`. Runtime consumers do not need either development type package.

TypeScript users implement all four Case methods and directly extend one standard Case root. JavaScript users must enable `checkJs` and supply JSDoc types; `npm run test:checkjs` tests the SDK fixtures but does not automatically type-check the consuming project. TypeScript cannot statically prove direct ancestry or prohibit unrelated extra members. Runtime registration rejects indirect/nonstandard Case objects; extra members are not currently forbidden.

`registerVitestCases(it, cases, selectedCaseIds?)` accepts the real `it` exported by Vitest and delegates each Case to `TestUnit`. Exact `selectedCaseIds` fails if a requested ID is missing. **Do not use native Vitest `-t` as a strict no-match contract**: Vitest may exit successfully when all tests are skipped. Native file selection is provided by Vitest, which still imports each selected file.

Each registration can specify `sourceFiles` to check production-file SHA256 before and after the Case run; a mutation fails with `INVALID`. `toResultV1` emits the observed PASS/FAIL/INVALID ledger and SHA256 source identities. The executor does not implement source-level Oracle independence analysis; that belongs to RQG.
