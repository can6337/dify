"""Snapshot message data in the caller's session before file or extra-content I/O."""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from copy import deepcopy
from typing import cast

from dify_agent.protocol.tool_call_limits import agent_tool_activity_from_metadata
from pydantic import JsonValue
from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.orm import Session

from models.account import Account
from models.enums import FeedbackFromSource
from models.model import Message, MessageAgentThought, MessageFeedback, MessageFile
from services.entities.message_entities import (
    ConsoleMessageFeedbackRecord,
    ConsoleMessageRecord,
    MessageAccountRecord,
    MessageAgentThoughtRecord,
    MessageAnnotationHitRecord,
    MessageAnnotationRecord,
    MessageFileReference,
    MessageInputValue,
    MessageRating,
    MessageRecord,
    MessageSource,
)


def snapshot_message_page(
    *, messages: Sequence[Message], session: Session, installed_account_id: str | None
) -> tuple[MessageSource[MessageRecord], ...]:
    """Detach an actor's page in its original order with one read per related table.

    The caller has already selected the page. Do not load related rows for the
    pagination lookahead or join the three independent one-to-many collections.
    Explore prefers the visiting account's own rating over the user projection.
    """
    if not messages:
        return ()
    ids = [message.id for message in messages]
    # Explore submits as a Console account. Other reviewers' admin ratings
    # belong to the Console view, even on a message the member can read.
    source_filter: ColumnElement[bool] = MessageFeedback.from_source == FeedbackFromSource.USER
    if installed_account_id is not None:
        source_filter = or_(
            source_filter,
            and_(
                MessageFeedback.from_source == FeedbackFromSource.ADMIN,
                MessageFeedback.from_account_id == installed_account_id,
            ),
        )
    ratings: dict[str, MessageRating] = {}
    for message_id, rating, source in session.execute(
        select(MessageFeedback.message_id, MessageFeedback.rating, MessageFeedback.from_source).where(
            MessageFeedback.message_id.in_(ids), source_filter
        )
    ):
        if source == FeedbackFromSource.ADMIN or message_id not in ratings:
            ratings[message_id] = MessageRating(rating=rating.value)

    thoughts: dict[str, list[MessageAgentThought]] = defaultdict(list)
    for thought in session.scalars(
        select(MessageAgentThought)
        .where(MessageAgentThought.message_id.in_(ids))
        .order_by(MessageAgentThought.message_id, MessageAgentThought.position)
    ):
        thoughts[thought.message_id].append(thought)
    files: dict[str, list[MessageFile]] = defaultdict(list)
    for file in session.scalars(select(MessageFile).where(MessageFile.message_id.in_(ids))):
        files[file.message_id].append(file)

    return tuple(
        _message_source(
            record=_message_record(
                message=message, rating=ratings.get(message.id), thoughts=thoughts.get(message.id, ())
            ),
            files=files.get(message.id, ()),
        )
        for message in messages
    )


def snapshot_console_message(*, message: Message, session: Session) -> MessageSource[ConsoleMessageRecord]:
    """Materialize Console fields without restoring files or signing URLs."""
    record = _console_message_record(message=message, session=session)
    files = session.scalars(select(MessageFile).where(MessageFile.message_id == message.id))
    return _message_source(record=record, files=files)


def _message_source[RecordT: MessageRecord](*, record: RecordT, files: Iterable[MessageFile]) -> MessageSource[RecordT]:
    """Snapshot file references without restoring files or signing URLs."""
    return MessageSource(
        record=record,
        files=tuple(
            MessageFileReference(
                id=file.id,
                type=file.type.value,
                transfer_method=file.transfer_method.value,
                url=file.url,
                upload_file_id=file.upload_file_id,
                belongs_to=file.belongs_to.value if file.belongs_to is not None else None,
            )
            for file in files
        ),
    )


def _message_record(
    *, message: Message, rating: MessageRating | None, thoughts: Iterable[MessageAgentThought]
) -> MessageRecord:
    # Snapshot stored JSON; restoration and URL signing belong to the query
    # service's file adapter after this database session has closed.
    inputs = deepcopy(cast(dict[str, MessageInputValue], message._inputs))
    return MessageRecord(
        id=message.id,
        conversation_id=message.conversation_id,
        parent_message_id=message.parent_message_id,
        inputs=inputs,
        query=message.query,
        answer=message.answer,
        feedback=rating,
        retriever_resources=cast(list[dict[str, JsonValue]] | None, message.retriever_resources),
        created_at=message.created_at,
        agent_thoughts=[snapshot_agent_thought(thought) for thought in thoughts],
        message_files=[],
        message_tokens=message.message_tokens,
        answer_tokens=message.answer_tokens,
        provider_response_latency=message.provider_response_latency,
        total_price=message.total_price,
        currency=message.currency,
        status=message.status.value,
        error=message.error,
        metadata=cast(JsonValue, message.message_metadata_dict),
    )


def snapshot_agent_thought(thought: MessageAgentThought) -> MessageAgentThoughtRecord:
    """Detach one loaded thought without I/O or interpretation of observation text.

    Only the recorder-owned ``agent_v2_tool_activity`` metadata key can supply
    typed native activity. Missing, legacy or invalid metadata is omitted;
    unrelated metadata, including tool configuration, never crosses this read.
    """
    return MessageAgentThoughtRecord(
        id=thought.id,
        message_id=thought.message_id,
        message_chain_id=thought.message_chain_id,
        position=thought.position,
        thought=thought.thought,
        answer=thought.answer,
        tool=thought.tool,
        tool_labels=cast(JsonValue, thought.tool_labels),
        tool_input=thought.tool_input,
        created_at=thought.created_at,
        observation=thought.observation,
        files=cast(list[str], thought.files),
        tool_activity=agent_tool_activity_from_metadata(thought.tool_meta),
    )


def _account_record(account: Account | None) -> MessageAccountRecord | None:
    return MessageAccountRecord(id=account.id, name=account.name, email=account.email) if account else None


def _console_message_record(*, message: Message, session: Session) -> ConsoleMessageRecord:
    feedback = message.user_feedback_with_session(session=session)
    record = _message_record(
        message=message,
        rating=MessageRating(rating=feedback.rating.value) if feedback is not None else None,
        thoughts=message.agent_thoughts_with_session(session=session),
    )
    annotation = message.annotation_with_session(session=session)
    annotation_hit = message.annotation_hit_history_with_session(session=session)
    return ConsoleMessageRecord(
        id=record.id,
        conversation_id=record.conversation_id,
        parent_message_id=record.parent_message_id,
        inputs=record.inputs,
        query=record.query,
        answer=record.answer,
        feedback=record.feedback,
        retriever_resources=record.retriever_resources or [],
        created_at=record.created_at,
        agent_thoughts=record.agent_thoughts,
        message_files=record.message_files,
        message_tokens=record.message_tokens,
        answer_tokens=record.answer_tokens,
        provider_response_latency=record.provider_response_latency,
        total_price=record.total_price,
        currency=record.currency,
        status=record.status,
        error=record.error,
        metadata=record.metadata,
        message=deepcopy(cast(JsonValue, message.message)),
        from_source=message.from_source,
        from_end_user_id=message.from_end_user_id,
        from_account_id=message.from_account_id,
        workflow_run_id=message.workflow_run_id,
        feedbacks=[
            ConsoleMessageFeedbackRecord(
                rating=feedback.rating.value,
                content=feedback.content,
                from_source=feedback.from_source.value,
                from_end_user_id=feedback.from_end_user_id,
                from_account=_account_record(feedback.from_account_with_session(session=session)),
            )
            for feedback in message.feedbacks_with_session(session=session)
        ],
        annotation=MessageAnnotationRecord(
            id=annotation.id,
            question=annotation.question,
            content=annotation.content,
            account=_account_record(annotation.account_with_session(session=session)),
            created_at=annotation.created_at,
        )
        if annotation
        else None,
        annotation_hit_history=MessageAnnotationHitRecord(
            id=annotation_hit.id,
            annotation_create_account=_account_record(
                annotation_hit.annotation_create_account_with_session(session=session)
            ),
            created_at=annotation_hit.created_at,
        )
        if annotation_hit
        else None,
    )
