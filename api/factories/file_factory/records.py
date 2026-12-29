"""Short-lived row lookups for one file input under a single caller scope."""

import uuid
from collections.abc import Mapping, Sequence
from itertools import batched

from sqlalchemy import select

from core.app.file_access import FileAccessControllerProtocol
from core.db.session_factory import session_factory
from graphon.file import FileTransferMethod
from models import ToolFile, UploadFile

from .common import resolve_mapping_file_id

# Leave room for additional bound parameters from the existing file filters.
_BATCH_SIZE = 500


def _batch_id(mapping: Mapping[str, object], key: str) -> str | None:
    """Group canonical UUIDs only. Preserve per-dialect handling of legacy IDs in the individual lookup."""
    record_id = resolve_mapping_file_id(mapping, key)
    if record_id is None:
        return None
    try:
        canonical = str(uuid.UUID(record_id))
    except ValueError:
        return None
    return record_id if record_id == canonical else None


class FileRecordLookup:
    """Read detached rows for a single build. A missing prefetched row stays missing for that build."""

    def __init__(self, *, tenant_id: str, access_controller: FileAccessControllerProtocol) -> None:
        """Bind an empty lookup to one tenant and caller without opening a session."""
        self._tenant_id = tenant_id
        self._access_controller = access_controller
        self._uploads: dict[str, UploadFile | None] = {}
        self._tools: dict[str, ToolFile | None] = {}

    def prefetch(self, mappings: Sequence[Mapping[str, object]]) -> None:
        """Read each distinct stored ID in bounded groups. Validation stays in input order in the builders."""
        for mapping in mappings:
            match mapping.get("transfer_method"):
                case FileTransferMethod.LOCAL_FILE | FileTransferMethod.REMOTE_URL:
                    if record_id := _batch_id(mapping, "upload_file_id"):
                        self._uploads[record_id] = None
                case FileTransferMethod.DATASOURCE_FILE:
                    if record_id := _batch_id(mapping, "datasource_file_id"):
                        self._uploads[record_id] = None
                case FileTransferMethod.TOOL_FILE:
                    if record_id := _batch_id(mapping, "tool_file_id"):
                        self._tools[record_id] = None

        # MySQL can match stored uppercase IDs to canonical IDs. Only the lookup key changes case.
        for ids in batched(tuple(self._uploads), _BATCH_SIZE, strict=False):
            for upload in self._load_uploads(ids):
                self._uploads[upload.id.lower()] = upload
        for ids in batched(tuple(self._tools), _BATCH_SIZE, strict=False):
            for tool in self._load_tools(ids):
                self._tools[tool.id.lower()] = tool

    def upload(self, record_id: str) -> UploadFile | None:
        """Resolve one upload, using the original lookup for single files and legacy IDs."""
        if record_id in self._uploads:
            return self._uploads[record_id]
        return next(iter(self._load_uploads((record_id,))), None)

    def tool(self, record_id: str) -> ToolFile | None:
        """Resolve one tool file, using the original lookup for single files and legacy IDs."""
        if record_id in self._tools:
            return self._tools[record_id]
        return next(iter(self._load_tools((record_id,))), None)

    def _load_uploads(self, ids: Sequence[str]) -> Sequence[UploadFile]:
        """Read a nonempty group of uploads and close the session before constructing graph files."""
        stmt = select(UploadFile).where(
            UploadFile.id == ids[0] if len(ids) == 1 else UploadFile.id.in_(ids),
            UploadFile.tenant_id == self._tenant_id,
        )
        with session_factory.create_session() as session:
            return session.scalars(self._access_controller.apply_upload_file_filters(stmt)).all()

    def _load_tools(self, ids: Sequence[str]) -> Sequence[ToolFile]:
        """Read a nonempty group of tool files and close the session before constructing graph files."""
        stmt = select(ToolFile).where(
            ToolFile.id == ids[0] if len(ids) == 1 else ToolFile.id.in_(ids),
            ToolFile.tenant_id == self._tenant_id,
        )
        with session_factory.create_session() as session:
            return session.scalars(self._access_controller.apply_tool_file_filters(stmt)).all()
