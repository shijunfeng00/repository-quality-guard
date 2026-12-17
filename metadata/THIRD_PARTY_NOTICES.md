# Third-party notices

RQG 源码包含依赖锁与安装脚本。Python wheelhouse、Node 模块和本机构建缓存由安装环境管理，发行 ZIP 不附带离线依赖包。

- `rqgtest==0.3.2` — Apache-2.0 — 源码位于 `runtime/rqgtest/`。`runtime/dependencies.lock.json` 记录 SDK 版本与源码摘要。安装器可复用已安装的匹配版本，或从锁定源码构建并安装 wheel。
- `apted==1.0.3` — MIT — Python AST tree edit distance。
- `tree-sitter==0.26.0` — MIT — Tree-sitter Python binding。
- `tree-sitter-python==0.25.0` — MIT — Python grammar。
- `ruff==0.15.20` — MIT — lint/format quality gate。
- `typescript@5.8.3` — Apache-2.0 — JavaScript/TypeScript AST parser。
- `postcss@8.5.6` — MIT — CSS parser。
- `nanoid@3.3.11` — MIT — PostCSS runtime dependency。
- `picocolors@1.1.1` — ISC — PostCSS runtime dependency。
- `source-map-js@1.2.1` — BSD-3-Clause — PostCSS runtime dependency。

`runtime/install_dependencies.py` 优先复用本机匹配的依赖，支持本地提供的 `offline/wheelhouse` 和 `offline/node_modules.zip`。缺少依赖时，默认按锁定版本在线安装。设置 `RQG_OFFLINE_ONLY=1` 时须提前准备所需依赖和工具链。

## CodeGraph 1.6.2 source excerpt

RQG `runtime/src/multilang_parser.js` directly retains the `escapeRegExp()` and
`aliasTargetName()` source implementations from CodeGraph 1.6.2
`src/resolution/alias-binding.ts`. The excerpt is used only to recognize the
syntax of bare and object-property aliases. RQG's TypeScript Compiler API remains
the sole authority for lexical scope, module resolution, and declaration identity;
CodeGraph's independent resolver, database, indexer, and daemon are not dependencies.

MIT License

Copyright (c) 2026 Colby Mchenry

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
