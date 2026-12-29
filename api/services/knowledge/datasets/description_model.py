"""Bind one workspace model and its context budget for the lifetime of a description request."""

from dataclasses import dataclass

from core.credit_usage import CreditUsageCreatedBy
from core.errors.error import ProviderTokenNotInitError
from core.model_context import use_credit_usage_metadata
from core.model_manager import ModelInstance, ModelManager
from graphon.model_runtime.entities.message_entities import PromptMessage, SystemPromptMessage, UserPromptMessage
from graphon.model_runtime.entities.model_entities import ModelPropertyKey, ModelType
from graphon.nodes.llm.reasoning import split_reasoning
from machinery.context import RequestContext
from services.knowledge.datasets.description import DescriptionGenerationError, DescriptionModelUnavailableError


@dataclass(frozen=True)
class WorkspaceDescriptionModel:
    """Count exactly the messages used for inference, including instructions and the response reservation."""

    model: ModelInstance
    input_tokens: int
    parameters: dict[str, int]
    max_length: int

    @property
    def batch_chars(self) -> int:
        """Bound candidate prompts before tokenization, even for models with very large context windows."""
        return min(64 * 1024, self.input_tokens * 3)

    def describe_if_fits(self, text: str) -> str | None:
        """Return visible text, or None for oversized prompts. Provider failures abort the entire draft."""
        instruction = (
            "Write one concise sentence describing the subjects of a knowledge base to help choose it for retrieval. "
            "Name every distinct topic once and omit specific answers. Use the same language as the material. "
            f"The result must be plain text, at most {self.max_length} characters. Return only the description.\n"
        )
        messages: list[PromptMessage] = [SystemPromptMessage(content=instruction), UserPromptMessage(content=text)]
        tokens = self.model.get_llm_num_tokens(prompt_messages=messages)
        if tokens <= 0:
            # Some providers return zero when token counting is unavailable.
            tokens = sum(len(message.get_text_content().encode("utf-8")) + 16 for message in messages)
        if tokens > self.input_tokens:
            return None

        with use_credit_usage_metadata({"created_by": CreditUsageCreatedBy.KNOWLEDGE_INDEXING}):
            result = self.model.invoke_llm(
                prompt_messages=messages, model_parameters=dict(self.parameters), stream=False
            )
        content, _ = split_reasoning(result.message.get_text_content(), "separated")
        return content.strip()


def default_description_model(context: RequestContext, max_length: int) -> WorkspaceDescriptionModel:
    """Resolve the actor's default LLM and reserve output using its declared parameter and upper bound."""
    tenant_id = context.active_workspace_id
    try:
        model = ModelManager.for_tenant(tenant_id=tenant_id, user_id=context.account_id).get_default_model_instance(
            tenant_id=tenant_id, model_type=ModelType.LLM
        )
    except ProviderTokenNotInitError as error:
        raise DescriptionModelUnavailableError from error
    schema = model.get_model_schema()
    context_size = int(schema.model_properties.get(ModelPropertyKey.CONTEXT_SIZE) or 2048)
    output_tokens = min(context_size // 4, 512)
    parameters: dict[str, int] = {}
    # Some providers declare more than one alias. Passing multiple output limits can invalidate a request.
    output_rules = [
        rule
        for rule in schema.parameter_rules
        if rule.use_template == "max_tokens"
        or rule.name in {"max_tokens", "max_output_tokens", "max_completion_tokens", "maxtoken"}
    ]
    if output_rules:
        rule = min(output_rules, key=lambda item: item.max if item.max is not None else float("inf"))
        if rule.max is not None:
            output_tokens = min(output_tokens, int(rule.max))
        parameters[rule.name] = output_tokens
    if output_tokens < 1:
        raise DescriptionGenerationError("Insufficient model context")
    return WorkspaceDescriptionModel(model, context_size - output_tokens, parameters, max_length)
