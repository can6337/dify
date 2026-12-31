"""Accumulate one checked Chatflow reply independently of stream delivery."""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from threading import Lock
from typing import TYPE_CHECKING, Any

from pydantic import OnErrorOmit, TypeAdapter, ValidationError
from typing_extensions import TypedDict

from core.app.apps.base_app_queue_manager import AppQueueManager
from core.app.apps.common.workflow_response_converter import WorkflowResponseConverter
from core.app.entities.app_invoke_entities import AdvancedChatAppGenerateEntity
from core.app.entities.queue_entities import (
    AppQueueEvent,
    QueueNodeSucceededEvent,
    QueueRetrieverResourcesEvent,
    QueueStopEvent,
    QueueTextChunkEvent,
)
from core.app.entities.task_entities import WorkflowTaskState
from core.app.task_pipeline.based_generate_task_pipeline import BasedGenerateTaskPipeline
from core.app.task_pipeline.message_cycle_manager import MessageCycleManager
from core.workflow.file_reference import resolve_file_record_id
from graphon.model_runtime.entities.llm_entities import LLMUsage
from graphon.model_runtime.utils.encoders import jsonable_encoder
from graphon.nodes import BuiltinNodeTypes
from graphon.runtime import RuntimeState
from models.enums import MessageStatus
from services.knowledge.entities.citation import RetrievalSourceMetadata
from services.workflow.persistence import ChatflowReplyFile, ChatflowReplySnapshot

if TYPE_CHECKING:
    from core.app.apps.advanced_chat.generate_task_pipeline import MessageSnapshot

logger = logging.getLogger(__name__)


class _PausedMessageMetadata(TypedDict, total=False):
    """Fields accumulated across attempts. Ignore invalid legacy entries independently."""

    retriever_resources: OnErrorOmit[list[OnErrorOmit[RetrievalSourceMetadata]]]
    reasoning: OnErrorOmit[dict[str, OnErrorOmit[str]]]


_paused_metadata = TypeAdapter(_PausedMessageMetadata)


def _has_citation_details(source: RetrievalSourceMetadata) -> bool:
    """Restore identifiable or displayable sources, ignoring empty entries and bare scores or ranks."""
    if source.knowledge_fs_citation or source.files:
        return True
    return any(
        value and value.strip()
        for value in (
            source.dataset_id,
            source.dataset_name,
            source.document_id,
            source.document_asset_id,
            source.document_name,
            source.segment_id,
            source.index_node_hash,
            source.content,
            source.title,
            source.summary,
        )
    )


@dataclass(frozen=True, slots=True)
class CheckedChunk:
    """Approved text or a full replacement, with the original delivery semantics."""

    text: str
    replace_answer: bool = False
    stop: bool = False
    speak: bool = True


@dataclass(frozen=True, slots=True)
class _ReplacementPrefix:
    """An unread override is a prefix of the last cumulative checked replacement."""

    end: int


type _ReplyEvent = QueueTextChunkEvent | QueueNodeSucceededEvent | QueueRetrieverResourcesEvent


class ChatflowReply:
    """Single ordered consumer for reply state, shared only for resumable attempts.

    The runner queues references before publishing the same events. Normally the
    response pipeline reduces each event as it reads it. At pause the graph has
    closed, so the worker can reduce the unread suffix and retain only its checked
    text effects for later delivery. Neither side waits for a reader or holds the
    lock across a stream yield, database write, or notification.
    """

    def __init__(
        self,
        *,
        entity: AdvancedChatAppGenerateEntity,
        queue_manager: AppQueueManager,
        stream: bool,
        conversation_id: str,
        message: MessageSnapshot,
    ) -> None:
        """Start an attempt from scalar snapshots, restoring only a paused turn."""
        self._entity = entity
        self._conversation_id = conversation_id
        self._message_id = message.id
        self.pipeline = BasedGenerateTaskPipeline(
            application_generate_entity=entity, queue_manager=queue_manager, stream=stream
        )
        self.state = WorkflowTaskState()
        self.manager = MessageCycleManager(application_generate_entity=entity, task_state=self.state)
        self.files: list[Mapping[str, Any]] = []
        self._lock = Lock()
        self._pending: deque[_ReplyEvent] = deque()
        self._checked: deque[CheckedChunk | _ReplacementPrefix | None] | None = None
        self._replacement_text = ""
        self._publishing_pause = False
        self._stop_claimed = False
        self._tail: tuple[str, str] | None = None
        self._failed = False
        self._stopped = False
        self._seed_task_state_from_message(message)

    def _seed_task_state_from_message(self, message: MessageSnapshot) -> None:
        """Seed a new task from a paused message, even before its first text chunk.

        Ignore malformed metadata without losing the answer or other valid entries.
        Use the same citation rules as live retrieval. Cumulative usage comes from the runtime.
        """
        if message.status != MessageStatus.PAUSED:
            return
        self.state.answer = message.answer
        if not message.message_metadata:
            return
        try:
            saved = _paused_metadata.validate_json(message.message_metadata)
        except ValidationError:
            logger.warning("Skipping unreadable paused metadata for message %s", message.id)
            return

        self.state.metadata.reasoning = saved.get("reasoning", {})
        sources = [source for source in saved.get("retriever_resources", []) if _has_citation_details(source)]
        if sources and self._entity.app_config.additional_features:
            self.manager.handle_retriever_resources(QueueRetrieverResourcesEvent(retriever_resources=sources))

    def record(self, event: AppQueueEvent) -> None:
        """Record reply events before publication. Only a runner abort can relinquish a prepared pause."""
        if isinstance(event, QueueTextChunkEvent | QueueNodeSucceededEvent | QueueRetrieverResourcesEvent):
            self._pending.append(event)
        elif isinstance(event, QueueStopEvent):
            # An authoritative graph abort (e.g. durable stop during upload)
            # returns terminal persistence to the response pipeline.
            with self._lock:
                self._publishing_pause = False

    def claim_stop(self) -> bool:
        """Grant one terminal write unless this attempt has handed it to checkpoint publication.

        A listener timeout can race with storage or notification dispatch. Once
        the worker owns the reply even an unread stream must leave it untouched.
        """
        with self._lock:
            if self._publishing_pause or self._stop_claimed:
                return False
            self._stop_claimed = True
            self._stopped = True
            if self._tail is not None:
                # A stop won during checkpoint storage. Only a committed
                # pause would deliver the checked end-of-answer tail.
                self.state.answer, self._tail = self._tail[0], None
            return True

    def consume(self, event: _ReplyEvent, *, started: bool = True) -> CheckedChunk | None:
        """Reduce a queue event once in FIFO order, or replay its prepared text.

        Standalone pipelines receive events directly. A failed reduction prevents
        a later checkpoint from publishing an incomplete reply.
        """
        with self._lock:
            if self._checked is not None:
                if not isinstance(event, QueueTextChunkEvent) or not self._checked:
                    return None
                effect = self._checked.popleft()
                if isinstance(effect, _ReplacementPrefix):
                    return CheckedChunk(self._replacement_text[: effect.end], replace_answer=True, speak=False)
                return effect
            try:
                if self._pending and self._pending.popleft() is not event:
                    raise RuntimeError("Chatflow reply events arrived out of order")
                return self._apply(event, started=started)
            except Exception:
                self._failed = True
                raise

    def _apply(self, event: _ReplyEvent, *, started: bool) -> CheckedChunk | None:
        """Apply a single event under the reply lock, returning only checked delivery data."""
        if isinstance(event, QueueRetrieverResourcesEvent):
            self.manager.handle_retriever_resources(event)
            return None
        if isinstance(event, QueueNodeSucceededEvent):
            if event.node_type in (BuiltinNodeTypes.ANSWER, BuiltinNodeTypes.END, BuiltinNodeTypes.LLM):
                self.files.extend(WorkflowResponseConverter.fetch_files_from_node_outputs(event.outputs or {}))
            if event.node_type == BuiltinNodeTypes.LLM:
                # Iterations append separate reasoning to the same node's history.
                reasoning = (event.outputs or {}).get("reasoning_content")
                if isinstance(reasoning, str) and reasoning:
                    by_node = self.state.metadata.reasoning
                    by_node[event.node_id] = by_node.get(event.node_id, "") + reasoning
            return None

        handler = self.pipeline.output_moderation_handler
        if event.text is None or (handler is not None and handler.should_direct_output()):
            return None
        text, replacement = (
            handler.append_new_token(event.text, prefix=self.state.answer) if handler else (event.text, None)
        )
        if replacement is not None and started:
            had_answer = bool(self.state.answer)
            self.state.answer = replacement
            self._stopped = handler is not None and handler.should_direct_output()
            return CheckedChunk(replacement, replace_answer=had_answer, stop=self._stopped, speak=False)
        if replacement is not None:
            text = replacement
        if not text:
            return None
        if text.strip():
            current_time = time.perf_counter()
            if self.state.first_token_time is None:
                self.state.first_token_time = current_time
                self.state.is_streaming_response = True
            self.state.last_token_time = current_time
        self.state.answer += text
        return CheckedChunk(text)

    def _finish(self) -> tuple[str, str] | None:
        """Check any pending raw tail once, returning a changed answer with its prior prefix."""
        delivered = self.state.answer
        checked = self.pipeline.handle_output_moderation_when_task_finished(delivered)
        if checked is None or checked == delivered:
            return None
        self.state.answer = checked
        return delivered, checked

    def take_tail(self) -> tuple[str, str] | None:
        """Deliver the prepared pause tail once, or finish an ordinary reply on the consumer."""
        with self._lock:
            if self._checked is None:
                return self._finish()
            tail, self._tail = self._tail, None
            return tail

    @property
    def prepared(self) -> bool:
        """A subsequent pause event for this attempt confirms the prepared reply was committed."""
        return self._checked is not None

    def prepare_pause(self, runtime: RuntimeState) -> ChatflowReplySnapshot | None:
        """After graph close, check the unread suffix before opening any SQL transaction.

        A prior timeout or moderation stop prevents publication. Propagate failures to the run
        owner's terminal path and never send unchecked text to a later reader.
        """
        with self._lock:
            if self._failed:
                raise ValueError("Failed to prepare the Chatflow reply")
            if self._stopped:
                return None
            self._checked = deque()
            while self._pending:
                event = self._pending.popleft()
                chunk = self._apply(event, started=True)
                if isinstance(event, QueueTextChunkEvent):
                    if chunk is not None and chunk.replace_answer and not chunk.stop:
                        # OVERRIDDEN appends each masked segment. Retaining the
                        # cumulative string per event would use quadratic space.
                        self._replacement_text = chunk.text
                        self._checked.append(_ReplacementPrefix(len(chunk.text)))
                    else:
                        self._checked.append(chunk)
            if self._stopped:
                return None
            self._tail = self._finish()
            snapshot = self.snapshot(runtime, self.files)
            if not self.pipeline.queue_manager.begin_pause():
                return None
            self._publishing_pause = True
            return snapshot

    def snapshot(self, runtime: RuntimeState | None, files: Sequence[Mapping[str, Any]]) -> ChatflowReplySnapshot:
        """Freeze terminal message fields and expose the same usage to response rendering.

        Use cumulative runtime usage when present. A direct reply has no graph
        and stores empty usage metadata without replacing billing fields.
        """
        runtime_usage = runtime.llm_usage if runtime is not None else None
        usage = runtime_usage.model_copy() if runtime_usage else LLMUsage.empty_usage()
        self.state.metadata.usage = usage
        if self.state.is_streaming_response and self.state.first_token_time:
            first = self.state.first_token_time
            last = self.state.last_token_time or first
            usage.time_to_first_token = round(first - self.pipeline.start_at, 3)
            usage.time_to_generate = round(last - first, 3)
        attachments = []
        for file in files:
            reference = file.get("reference") or file.get("related_id")
            attachments.append(
                ChatflowReplyFile(
                    type=file["type"],
                    transfer_method=file["transfer_method"],
                    url=file["remote_url"],
                    record_id=resolve_file_record_id(reference if isinstance(reference, str) else None),
                )
            )
        return ChatflowReplySnapshot(
            tenant_id=self._entity.app_config.tenant_id,
            app_id=self._entity.app_config.app_id,
            conversation_id=self._conversation_id,
            message_id=self._message_id,
            answer=self.state.answer,
            metadata=json.dumps(jsonable_encoder(self.state.metadata.model_dump())),
            latency=time.perf_counter() - self.pipeline.start_at,
            usage=usage if runtime_usage is not None else None,
            files=tuple(attachments),
        )
