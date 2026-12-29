"""Use real model schemas and messages while keeping provider calls local."""

from unittest.mock import create_autospec, patch

import pytest

from core.errors.error import ProviderTokenNotInitError
from core.model_context import get_credit_usage_metadata
from core.model_manager import ModelInstance
from graphon.model_runtime.entities.common_entities import I18nObject
from graphon.model_runtime.entities.llm_entities import LLMResult, LLMUsage
from graphon.model_runtime.entities.message_entities import (
    AssistantPromptMessage,
    SystemPromptMessage,
    UserPromptMessage,
)
from graphon.model_runtime.entities.model_entities import (
    AIModelEntity,
    FetchFrom,
    ModelPropertyKey,
    ModelType,
    ParameterRule,
    ParameterType,
)
from machinery.context import RequestContext
from services.knowledge.datasets.description import DescriptionModelUnavailableError
from services.knowledge.datasets.description_model import WorkspaceDescriptionModel, default_description_model


def test_workspace_model_measures_full_prompt_and_reserves_the_provider_output_limit() -> None:
    """An oversized prompt must cost no inference. A fitting prompt returns only the visible response."""
    model = create_autospec(ModelInstance, instance=True, spec_set=True)
    label = I18nObject(en_US="Workspace model")
    model.get_model_schema.return_value = AIModelEntity(
        model="workspace",
        label=label,
        model_type=ModelType.LLM,
        fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
        model_properties={ModelPropertyKey.CONTEXT_SIZE: 2048},
        parameter_rules=[
            ParameterRule(name="max_tokens", label=label, type=ParameterType.INT, max=1024),
            ParameterRule(name="output_limit", label=label, type=ParameterType.INT, use_template="max_tokens", max=256),
            ParameterRule(name="max_completion_tokens", label=label, type=ParameterType.INT, max=512),
        ],
    )
    model.get_llm_num_tokens.side_effect = [1793, 1792]
    model.invoke_llm.return_value = LLMResult(
        model="workspace",
        message=AssistantPromptMessage(content="<think>planning</think>Warehouse policy"),
        usage=LLMUsage.empty_usage(),
    )
    context = RequestContext("request", None, "account", "workspace")
    with patch("services.knowledge.datasets.description_model.ModelManager", autospec=True) as manager:
        resolve = manager.for_tenant.return_value.get_default_model_instance
        resolve.return_value = model
        adapter = default_description_model(context, 213)
        manager.for_tenant.assert_called_once_with(tenant_id="workspace", user_id="account")
        resolve.assert_called_once_with(tenant_id="workspace", model_type=ModelType.LLM)

    assert adapter.describe_if_fits("all chapters") is None
    model.invoke_llm.assert_not_called()
    original_metadata = get_credit_usage_metadata()
    assert adapter.describe_if_fits("warehouse") == "Warehouse policy"
    assert get_credit_usage_metadata() == original_metadata
    prompt = model.get_llm_num_tokens.call_args.kwargs["prompt_messages"]
    instruction, source = prompt
    assert isinstance(instruction, SystemPromptMessage)
    assert "213" in instruction.get_text_content()
    assert isinstance(source, UserPromptMessage)
    assert source.get_text_content() == "warehouse"
    model.invoke_llm.assert_called_once_with(
        prompt_messages=prompt, model_parameters={"output_limit": 256}, stream=False
    )


def test_missing_workspace_llm_keeps_the_configuration_error_distinct() -> None:
    """The editor can guide users to configure the workspace model without exposing provider errors."""
    context = RequestContext("request", None, "account", "workspace")
    with patch("services.knowledge.datasets.description_model.ModelManager", autospec=True) as manager:
        manager.for_tenant.return_value.get_default_model_instance.side_effect = ProviderTokenNotInitError
        with pytest.raises(DescriptionModelUnavailableError):
            default_description_model(context, 400)


def test_missing_token_count_does_not_send_an_oversized_prompt() -> None:
    """A provider returning zero tokens must still respect the input budget for multibyte text."""
    model = create_autospec(ModelInstance, instance=True, spec_set=True)
    model.get_llm_num_tokens.return_value = 0
    adapter = WorkspaceDescriptionModel(model, input_tokens=1024, parameters={}, max_length=400)
    assert adapter.describe_if_fits("知识库" * 160) is None
    model.invoke_llm.assert_not_called()
