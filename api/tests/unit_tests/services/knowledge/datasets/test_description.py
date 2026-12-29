"""Exercise draft generation without a model provider or a dataset writer."""

from collections.abc import Iterator
from unittest.mock import Mock, create_autospec

import pytest

from machinery.context import RequestContext
from services.knowledge.dataset_access import AccessibleDataset, DatasetAccess, DatasetAccessDeniedError
from services.knowledge.datasets.description import (
    DatasetDescriptionService,
    DescriptionDraft,
    DescriptionGenerationError,
    DescriptionModel,
    DescriptionProgress,
    DescriptionSource,
    NoDescriptionContentError,
)
from services.knowledge.entities.resource_scope import DatasetRef

CONTEXT = RequestContext("request", None, "actor", "tenant")


@pytest.fixture
def access() -> Mock:
    """Authorize a single workspace dataset."""
    access = create_autospec(DatasetAccess, spec_set=True, instance=True)
    access.require_accessible.return_value = AccessibleDataset("dataset", "tenant")
    return access


@pytest.fixture
def source() -> Mock:
    """Simulate a reader that can be opened afresh on regeneration."""
    source = create_autospec(DescriptionSource, spec_set=True, instance=True)
    source.iter_description_text.return_value = iter(["first", "last"])
    return source


@pytest.fixture
def model() -> Mock:
    """Use a small context to exercise measured splits inside character batches."""
    model = create_autospec(DescriptionModel, spec_set=True, instance=True)
    model.batch_chars = 64
    model.describe_if_fits.return_value = "  Draft  "
    return model


@pytest.fixture
def service(access: Mock, source: Mock, model: Mock) -> DatasetDescriptionService:
    """Resolve the workspace's model only for drafts with content."""

    def resolve(context: RequestContext, max_length: int) -> DescriptionModel:
        assert context == CONTEXT
        assert max_length == 20
        return model

    return DatasetDescriptionService(dataset_access=access, source=source, model_for=resolve, max_length=20)


def test_draft_uses_current_text_on_each_request(service: DatasetDescriptionService, source: Mock, model: Mock) -> None:
    """Regeneration must read new content even when no draft has been saved."""
    assert list(service.generate(CONTEXT, dataset_id="dataset")) == [DescriptionProgress(1), DescriptionDraft("Draft")]
    source.iter_description_text.assert_called_once_with(DatasetRef("tenant", "dataset"))
    model.describe_if_fits.assert_called_once_with("first\n\nlast")

    source.iter_description_text.return_value = iter(["updated"])
    model.describe_if_fits.return_value = "Updated draft"
    assert list(service.generate(CONTEXT, dataset_id="dataset"))[-1] == DescriptionDraft("Updated draft")
    model.describe_if_fits.assert_called_with("updated")


def test_long_document_and_later_documents_reach_the_final_draft(
    service: DatasetDescriptionService, source: Mock, model: Mock
) -> None:
    """The model keeps each topic once, letting the test track both coverage and the number of calls."""
    seen: list[str] = []

    def condense(text: str) -> str | None:
        if len(text) > 16:
            return None
        seen.append(text)
        return "".join(dict.fromkeys(text.replace("\n", "")))

    source.iter_description_text.return_value = iter(["甲" * 90 + "乙" * 111, "丙" * 30, "丁" * 18])
    model.describe_if_fits.side_effect = condense
    events = list(service.generate(CONTEXT, dataset_id="dataset"))
    assert events[-1] == DescriptionDraft("甲乙丙丁")
    assert len(seen) > 16
    assert events[:-1] == [DescriptionProgress(n + 1) for n in range(len(seen))]


def test_stream_closure_stops_work(service: DatasetDescriptionService, source: Mock, model: Mock) -> None:
    """Stopping at a progress event must leave the rest of a large input unread."""

    def pages() -> Iterator[str]:
        yield "a" * 64
        yield "b" * 64
        pytest.fail("read beyond the next batch after cancellation")

    source.iter_description_text.return_value = pages()
    stream = service.generate(CONTEXT, dataset_id="dataset")
    assert next(stream) == DescriptionProgress(1)
    stream.close()
    model.describe_if_fits.assert_called_once()


def test_no_content_skips_model_resolution(access: Mock, source: Mock) -> None:
    """An empty index cannot yield a plausible draft or require a model."""
    source.iter_description_text.return_value = iter([])
    service = DatasetDescriptionService(
        dataset_access=access, source=source, model_for=lambda *_: pytest.fail("model lookup"), max_length=20
    )
    with pytest.raises(NoDescriptionContentError):
        list(service.generate(CONTEXT, dataset_id="dataset"))


def test_denied_before_stream_starts(service: DatasetDescriptionService, access: Mock, source: Mock) -> None:
    """Fail at request time so callers receive the normal dataset error status."""
    access.require_accessible.side_effect = DatasetAccessDeniedError()
    with pytest.raises(DatasetAccessDeniedError):
        service.generate(CONTEXT, dataset_id="dataset")
    source.iter_description_text.assert_not_called()


@pytest.mark.parametrize("response", ["   ", "x" * 21, None])
def test_invalid_output_or_unusable_context_aborts_the_draft(
    service: DatasetDescriptionService, model: Mock, response: str | None
) -> None:
    """Do not present an empty, clipped or incomplete description to an editor."""
    model.describe_if_fits.return_value = response
    with pytest.raises(DescriptionGenerationError):
        list(service.generate(CONTEXT, dataset_id="dataset"))


def test_non_reducing_model_stops(service: DatasetDescriptionService, source: Mock, model: Mock) -> None:
    """Do not spend tokens indefinitely if partial descriptions cannot fit together."""
    source.iter_description_text.return_value = iter(["a" * 64, "b" * 64])
    model.describe_if_fits.side_effect = lambda text: text if len(text) <= 16 else None
    with pytest.raises(DescriptionGenerationError):
        list(service.generate(CONTEXT, dataset_id="dataset"))


def test_measured_split_keeps_a_question_and_answer_that_fit_together(
    service: DatasetDescriptionService, source: Mock, model: Mock
) -> None:
    """A batch can exceed the token limit even if every individual segment fits."""
    seen: list[str] = []

    def condense(text: str) -> str | None:
        if len(text) > 19:
            return None
        seen.append(text)
        return "S"

    pair = "question?\nanswer."
    source.iter_description_text.return_value = iter(["短端", pair, "last"])
    model.describe_if_fits.side_effect = condense

    assert list(service.generate(CONTEXT, dataset_id="dataset"))[-1] == DescriptionDraft("S")
    assert any(pair in text for text in seen)
