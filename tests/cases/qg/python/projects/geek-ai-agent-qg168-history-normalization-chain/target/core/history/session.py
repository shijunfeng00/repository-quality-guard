# -*- coding: utf-8 -*-
"""
session.py

单个会话历史对象。
"""

from __future__ import annotations

import threading
from typing import Dict, List, Optional, TYPE_CHECKING, Any, Mapping

from .common import (
    AIMessage,
    BaseChatMessageHistory,
    BaseMessage,
    HumanMessage,
    Json,
    SystemMessage,
    now_ts,
    warn_unknown_tool_name,
)
from .store import SQLPersistentDict

if TYPE_CHECKING:
    from core.context_limiter import ContextLimiter
    from .manager import HistorySessionManager


class HistorySession(BaseChatMessageHistory):
    """维护单个会话历史记录。"""

    def __init__(
        self,
        system_prompt: Optional[str] = None,
        title: Optional[str] = None,
        session_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        manager: Optional[HistorySessionManager] = None,
        limiter: Optional[ContextLimiter] = None,
        records: Optional[List[Json]] = None,
        created_at: Optional[int] = None,
        updated_at: Optional[int] = None,
        minio_config: Optional[Dict[str, object]] = None,
        request_timeout: float = 30.0,
    ) -> None:
        """
        初始化单个会话。

        Args:
            system_prompt: 可选 system prompt。
            title: 会话标题。
            session_id: 会话 ID。
            tool_name: 会话所属 tool_name。
            manager: 历史管理器。
            limiter: 上下文裁剪器。
            records: 原始历史记录。
            created_at: 创建时间戳。
            updated_at: 更新时间戳。
            minio_config: 恢复历史消息中 minio:// 文件来源时使用的 MinIO 配置。
            request_timeout: 恢复远程历史文件时使用的请求超时时间。
        """
        self._lock = threading.RLock()
        self._manager = manager
        self._closed = False
        self._limiter = limiter
        self._session_id: Optional[str] = session_id
        self._tool_name: Optional[str] = tool_name.strip() if isinstance(tool_name, str) and tool_name.strip() else None
        self._title: Optional[str] = title
        self._records: List[Json] = [] if records is None else self._normalize_records(records)
        self._minio_config = None if minio_config is None else dict(minio_config)
        self._request_timeout = float(request_timeout)
        self._agent_state = SQLPersistentDict(owner=self)
        self.created_at = now_ts() if created_at is None else int(created_at)
        self.updated_at = self.created_at if updated_at is None else int(updated_at)

        if records is None and system_prompt is not None and system_prompt.strip() != '':
            self._records.append(
                {
                    'role': 'system',
                    'content': system_prompt.strip(),
                }
            )

    def _normalize_records(self, records: List[Json]) -> List[Json]:
        """恢复 records 中的 UploadedFile 文件块。"""
        return [self._normalize_record(record) for record in records]

    def _normalize_record(self, record: Json) -> Json:
        """恢复单条 record 中的文件块。"""
        content = record.get('content')
        if not isinstance(content, list):
            return dict(record)
        out = dict(record)
        out['content'] = self._normalize_content_blocks(content)
        return out

    def _normalize_content_blocks(self, content: List[Json]) -> List[Json]:
        """恢复 content blocks 中的 file 字段为 UploadedFile。"""
        blocks: List[Json] = []
        for item in content:
            item_type = item.get('type')
            if item_type == 'text':
                blocks.append({'type': 'text', 'text': str(item.get('text', ''))})
                continue
            if item_type == 'file':
                blocks.append({'type': 'file', 'file': self._file_from_value(item.get('file'))})
                continue
            if item_type in {'image', 'image_pil'}:
                file_value = item.get('file') or item.get('file_json')
                if file_value is None and isinstance(item.get('file_origin'), str):
                    file_value = {'origin_url': item['file_origin'], 'filename': 'uploaded_file'}
                if file_value is None:
                    raise ValueError(f"旧图片 block 缺少可恢复的 file 信息: {item_type}")
                blocks.append({'type': 'file', 'file': self._file_from_value(file_value)})
                continue
            raise ValueError(f'未知 content block.type: {item_type}')
        return blocks

    def _file_from_value(self, value: Any) -> Any:
        """从 UploadedFile 或其 JSON 结构恢复文件对象。"""
        from sse.uploaded_file import UploadedFile

        if isinstance(value, UploadedFile):
            return value
        if isinstance(value, Mapping):
            return UploadedFile(
                minio_config=self._minio_config,
                request_timeout=self._request_timeout,
            ).deserializable(dict(value))
        raise TypeError(f'file block 需要 UploadedFile 或其 JSON 结构，当前类型: {type(value).__name__}')

    @property
    def session_id(self) -> Optional[str]:
        """
        返回会话 ID。

        Returns:
            Optional[str]: 会话 ID。
        """
        return self._session_id

    @property
    def title(self) -> Optional[str]:
        """
        返回当前会话标题。

        Returns:
            Optional[str]: 当前会话标题。
        """
        self._touch()
        return self._title

    @title.setter
    def title(self, value: Optional[str]) -> None:
        """
        设置会话标题并立即持久化。

        Args:
            value: 会话标题。
        """
        with self._lock:
            self._ensure_open()
            self._touch()
            self._title = value
            self._persist_session_metadata()

    @property
    def tool_name(self) -> str:
        """
        返回当前会话所属 tool_name。

        Returns:
            str: 当前 tool_name。
        """
        with self._lock:
            self._touch()
            if self._tool_name is None:
                self._tool_name = warn_unknown_tool_name(self.__class__.__name__, self._session_id)
                self._persist_session_metadata()
            return self._tool_name

    @property
    def system_prompt(self) -> Optional[str]:
        """
        返回当前 system prompt。

        Returns:
            Optional[str]: 当前系统提示词；若未设置则返回 None。
        """
        self._touch()
        if not self._records:
            return None

        first = self._records[0]
        if first['role'] != 'system':
            return None

        content = first['content']
        if isinstance(content, str):
            return content
        return None

    @property
    def agent_state(self) -> SQLPersistentDict:
        """返回可自动持久化的 agent 状态字典。"""
        self._touch()
        return self._agent_state

    @agent_state.setter
    def agent_state(self, value: Dict[str, Any]) -> None:
        """整体替换 agent 状态并立即持久化。"""
        with self._lock:
            self._ensure_open()
            self._replace_agent_state(value, persist=True)

    def _replace_agent_state(self, value: Optional[Dict[str, Any]], persist: bool = False) -> None:
        """替换 agent_state；仅供历史加载和 clear 使用。"""
        self._agent_state = SQLPersistentDict(value or {}, owner=self)
        if persist:
            self._touch()
            self._persist_agent_state()

    def _on_agent_state_changed(self) -> None:
        """agent_state 深层变更后的统一持久化入口。"""
        with self._lock:
            self._ensure_open()
            self._touch()
            self._persist_agent_state()

    @property
    def minio_config(self) -> Optional[Dict[str, object]]:
        """返回历史消息远程文件恢复所需的 MinIO 配置副本。"""
        if self._minio_config is None:
            return None
        return dict(self._minio_config)

    @property
    def request_timeout(self) -> float:
        """返回远程历史文件恢复超时时间。"""
        return self._request_timeout

    def _ensure_open(self) -> None:
        """确保会话对象未失效。"""
        if self._closed:
            raise RuntimeError(
                f'session_id={self._session_id!r} 的 HistorySession 已失效，禁止继续使用旧对象。'
            )

    def _touch(self) -> None:
        """刷新访问时间。"""
        self.updated_at = now_ts()
        if self._manager is not None:
            self._manager._touch_session(self._session_id)

    def _persist(self) -> None:
        """保存会话元信息；保留给少量内部调用使用。"""
        self._persist_session_metadata()

    def _persist_session_metadata(self) -> None:
        """只保存会话元信息。"""
        if self._manager is not None:
            self._manager._save_session_metadata(self)

    def _persist_agent_state(self) -> None:
        """只保存 agent_state。"""
        if self._manager is not None:
            self._manager._save_agent_state(self)

    def _persist_appended_record(self, seq: int, record: Json) -> None:
        """只追加保存一条历史消息。"""
        if self._manager is not None:
            self._manager._append_record(self, seq=seq, record=record)

    def _persist_replaced_record(self, seq: int, record: Json) -> None:
        """只替换保存一条历史消息。"""
        if self._manager is not None:
            self._manager._replace_record(self, seq=seq, record=record)

    def _persist_clear(self) -> None:
        """清空保存层中的当前会话内容。"""
        if self._manager is not None:
            self._manager._clear_session_data(self)

    def _invalidate(self) -> None:
        """使当前对象失效。"""
        self._closed = True

    def set_title(self, title: Optional[str]) -> None:
        """
        设置会话标题。

        Args:
            title: 会话标题；传入 None 表示清空标题。

        Returns:
            None
        """
        self.title = title

    def get_title(self) -> Optional[str]:
        """
        返回会话标题。

        Returns:
            Optional[str]: 当前会话标题。
        """
        return self.title

    def add_system(self, system_prompt: str) -> None:
        """
        追加第一条 system 消息。

        Args:
            system_prompt: 系统提示词。

        Returns:
            None
        """
        with self._lock:
            self._ensure_open()
            self._touch()
            if self._records:
                raise ValueError('已有历史记录时不能再 add_system，请改用 update_system。')
            record = {'role': 'system', 'content': system_prompt}
            self._records.append(record)
            self._persist_appended_record(seq=len(self._records) - 1, record=record)

    def update_system(self, system_prompt: str) -> None:
        """
        覆盖首条 system prompt。

        Args:
            system_prompt: 系统提示词。

        Returns:
            None
        """
        with self._lock:
            self._ensure_open()
            self._touch()
            if not self._records or self._records[0]['role'] != 'system':
                raise ValueError('update_system 要求首条历史消息必须已经是 system。')
            record = {
                'role': 'system',
                'content': system_prompt,
            }
            self._records[0] = record
            self._persist_replaced_record(seq=0, record=record)

    def _build_file_block(self, uploaded_file: Any) -> Json:
        """将 UploadedFile 归一化为内部 file block。"""
        file = self._file_from_value(uploaded_file)
        if not file.enable_export('image'):
            raise ValueError(f"HistorySession.add_user 只接受可作为图片输入的文件: {file.filename}")
        return {'type': 'file', 'file': file}

    def add_user(
        self,
        content: str,
        files: Optional[List[Any]] = None,
    ) -> None:
        """
        追加一条用户消息。

        Args:
            content: 用户文本。
            files: 可选图片文件列表；元素必须是 UploadedFile 或其序列化结构。

        Returns:
            None
        """
        with self._lock:
            self._ensure_open()
            self._touch()
            if files:
                blocks: List[Json] = [{'type': 'text', 'text': content}]
                for file in files:
                    blocks.append(self._build_file_block(file))
                record = {
                    'role': 'user',
                    'content': blocks,
                }
            else:
                record = {
                    'role': 'user',
                    'content': content,
                }
            self._records.append(record)
            self._persist_appended_record(seq=len(self._records) - 1, record=record)

    def add_assistant(self, content: str, tool_calls: Optional[List[Json]] = None) -> None:
        """
        追加一条 assistant 消息。

        Args:
            content: 助手文本内容。
            tool_calls: 可选 OpenAI-compatible tool_calls。

        Returns:
            None
        """
        with self._lock:
            self._ensure_open()
            self._touch()
            record: Json = {
                'role': 'assistant',
                'content': content,
            }
            if tool_calls is not None:
                record['tool_calls'] = list(tool_calls)
            self._records.append(record)
            self._persist_appended_record(seq=len(self._records) - 1, record=record)

    def add_tool(
        self,
        tool_call_id: str,
        content: str,
        name: Optional[str] = None,
    ) -> None:
        """
        追加一条 OpenAI-compatible tool 消息。

        Args:
            tool_call_id: 对应 assistant.tool_calls 中的调用 ID。
            content: 工具返回给模型的文本。
            name: 可选工具名。

        Returns:
            None
        """
        with self._lock:
            self._ensure_open()
            self._touch()
            record: Json = {
                'role': 'tool',
                'tool_call_id': tool_call_id,
                'content': content,
            }
            if name is not None:
                record['name'] = name
            self._records.append(record)
            self._persist_appended_record(seq=len(self._records) - 1, record=record)

    def add(
        self,
        role: str,
        content: str,
        files: Optional[List[Any]] = None,
    ) -> None:
        """
        按 role 追加消息。

        Args:
            role: system / user / assistant。
            content: 文本内容。
            files: 可选图片文件，仅 user 允许。

        Returns:
            None
        """
        if role == 'system':
            if files:
                raise ValueError('system 消息不支持 files')
            if self._records:
                self.update_system(content)
            else:
                self.add_system(content)
            return

        if role == 'user':
            self.add_user(content, files=files)
            return

        if role == 'assistant':
            if files:
                raise ValueError('assistant 消息不支持 files')
            self.add_assistant(content)
            return

        raise ValueError(f'不支持的 role: {role}')

    def records(self, ignore_limit: bool = False) -> List[Json]:
        """
        返回历史记录。

        Args:
            ignore_limit: 是否忽略 limiter，直接返回完整原始历史。

        Returns:
            List[Json]: 历史记录。
        """
        self._touch()
        return self._limited_records(ignore_limit=ignore_limit)

    def _content_to_openai_content(
        self,
        content: List[Json],
        mode: str = 'multimodal',
    ) -> List[Json]:
        """将内部内容块转为 OpenAI-compatible content。"""
        blocks: List[Json] = []

        for item in content:
            item_type = item['type']

            if item_type == 'text':
                blocks.append({'type': 'text', 'text': str(item['text'])})
                continue

            if item_type == 'file':
                file = self._file_from_value(item['file'])
                if mode == 'resources':
                    blocks.append({
                        'type': 'text',
                        'text': f"[文件: filename={file.filename}, type={file.content_type or file.type}]",
                    })
                    continue
                if mode == 'frontend' and isinstance(file.origin_url, str) and file.origin_url.strip():
                    url = file.origin_url
                else:
                    url = file.export('data_url')
                blocks.append({'type': 'image_url', 'image_url': {'url': url}})
                continue

            raise ValueError(f'未知 content block.type: {item_type}')

        return blocks

    def _openai_content_to_internal(self, content: List[Json]) -> List[Json]:
        """将 OpenAI-compatible content 转为内部内容块。"""
        blocks: List[Json] = []

        for item in content:
            item_type = item.get('type')

            if item_type == 'text':
                blocks.append({'type': 'text', 'text': str(item.get('text', ''))})
                continue

            if item_type == 'image_url':
                image_url = item.get('image_url')
                if not isinstance(image_url, dict):
                    raise ValueError('image_url block 缺少 image_url 对象')

                url = image_url.get('url')
                if not isinstance(url, str) or not url.strip():
                    raise ValueError('image_url block 缺少有效 url')

                from sse.uploaded_file import UploadedFile

                uploaded_file = UploadedFile(
                    content=url,
                    origin_url=url,
                    minio_config=self._minio_config,
                    request_timeout=self._request_timeout,
                )
                blocks.append({'type': 'file', 'file': uploaded_file})
                continue

            raise ValueError(f'未知 OpenAI content block.type: {item_type}')

        return blocks


    def _limited_records(self, ignore_limit: bool = False) -> List[Json]:
        """返回 limiter 处理后的 records 视图。"""
        records = list(self._records)
        if ignore_limit or self._limiter is None:
            return records

        result = self._limiter.limit(self)
        limited_records = list(result['records'])
        summary = result.get('summary')
        if not isinstance(summary, str) or not summary.strip():
            return limited_records

        from core.context_limiter import SUMMARY_SYSTEM_PREFIX

        summary_record = {
            'role': 'system',
            'content': SUMMARY_SYSTEM_PREFIX + summary.strip(),
        }
        if limited_records and limited_records[0]['role'] == 'system':
            return [limited_records[0], summary_record, *limited_records[1:]]
        return [summary_record, *limited_records]

    def to_openai_messages(
        self,
        ignore_limit: bool = False,
        mode: str = 'multimodal',
    ) -> List[Json]:
        """
        导出为 OpenAI-compatible messages。

        Args:
            ignore_limit: 是否忽略 limiter，直接返回完整历史。
            mode: 输出模式。multimodal 用于模型多模态输入；frontend 优先保留原始 URL；resources 只输出文件占位信息。

        Returns:
            List[Json]: OpenAI-compatible messages。
        """
        self._touch()
        records = self._limited_records(ignore_limit=ignore_limit)
        messages: List[Json] = []

        for record in records:
            role = record['role']
            content = record['content']

            if role == 'tool':
                message: Json = {
                    'role': 'tool',
                    'tool_call_id': record['tool_call_id'],
                    'content': str(content),
                }
                if 'name' in record:
                    message['name'] = record['name']
                messages.append(message)
                continue

            if isinstance(content, str):
                message = {
                    'role': role,
                    'content': content,
                }
                if role == 'assistant' and 'tool_calls' in record:
                    message['tool_calls'] = record['tool_calls']
                messages.append(message)
                continue

            message = {
                'role': role,
                'content': self._content_to_openai_content(
                    content,
                    mode=mode,
                ),
            }
            if role == 'assistant' and 'tool_calls' in record:
                message['tool_calls'] = record['tool_calls']
            messages.append(message)

        return messages

    def add_openai_message(self, message: Json | List[Json]) -> None:
        """
        追加 OpenAI-compatible message。

        Args:
            message: 单条消息或消息列表。

        Returns:
            None
        """
        if isinstance(message, list):
            for item in message:
                self.add_openai_message(item)
            return

        role = message.get('role')
        if role not in {'system', 'user', 'assistant', 'tool'}:
            raise ValueError(f'不支持的 role: {role}')

        if role == 'tool':
            tool_call_id = message.get('tool_call_id')
            if not isinstance(tool_call_id, str) or tool_call_id.strip() == '':
                raise ValueError('tool message 缺少 tool_call_id')
            self.add_tool(
                tool_call_id=tool_call_id,
                content=str(message.get('content', '')),
                name=message.get('name'),
            )
            return

        if 'content' not in message:
            raise ValueError('message 缺少 content 字段')

        content = message['content']
        if isinstance(content, str):
            if role == 'assistant' and 'tool_calls' in message:
                self.add_assistant(content, tool_calls=message['tool_calls'])
            else:
                self.add(role, content)
            return
        if not isinstance(content, list):
            raise ValueError('message.content 仅支持 str 或 list[dict]')
        if role != 'user':
            raise ValueError('当前仅 user 消息支持多模态 list content')

        internal_blocks = self._openai_content_to_internal(content)
        text_parts: List[str] = []
        files: List[Any] = []
        for item in internal_blocks:
            if item['type'] == 'text':
                text_parts.append(str(item['text']))
                continue
            if item['type'] == 'file':
                files.append(item['file'])
                continue
            raise ValueError(f"未知内部 content block.type: {item['type']}")
        self.add_user(''.join(text_parts), files=files or None)

    def extend_openai_messages(self, messages: List[Json]) -> None:
        """
        批量追加 OpenAI-compatible messages。

        Args:
            messages: OpenAI-compatible 消息列表。

        Returns:
            None
        """
        self.add_openai_message(messages)

    def copy(
        self,
        system_prompt: Optional[str] = None,
        title: Optional[str] = None,
        manager: Optional["HistorySessionManager"] = None,
        limiter: Optional["ContextLimiter"] = None,
    ) -> "HistorySession":
        """结构复制会话；UploadedFile 只保留引用，不执行序列化或导出。"""
        records: List[Json] = []
        for record in self.records(ignore_limit=True):
            copied = dict(record)
            content = record.get('content')
            if isinstance(content, list):
                copied['content'] = [dict(item) for item in content]
            records.append(copied)
        copied_session = HistorySession(
            system_prompt=None,
            title=self.title if title is None else title,
            session_id=None,
            tool_name=None,
            manager=manager,
            limiter=self._limiter if limiter is None else limiter,
            records=records,
            created_at=self.created_at,
            updated_at=self.updated_at,
            minio_config=self._minio_config,
            request_timeout=self._request_timeout,
        )
        copied_session._replace_agent_state(dict(self.agent_state), persist=False)
        if system_prompt is not None:
            if copied_session.records(ignore_limit=True):
                copied_session.update_system(system_prompt)
            else:
                copied_session.add_system(system_prompt)
        return copied_session

    @staticmethod
    def from_openai_messages(
        messages: List[Json],
        title: Optional[str] = None,
    ) -> 'HistorySession':
        """
        从 OpenAI-compatible messages 构建 HistorySession。

        Args:
            messages: OpenAI-compatible 消息列表。
            title: 可选会话标题。

        Returns:
            HistorySession: 构建得到的会话对象。
        """
        session = HistorySession(system_prompt=None, title=title)
        session.add_openai_message(messages)
        return session

    @property
    def messages(self) -> List[BaseMessage]:
        """
        返回 LangChain BaseMessage 列表。

        Returns:
            List[BaseMessage]: LangChain 标准消息列表。
        """
        self._touch()
        records = self._limited_records(ignore_limit=False)
        out: List[BaseMessage] = []

        for record in records:
            role = record['role']
            content = record['content']

            if role == 'system':
                out.append(SystemMessage(content=content))
                continue

            if role == 'assistant':
                out.append(AIMessage(content=content))
                continue

            if role == 'user':
                if isinstance(content, str):
                    out.append(HumanMessage(content=content))
                else:
                    out.append(HumanMessage(content=self._content_to_openai_content(content)))
                continue

            raise ValueError(f'未知 role: {role}')

        return out

    def get_messages(self) -> List[BaseMessage]:
        """
        返回 LangChain BaseMessage 列表。

        Returns:
            List[BaseMessage]: LangChain 标准消息列表。
        """
        return self.messages

    async def aget_messages(self) -> List[BaseMessage]:
        """
        异步返回 LangChain BaseMessage 列表。

        Returns:
            List[BaseMessage]: LangChain 标准消息列表。
        """
        return self.messages

    def add_messages(self, messages: List[BaseMessage]) -> None:
        """
        批量追加 LangChain 消息。

        Args:
            messages: LangChain 消息列表。

        Returns:
            None
        """
        for message in messages:
            if isinstance(message, SystemMessage):
                self.update_system(message.content)
                continue

            if isinstance(message, AIMessage):
                self.add_assistant(message.content)
                continue

            if isinstance(message, HumanMessage):
                content = message.content

                if isinstance(content, str):
                    self.add_user(content)
                    continue

                text = ''
                files: List[Any] = []

                for item in content:
                    item_type = item['type']

                    if item_type == 'text':
                        text += str(item['text'])
                        continue

                    if item_type == 'image_url':
                        url = item['image_url']['url']
                        from sse.uploaded_file import UploadedFile

                        files.append(UploadedFile(
                            content=url,
                            origin_url=url,
                            minio_config=self._minio_config,
                            request_timeout=self._request_timeout,
                        ))
                        continue

                    raise ValueError(
                        f'当前 HistorySession.add_messages 不支持的 content block.type: {item_type}'
                    )

                self.add_user(text, files=files or None)
                continue

            raise TypeError(f'当前 HistorySession 不支持的消息类型: {type(message)}')

    async def aadd_messages(self, messages: List[BaseMessage]) -> None:
        """
        异步批量追加 LangChain 消息。

        Args:
            messages: LangChain 消息列表。

        Returns:
            None
        """
        self.add_messages(messages)

    def clear(self) -> None:
        """
        清空当前会话的全部信息，但保留 session_id 与 tool_name。

        Returns:
            None
        """
        with self._lock:
            self._ensure_open()
            self._touch()
            self._records = []
            self._replace_agent_state({}, persist=False)
            self._title = None
            self.created_at = now_ts()
            self.updated_at = self.created_at
            self._persist_clear()

    async def aclear(self) -> None:
        """
        异步清空当前会话的全部信息。

        Returns:
            None
        """
        self.clear()
