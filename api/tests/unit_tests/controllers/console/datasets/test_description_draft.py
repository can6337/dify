import json
from collections.abc import Callable
from dataclasses import replace
from unittest.mock import create_autospec
from uuid import UUID

import pytest
from flask import Flask
from sqlalchemy.orm import Session, sessionmaker

from controllers.common.rbac import DatasetId, RBACPermission
from controllers.console import flask_admission, wraps
from controllers.console.datasets import datasets as controller
from enums.account import TenantAccountRole
from extensions.ext_application_services import ApplicationServices
from libs.external_api import ExternalApi
from libs.login import AccountWithTenant
from models.account import TenantAccountJoin
from models.dataset import Dataset, DocumentSegment
from models.enums import SegmentStatus
from services.knowledge.datasets.description import DescriptionModel
from tests.helpers.unit.controllers.rbac_introspection import rbac_checks
from tests.helpers.unit.model_factories import make_account
from tests.unit_tests.repositories.knowledge.test_document_repository import _dataset, _document

DATASET_ID = str(UUID(int=1))


@pytest.fixture(scope="module")
def description_app() -> Flask:
    """Register the real streaming resource once for all requests in this module."""
    app = Flask(__name__)
    api = ExternalApi(app)
    api.models.update(controller.console_ns.models)
    api.add_resource(controller.DatasetDescriptionDraftApi, "/datasets/<uuid:dataset_id>/description-draft")
    return app


def test_description_draft_requires_dataset_edit_permission() -> None:
    """Require the same resource-scoped edit grant as the dataset update endpoint."""
    [check] = rbac_checks(controller.DatasetDescriptionDraftApi.post)
    assert check.scene is RBACPermission.DATASET_EDIT
    assert isinstance(check.locator, DatasetId)


def test_description_draft_stream_never_changes_saved_text(
    description_app: Flask,
    config_overrides: Callable[..., None],
    sqlite_session_factory: sessionmaker[Session],
    application_service_graph: ApplicationServices,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise real admission, selection and streaming with a local model, including mid-stream failure."""
    config_overrides(LOGIN_DISABLED=True, RBAC_ENABLED=False)
    account = make_account(role=TenantAccountRole.OWNER)
    identity = AccountWithTenant(account=account, tenant_id="workspace-1")
    monkeypatch.setattr(flask_admission, "current_account_with_tenant", lambda: identity)
    monkeypatch.setattr(wraps, "current_account_with_tenant", lambda: identity)
    monkeypatch.setattr(wraps, "_is_setup_completed", lambda: True)
    model = create_autospec(DescriptionModel, instance=True, spec_set=True)
    model.batch_chars = 8
    knowledge = application_service_graph.knowledge
    service = replace(knowledge.descriptions, model_for=lambda *_: model)
    services = replace(application_service_graph, knowledge=replace(knowledge, descriptions=service))
    monkeypatch.setattr(controller, "application_services", lambda: services)
    client = description_app.test_client()
    path = f"/datasets/{DATASET_ID}/description-draft"

    def frames() -> list[dict[str, object]]:
        """Consume and close the complete response before making a second request."""
        with client.post(path) as response:
            assert response.status_code == 200
            assert response.mimetype == "text/event-stream"
            data = response.get_data(as_text=True)
            return [json.loads(frame.removeprefix("data: ")) for frame in data.split("\n\n") if frame]

    assert client.post(path).status_code == 404
    with sqlite_session_factory.begin() as session:
        dataset = _dataset(DATASET_ID, "workspace-1")
        dataset.description = "Manually written"
        session.add_all(
            [
                dataset,
                _document("doc", dataset_id=DATASET_ID),
                TenantAccountJoin(tenant_id="workspace-1", account_id=account.id, role=TenantAccountRole.OWNER),
            ]
        )
    assert frames() == [{"event": "error", "reason": "empty"}]
    segment = DocumentSegment(
        tenant_id="workspace-1",
        dataset_id=DATASET_ID,
        document_id="doc",
        position=1,
        content="chapter",
        word_count=1,
        tokens=1,
        created_by=account.id,
        status=SegmentStatus.COMPLETED,
    )
    with sqlite_session_factory.begin() as session:
        session.add(segment)
    model.describe_if_fits.return_value = "Draft"
    assert frames() == [{"event": "progress", "completed": 1}, {"event": "result", "description": "Draft"}]

    with sqlite_session_factory.begin() as session:
        assert session.get_one(Dataset, DATASET_ID).description == "Manually written"
        session.add(replace(segment, position=2, content="appendix"))
    model.describe_if_fits.side_effect = ["intermediate", RuntimeError("private provider response")]
    assert frames() == [{"event": "progress", "completed": 1}, {"event": "error", "reason": "failed"}]
    with sqlite_session_factory() as session:
        assert session.get_one(Dataset, DATASET_ID).description == "Manually written"
