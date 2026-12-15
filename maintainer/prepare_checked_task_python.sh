#!/usr/bin/env bash
# 为受认证 _PyTask fixture 准备可重复使用的官方解释器；不构建 RQG。
set -euo pipefail

rqg_task_build_root=${RQG_TASK_PYTHON_BUILD_ROOT:?请设置独立的绝对构建目录 RQG_TASK_PYTHON_BUILD_ROOT}
case "$rqg_task_build_root" in /*) ;; *) echo '构建目录必须是绝对路径' >&2; exit 2 ;; esac
rqg_task_jobs=${RQG_TASK_PYTHON_JOBS:-4}
rqg_task_archive_sha=b5796915dc45ff745cfb4e990a7e7c93d6f546328a102ce31448d69ebc37575c
rqg_task_source="$rqg_task_build_root/Python-3.12.16"
rqg_task_prefix="$rqg_task_build_root/install"
rqg_task_archive="$rqg_task_build_root/Python-3.12.16.tar.xz"
mkdir -p "$rqg_task_build_root"

if [[ ! -f "$rqg_task_archive" ]]; then
    curl --fail --location --retry 2 --output "$rqg_task_archive.tmp" \
        https://www.python.org/ftp/python/3.12.16/Python-3.12.16.tar.xz
    mv "$rqg_task_archive.tmp" "$rqg_task_archive"
fi
printf '%s  %s\n' "$rqg_task_archive_sha" "$rqg_task_archive" | sha256sum --check --status
if [[ ! -d "$rqg_task_source" ]]; then
    tar -xJf "$rqg_task_archive" -C "$rqg_task_build_root"
fi

# 构建参数固定；保留 Makefile 和对象文件供必要的本地增量重试。
rqg_task_recipe='cpython-3.12.16;MODULE_BUILDTYPE=static;disable-shared;ensurepip=no;CFLAGS=-O1'
if [[ -f "$rqg_task_source/.rqg-task-recipe" ]]; then
    [[ "$(cat "$rqg_task_source/.rqg-task-recipe")" == "$rqg_task_recipe" ]] || {
        echo '已有构建参数不同，请选择新的 RQG_TASK_PYTHON_BUILD_ROOT；不自动清理缓存。' >&2
        exit 2
    }
elif [[ -f "$rqg_task_source/Makefile" ]]; then
    echo '已有未识别的 Makefile，请选择新的 RQG_TASK_PYTHON_BUILD_ROOT。' >&2
    exit 2
fi

cd "$rqg_task_source"
if [[ ! -f Makefile ]]; then
    CFLAGS=-O1 ./configure --prefix="$rqg_task_prefix" --disable-shared \
        --with-ensurepip=no MODULE_BUILDTYPE=static
    printf '%s\n' "$rqg_task_recipe" > .rqg-task-recipe
fi
make -j "$rqg_task_jobs"
make altinstall
"$rqg_task_prefix/bin/python3.12" -I -S -B - <<'PY'
import hashlib
import pathlib
import sys
import asyncio.tasks
import asyncio.futures
assert sys.version_info[:3] == (3, 12, 16)
for name in ("_socket", "_ssl", "select", "math", "_asyncio", "_contextvars"):
    module = __import__(name)
    assert getattr(module, "__file__", None) is None, f"{name} 未静态编入解释器"
for module, expected in (
    (asyncio.tasks, "6f6aad82d597fea1800004075b9a2481604da0035f1143af1eb267823ec460e3"),
    (asyncio.futures, "f6daaf2a051fc61ea146811d7d4b4db1cac31d7f4777aa4d10617812d78bd943"),
):
    assert hashlib.sha256(pathlib.Path(module.__file__).read_bytes()).hexdigest() == expected
print(sys.executable)
PY
printf 'RQG_TASK_FIXTURE_PYTHON=%s\n' "$rqg_task_prefix/bin/python3.12"
