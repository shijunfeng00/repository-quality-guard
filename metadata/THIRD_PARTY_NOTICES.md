# Third-party notices

Repository Quality Guard canonical full-repository ZIP 携带锁定的 Python wheelhouse 与 Node 离线 payload，以支持外部 Skill 断网 bootstrap；仓库内 `.agents` 只携带第一方运行代码、规则、精确依赖锁和安装器，不携带 wheel、`node_modules`、tests 或构建缓存。`runtime/install_dependencies.py` 会优先复用精确宿主环境；若随包介质存在则先使用本地锁定依赖，只有本地介质缺失或失效时才执行带硬超时的联网 fallback。

- `rqgtest==0.3.2` — Apache-2.0 — 独立 Python Runtime Package；从固定 GitHub Release Wheel 安装，SHA256 `1e839393f8c41e608b7b964a53c592123209287f9eed3934b04ee53fdb3a34e9`。RQG 不内嵌源码或 Wheel。
- `apted==1.0.3` — MIT — Python AST tree edit distance。
- `tree-sitter==0.26.0` — MIT — Tree-sitter Python binding。
- `tree-sitter-python==0.25.0` — MIT — Python grammar。
- `ruff==0.15.20` — MIT — lint/format quality gate。
- `typescript@5.8.3` — Apache-2.0 — JavaScript/TypeScript AST parser。
- `postcss@8.5.6` — MIT — CSS parser。
- `nanoid@3.3.11` — MIT — PostCSS runtime dependency。
- `picocolors@1.1.1` — ISC — PostCSS runtime dependency。
- `source-map-js@1.2.1` — BSD-3-Clause — PostCSS runtime dependency。

不存在静默 weak-mode fallback。锁定依赖缺失时，完整 canonical ZIP 会优先使用随包 `offline/wheelhouse` 与 `offline/node_modules.zip`；安装态 `.agents` 默认不携带这些二进制文件，但允许本地放入 `offline/` 并由同一安装器优先使用，内置 `.gitignore` 防止其进入项目 Git。没有可用本地介质时，安装器先进行三次每次三秒的网络探测，再明确记录在线安装精确版本，并对安装 subprocess 设置硬超时。设置 `RQG_OFFLINE_ONLY=1` 时完全禁止网络。Node.js/npm/Clang 属系统能力，不打包进 Skill；只有显式 `--install-system` 或 `RQG_INSTALL_SYSTEM_DEPS=1` 才允许安装器调用宿主包管理器。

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
