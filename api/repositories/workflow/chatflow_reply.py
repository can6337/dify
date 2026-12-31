"""Stage checked Chatflow messages and their form links in the caller's transaction."""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from enums.creator import CreatorUserRole
from graphon.file import FileTransferMethod
from libs.datetime_utils import naive_utc_now
from models import Message, MessageFile
from models.enums import InvokeFrom, MessageFileBelongsTo, MessageStatus
from models.execution_extra_content import HumanInputContent
from models.workflow import WorkflowRun
from repositories.workflow.upload_file_references import lock_new_workflow_upload_file_references
from services.file_reference_parser import trusted_upload_file_ids
from services.workflow.persistence import ChatflowReplySnapshot


def stage_chatflow_reply(
    session: Session,
    message: Message,
    reply: ChatflowReplySnapshot,
    *,
    checkpoint: str | None = None,
) -> None:
    """Update a locked message and its assistant files without committing.

    The caller has established ownership. Lock the checkpoint, answer and file
    references together in ID order. Missing required uploads abort the write.
    A terminal reply clears the previous pause status.
    """
    introduced = trusted_upload_file_ids(reply.answer) - trusted_upload_file_ids(message.answer)
    attachments = [
        file.record_id
        for file in reply.files
        if file.record_id is not None and file.transfer_method != FileTransferMethod.TOOL_FILE
    ]
    lock_new_workflow_upload_file_references(
        session,
        tenant_id=reply.tenant_id,
        current_payloads=(checkpoint,) if checkpoint is not None else (),
        direct_upload_file_ids=(*attachments, *introduced),
    )

    if checkpoint is not None:
        message.status = MessageStatus.PAUSED
    elif message.status == MessageStatus.PAUSED:
        message.status = MessageStatus.NORMAL

    message.answer = reply.answer
    message.updated_at = naive_utc_now()
    message.provider_response_latency = reply.latency
    message.message_metadata = reply.metadata
    if (usage := reply.usage) is not None:
        message.message_tokens = usage.prompt_tokens
        message.message_unit_price = usage.prompt_unit_price
        message.message_price_unit = usage.prompt_price_unit
        message.answer_tokens = usage.completion_tokens
        message.answer_unit_price = usage.completion_unit_price
        message.answer_price_unit = usage.completion_price_unit
        message.total_price = usage.total_price
        message.currency = usage.currency
    session.add_all(
        MessageFile(
            message_id=message.id,
            type=file.type,
            transfer_method=file.transfer_method,
            url=file.url,
            belongs_to=MessageFileBelongsTo.ASSISTANT,
            upload_file_id=file.record_id,
            created_by_role=CreatorUserRole.ACCOUNT
            if message.invoke_from in {InvokeFrom.EXPLORE, InvokeFrom.DEBUGGER}
            else CreatorUserRole.END_USER,
            created_by=message.from_account_id or message.from_end_user_id or "",
        )
        for file in reply.files
    )


def stage_paused_chatflow_reply(
    session: Session,
    *,
    run: WorkflowRun,
    reply: ChatflowReplySnapshot,
    checkpoint: str,
    form_ids: Sequence[str],
) -> None:
    """Lock the reply after the run, rejecting an unrelated or missing turn.

    The caller owns the pause transaction. Keep existing form links during
    repeated pauses and stage the current message and new links with the pause.
    """
    if run.tenant_id != reply.tenant_id or run.app_id != reply.app_id:
        raise ValueError("Chatflow reply does not belong to this workflow run")
    message = session.scalar(
        select(Message)
        .where(
            Message.id == reply.message_id,
            Message.app_id == run.app_id,
            Message.conversation_id == reply.conversation_id,
            Message.workflow_run_id == run.id,
        )
        .with_for_update()
    )
    if message is None:
        raise ValueError("Chatflow message missing for workflow pause")
    stage_chatflow_reply(session, message, reply, checkpoint=checkpoint)
    if form_ids:
        existing = set(
            session.scalars(
                select(HumanInputContent.form_id).where(
                    HumanInputContent.workflow_run_id == run.id,
                    HumanInputContent.message_id == message.id,
                    HumanInputContent.form_id.in_(form_ids),
                )
            )
        )
        session.add_all(
            HumanInputContent.new(workflow_run_id=run.id, message_id=message.id, form_id=form_id)
            for form_id in dict.fromkeys(form_ids)
            if form_id not in existing
        )
