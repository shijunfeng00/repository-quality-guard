# Graph 源码与构建

Graph 位于 `runtime/rqggraph`。首次构建从 GitHub 浅拉取 Bifrost 的固定提交。安装器用 `crates/select.json` 裁剪、应用 `crates/rqg.patch` 并校验源码树。编译工作区在仓库外，安装结束后清理。

## 核对输入

```bash
python scripts/build_graph_incremental.py --help
python -c 'from pathlib import Path; from scripts.build_graph_incremental import verify_bifrost_tree; print(len(verify_bifrost_tree(Path.cwd())))'
```

`maintainer/development/BIFROST-OVERLAY.json` 中的 source_tree 和构建记录的 bifrost_gitlink 对应 crates 目录的构建输入树。restored_tree 对应编译使用的 Bifrost 源码树。更新时必须一起复核清单、补丁和来源。

## 本地开发

在仓库根目录执行 `python scripts/install_source.py`。手工构建时先执行 `python runtime/rqggraph/crates/restore.py /tmp/rqg-graph-src`，路径必须尚不存在。进入该目录执行 `cargo build --locked --features flow --bin rqg-graph`，将 RQG_GRAPH_CLI 指向新程序。

Cargo 使用 Cargo.lock 从 crates.io 获取锁定的第三方包。无需下载他人的 Cargo 缓存、vendor 或二进制包。默认开发安装运行 `python scripts/install_source.py`。本地已有 Graph 时可用 `--rebuild-graph` 重建。

维护者的 `scripts/build_graph_incremental.py` 使用发行优化参数，允许首次构建，默认将缓存写到用户目录。仅在希望拒绝 Store 重编时传 `--require-store-cache`。显式选择 `--offline` 前需准备 Cargo 缓存，并将 RQG_BIFROST_GIT 指向含固定提交的本地 Git 仓库。

## 平台发行

构建前后由 maintainer/graph_build_manifest.py 的 capture 和 finish 核对命令、工具链、源码和二进制。参数以对应 --help 和 .github/workflows/graph-runtime.yml 为准。安装使用匹配平台的资产、原始构建记录和可信 SHA256。修改 Rust 源码、清单或 Cargo.lock 后不可直接沿用旧资产。
