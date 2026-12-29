"""Generate a reviewable dataset description without writing any dataset state."""

from collections.abc import Callable, Generator, Iterable, Iterator
from dataclasses import dataclass
from itertools import chain
from typing import NamedTuple, Protocol

from machinery.context import RequestContext
from services.knowledge.dataset_access import DatasetAccess
from services.knowledge.entities.resource_scope import DatasetRef


class DescriptionSource(Protocol):
    def iter_description_text(self, ref: DatasetRef) -> Iterator[str]:
        """Read nonblank searchable text for the given dataset without keeping a session open between yields."""
        ...


class DescriptionModel(Protocol):
    @property
    def batch_chars(self) -> int:
        """Return a positive initial batch bound before exact prompt token counting."""
        ...

    def describe_if_fits(self, text: str) -> str | None:
        """Describe the entire input, returning None without inference if the prompt would exceed the context."""
        ...


class NoDescriptionContentError(ValueError):
    """The dataset has no searchable text yet."""


class DescriptionModelUnavailableError(ValueError):
    """The workspace has no configured default LLM."""


class DescriptionGenerationError(ValueError):
    """The model cannot produce a complete, usable description."""


class DescriptionProgress(NamedTuple):
    completed: int


class DescriptionDraft(NamedTuple):
    description: str


def _batches(texts: Iterable[str], limit: int) -> Iterator[list[str]]:
    """Group passages up to a character budget, passing oversized segments through on their own."""
    parts: list[str] = []
    size = 0
    for text in texts:
        if parts and size + len(text) > limit:
            yield parts
            parts = []
            size = 0
        parts.append(text)
        size += len(text) + 2
    if parts:
        yield parts


def _summarize(model: DescriptionModel, parts: list[str]) -> Iterator[str]:
    """Keep whole segments (including Q&A pairs) together unless a single segment exceeds the context."""
    text = "\n\n".join(parts)
    result = model.describe_if_fits(text) if len(text) <= model.batch_chars else None
    if result is not None:
        yield result.strip()
    elif len(parts) > 1:
        middle = len(parts) // 2
        yield from _summarize(model, parts[:middle])
        yield from _summarize(model, parts[middle:])
    elif len(text) == 1:
        raise DescriptionGenerationError("Insufficient model context")
    else:
        middle = len(text) // 2
        for half in (text[:middle], text[middle:]):
            if half.strip():
                yield from _summarize(model, [half])


@dataclass(frozen=True)
class DatasetDescriptionService:
    """Only the last reduction is visible to the editor. Partial descriptions never leave this service."""

    dataset_access: DatasetAccess
    source: DescriptionSource
    model_for: Callable[[RequestContext, int], DescriptionModel]
    max_length: int

    def generate(
        self, context: RequestContext, *, dataset_id: str
    ) -> Generator[DescriptionProgress | DescriptionDraft]:
        """Check access before starting a response. On success, stream progress and one unsaved draft."""
        dataset = self.dataset_access.require_accessible(context, dataset_id)
        return self._generate(context, DatasetRef(dataset.workspace_id, dataset.id))

    def _generate(self, context: RequestContext, ref: DatasetRef) -> Generator[DescriptionProgress | DescriptionDraft]:
        """Reduce all accessible text. Empty input, invalid output or a stalled reduction aborts the draft."""
        texts = self.source.iter_description_text(ref)
        first = next(texts, None)
        if first is None:
            raise NoDescriptionContentError
        model = self.model_for(context, self.max_length)
        inputs: Iterable[str] = chain([first], texts)
        completed = 0
        previous_count: int | None = None
        while True:
            summaries: list[str] = []
            for batch in _batches(inputs, model.batch_chars):
                for summary in _summarize(model, batch):
                    if not summary or len(summary) > self.max_length:
                        raise DescriptionGenerationError("Invalid description length")
                    summaries.append(summary)
                    if previous_count is not None and len(summaries) >= previous_count:
                        raise DescriptionGenerationError("Partial descriptions do not fit together")
                    completed += 1
                    yield DescriptionProgress(completed)
            if not summaries:
                raise NoDescriptionContentError
            if len(summaries) == 1:
                yield DescriptionDraft(summaries[0])
                return
            previous_count = len(summaries)
            inputs = summaries
