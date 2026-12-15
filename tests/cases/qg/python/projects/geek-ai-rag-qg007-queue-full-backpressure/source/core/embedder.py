# -*- coding: utf-8 -*-
"""BGE-M3 向量化封装。

模型实例本身是唯一推理资源所有者。所有同步/异步请求进入同一个有界队列，短时间内
到达的多个请求会合并为一次 ``FlagEmbedding.encode`` 调用；FlagEmbedding 再按
配置的 ``batch_size`` 切 GPU 微批次，因此不同请求可以共享实际推理批次。
"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack
from concurrent.futures import Future
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import logging
import os
import queue
import threading
import time
from typing import (
    Any,
    Dict,
    List,
    NamedTuple,
    Optional,
    Protocol,
    Tuple,
    runtime_checkable,
)

import numpy as np

from core.model_source import resolve_huggingface_model_source


@runtime_checkable
class _SparseToDict(Protocol):
    """FlagEmbedding 旧版 sparse 对象的显式 ``to_dict`` 契约。"""

    def to_dict(self) -> Dict[Any, Any]:
        """返回稀疏 token 到权重的映射。

        Returns:
            Dict[Any, Any]: 可归一化为 OpenSearch sparse 字段的 token/weight 映射。
        """


@runtime_checkable
class _SparseIndicesValues(Protocol):
    """FlagEmbedding 旧版 sparse 对象的 ``indices``/``values`` 契约。"""

    indices: Any
    values: Any


_BATCH_WAIT_SECONDS = 0.003
_MAX_BATCH_REQUESTS = 32
_QUEUE_CAPACITY = 256
_STOP = object()


class _DenseRequest(NamedTuple):
    """迁移专用密集向量请求，复用现有 GPU 单所有者推理队列。"""

    texts: List[str]
    queued_at: float
    future: Future[Any]


class BgeM3Embedder:
    """BGE-M3 嵌入模型与跨请求动态批处理资源所有者。"""

    def __init__(
        self,
        model_name: str = "BAAI/bge-m3",
        use_fp16: bool = True,
        batch_size: int = 128,
        top_sparse_terms: int = 256,
        devices: Optional[List[int]] = None,
        show_progress_bar: bool = False,
    ) -> None:
        """初始化 BGE-M3 模型及唯一推理队列。

        Args:
            model_name: FlagEmbedding 模型名。
            use_fp16: 是否使用半精度推理。
            batch_size: 传给 FlagEmbedding 的 GPU 微批次 size。
            top_sparse_terms: 每条 sparse 权重最多保留的 token 数。
            devices: 允许用于 embedding 的 CUDA 设备编号列表；None 表示使用
                FlagEmbedding 默认设备选择策略。
            show_progress_bar: 是否显示 FlagEmbedding 内部进度条。

        Returns:
            None。
        """
        self.model_name = model_name
        self.batch_size = max(1, int(batch_size))
        self.top_sparse_terms = int(top_sparse_terms)
        self.devices = devices
        self.show_progress_bar = bool(show_progress_bar)
        self._log = logging.getLogger(self.__class__.__name__)
        self._requests: queue.Queue[Any] = queue.Queue(maxsize=_QUEUE_CAPACITY)
        self._request_ready = threading.Semaphore(0)
        self._closed = threading.Event()
        self._close_lock = threading.Lock()

        try:
            from FlagEmbedding import BGEM3FlagModel
        except Exception as exc:  # pragma: no cover
            raise RuntimeError(
                "依赖 FlagEmbedding；安装：pip install -U FlagEmbedding\n"
                f"原始错误: {repr(exc)}"
            ) from exc

        model_source = resolve_huggingface_model_source(self.model_name)
        self.model = BGEM3FlagModel(
            model_source, use_fp16=bool(use_fp16), devices=self.devices
        )
        with ExitStack() as warmup_cleanup:
            warmup_cleanup.callback(self.model.stop_self_pool)
            self._warmup()
            warmup_cleanup.pop_all()
        self._worker = threading.Thread(
            target=self._run_batches,
            name="bge-batch",
            daemon=True,
        )
        self._worker.start()

    def _warmup(self) -> None:
        """启动阶段验证 dense/sparse/CUDA 契约，失败时直接阻止服务就绪。"""
        started_at = time.monotonic()
        warmup_texts = [
            "安全生产责任制的基本要求。",
            "重大危险源辨识与分级。",
            "隐患排查治理流程。",
            "应急预案编制要点。",
            "特种作业人员管理规定。",
        ]
        with self._quiet_flag_embedding_progress():
            output = self.model.encode(
                warmup_texts,
                batch_size=min(self.batch_size, len(warmup_texts)),
                return_dense=True,
                return_sparse=True,
                return_colbert_vecs=False,
            )
        dense_vecs = output["dense_vecs"]
        lexical_weights = output["lexical_weights"]
        if dense_vecs is None or len(dense_vecs) != len(warmup_texts):
            raise RuntimeError("BGE warmup dense_vecs 数量与输入不一致")
        if lexical_weights is None or len(lexical_weights) != len(warmup_texts):
            raise RuntimeError("BGE warmup lexical_weights 数量与输入不一致")
        if len(dense_vecs) == 0 or len(dense_vecs[0]) == 0:
            raise RuntimeError("BGE warmup dense_vecs 为空")
        _ = float(dense_vecs[0][0])
        self._log.info(
            "[EmbeddingOutputContract] model=%s native_dense_dtype=%s "
            "transport=python_float index_dtype=float32",
            self.model_name,
            np.asarray(dense_vecs).dtype,
        )
        for sparse in lexical_weights:
            self._sparse_to_plain_dict(sparse)

        # encode() 已同步返回 dense/sparse 结果；多 GPU FlagEmbedding 可能由自己的
        # 模型内部进程池负责执行，不在父进程逐卡创建 CUDA 上下文做伪同步。
        self._log.info(
            "[EmbeddingWarmup] model=%s devices=%s elapsed_ms=%.1f",
            self.model_name,
            self.devices,
            (time.monotonic() - started_at) * 1000.0,
        )

    def close(self) -> None:
        """停止批处理消费者并释放 FlagEmbedding 多进程资源。"""
        with self._close_lock:
            if self._closed.is_set():
                return
            self._closed.set()
        self._requests.put(_STOP)
        self._request_ready.release()
        self._worker.join()
        self.model.stop_self_pool()

    @staticmethod
    def _topk_sparse(weights: Dict[Any, Any], k: int) -> Dict[str, float]:
        """对 sparse 权重做 top-k 截断，避免 OpenSearch 文档体积爆炸。"""
        if not weights:
            return {}
        items: List[Tuple[str, float]] = []
        for key, value in weights.items():
            try:
                token = str(key)
                weight = float(value)
            except (TypeError, ValueError):
                continue
            if weight > 0:
                items.append((token, weight))
        items.sort(key=lambda row: row[1], reverse=True)
        return {token: weight for token, weight in items[: max(1, int(k))]}

    @staticmethod
    def _sparse_to_plain_dict(obj: Any) -> Dict[str, float]:
        """将 FlagEmbedding sparse 输出转换为可 JSON 序列化的字典。

        生产依赖 ``FlagEmbedding==1.3.5`` 的公开契约返回 ``dict``；同时保留
        历史调用曾接受的 ``to_dict()`` 与 ``indices``/``values`` 两种明确结构，
        但不再对未知对象做反射式静默猜测。
        """
        if isinstance(obj, dict):
            return {
                str(key): float(value)
                for key, value in obj.items()
                if value is not None
            }
        if isinstance(obj, _SparseToDict):
            mapping = obj.to_dict()
            if not isinstance(mapping, dict):
                raise TypeError("sparse to_dict() 必须返回 dict")
            return {
                str(key): float(value)
                for key, value in mapping.items()
                if value is not None
            }
        if isinstance(obj, _SparseIndicesValues):
            return {
                str(index): float(value)
                for index, value in zip(
                    list(obj.indices), list(obj.values), strict=True
                )
            }
        raise TypeError(f"不支持的 sparse 返回类型: {type(obj).__name__}")

    def _encode_batch(
        self, texts: List[str], dense_only: bool = False
    ) -> Tuple[List[List[float]], List[Dict[str, float]]]:
        """在唯一 consumer 线程中执行一次合并后的模型调用。"""
        if len(texts) == 0:
            return [], []
        with self._quiet_flag_embedding_progress():
            output = self.model.encode(
                texts,
                batch_size=self.batch_size,
                return_dense=True,
                return_sparse=not dense_only,
                return_colbert_vecs=False,
            )
        dense_vecs = output["dense_vecs"]
        lexical_weights = output["lexical_weights"]
        if dense_vecs is None:
            raise RuntimeError("bge-m3 encode 未返回 dense_vecs")
        if not dense_only and lexical_weights is None:
            raise RuntimeError("bge-m3 encode 未返回 lexical_weights")
        if len(dense_vecs) != len(texts) or (
            not dense_only and len(lexical_weights) != len(texts)
        ):
            raise RuntimeError("bge-m3 encode 返回数量与输入 texts 不一致")

        dense_list: List[List[float]] = []
        for vector in dense_vecs:
            dense_list.append([float(value) for value in vector])

        sparse_list: List[Dict[str, float]] = []
        if dense_only:
            return dense_list, sparse_list
        for weights in lexical_weights:
            plain_weights = self._sparse_to_plain_dict(weights)
            sparse_list.append(self._topk_sparse(plain_weights, self.top_sparse_terms))
        return dense_list, sparse_list

    def _run_batches(self) -> None:
        """持续消费请求并将短时间内到达的请求合并为一次模型调用。"""
        while True:
            self._request_ready.acquire()
            first = self._requests.get_nowait()
            if first is _STOP:
                return
            batch_requests = [first]
            batch_collect_started_at = time.monotonic()
            deadline = batch_collect_started_at + _BATCH_WAIT_SECONDS
            while len(batch_requests) < _MAX_BATCH_REQUESTS:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._request_ready.acquire(timeout=remaining):
                    break
                request = self._requests.get_nowait()
                if request is _STOP:
                    self._requests.put_nowait(_STOP)
                    self._request_ready.release()
                    break
                batch_requests.append(request)

            claimed_requests = []
            for request in batch_requests:
                future = request[2]
                if future.set_running_or_notify_cancel():
                    claimed_requests.append(request)
            batch_requests = claimed_requests
            flattened: List[str] = []
            spans: List[Tuple[int, int, float, Future[Any], bool]] = []
            for request in batch_requests:
                texts, queued_at, future = request
                start = len(flattened)
                flattened.extend(texts)
                spans.append(
                    (
                        start,
                        len(flattened),
                        queued_at,
                        future,
                        isinstance(request, _DenseRequest),
                    )
                )
            run_started_at = time.monotonic()
            batch_wait_ms = (run_started_at - batch_collect_started_at) * 1000.0
            try:
                dense, sparse = self._encode_batch(
                    flattened,
                    all(
                        isinstance(request, _DenseRequest) for request in batch_requests
                    ),
                )
            except (
                OSError,
                RuntimeError,
                TypeError,
                ValueError,
                KeyError,
                AttributeError,
                IndexError,
                AssertionError,
            ) as exc:
                self._log.exception(
                    "[EmbeddingBatch] inference_failed devices=%s batch_items=%d "
                    "requests=%d queue_depth=%d",
                    self.devices,
                    len(flattened),
                    len(spans),
                    self._requests.qsize(),
                )
                for _start, _end, _queued_at, future, _dense_only in spans:
                    future.set_exception(exc)
                continue
            run_ms = (time.monotonic() - run_started_at) * 1000.0
            for start, end, queued_at, future, dense_only in spans:
                result_by_mode = {
                    True: dense[start:end],
                    False: (dense[start:end], sparse[start:end]),
                }
                future.set_result(result_by_mode[dense_only])
                self._log.debug(
                    "[EmbeddingBatch] queue_ms=%.2f batch_wait_ms=%.2f run_ms=%.2f "
                    "request_items=%d batch_items=%d token_estimate=%d queue_depth=%d",
                    (run_started_at - queued_at) * 1000.0,
                    batch_wait_ms,
                    run_ms,
                    end - start,
                    len(flattened),
                    sum(max(1, (len(text) + 3) // 4) for text in flattened),
                    self._requests.qsize(),
                )

    async def submit(
        self, texts: List[str]
    ) -> Tuple[List[List[float]], List[Dict[str, float]]]:
        """异步提交 embedding 请求并等待动态批处理结果。

        Args:
            texts: 待编码文本列表。

        Returns:
            dense 向量与 sparse lexical weights。
        """
        if not texts:
            return [], []
        if self._closed.is_set():
            raise RuntimeError("BgeM3Embedder 已关闭")
        future: Future[Any] = Future()
        request = (list(texts), time.monotonic(), future)
        while True:
            queued = False
            with self._close_lock:
                if self._closed.is_set():
                    raise RuntimeError("BgeM3Embedder 已关闭")
                try:
                    self._requests.put_nowait(request)
                except queue.Full:
                    pass
                else:
                    self._request_ready.release()
                    queued = True
            if queued:
                break
            await asyncio.sleep(0.01)
        return await asyncio.wrap_future(future)

    def encode_dense(self, texts: List[str]) -> List[List[float]]:
        """只计算父块所需的 Dense，而不执行已从 v5 继承的 Sparse head。

        Args:
            texts: 待编码的父块非空正文序列。

        Returns:
            与文本一一对应的 1024 维语义方向向量；不进行 1025D 权重投影。
        """
        if not texts:
            return []
        return self._submit_sync(texts, dense_only=True)

    def encode_dense_and_sparse(
        self, texts: List[str]
    ) -> Tuple[List[List[float]], List[Dict[str, float]]]:
        """同步提交完整 Dense + Sparse 请求，保持查询侧既有契约。

        Args:
            texts: 正文或问题文本序列。

        Returns:
            Dense 向量与 Sparse token 权重，两者均按 texts 的原始顺序排列。
        """
        if not texts:
            return [], []
        return self._submit_sync(texts, dense_only=False)

    def _submit_sync(self, texts: List[str], dense_only: bool) -> Any:
        """通过唯一 consumer 的有界队列同步取得完整或 Dense-only 结果。"""
        future: Future[Any] = Future()
        if dense_only:
            request = _DenseRequest(list(texts), time.monotonic(), future)
        else:
            request = (list(texts), time.monotonic(), future)
        while True:
            queued = False
            with self._close_lock:
                if self._closed.is_set():
                    raise RuntimeError("BgeM3Embedder 已关闭")
                try:
                    self._requests.put_nowait(request)
                except queue.Full:
                    pass
                else:
                    self._request_ready.release()
                    queued = True
            if queued:
                break
            time.sleep(0.01)
        return future.result()

    @contextmanager
    def _quiet_flag_embedding_progress(self):
        """在未启用内部进度条时屏蔽 FlagEmbedding 的 stdout/stderr。"""
        if self.show_progress_bar:
            yield
            return
        with open(os.devnull, "w", encoding="utf-8") as sink:
            with redirect_stdout(sink), redirect_stderr(sink):
                yield

    def forward(
        self, texts: List[str]
    ) -> Tuple[List[List[float]], List[Dict[str, float]]]:
        """保持现有 ``forward`` 别名，统一进入动态批处理资源所有者。"""
        return self.encode_dense_and_sparse(texts)
