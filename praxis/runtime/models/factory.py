from __future__ import annotations

from collections.abc import Callable

from praxis.runtime.config.schema import ModelSection
from praxis.runtime.kernel.errors import ConfigError, RuntimeFault
from praxis.runtime.kernel.registry import Registry
from praxis.runtime.models.base import ModelClient
from praxis.runtime.models.budget import BudgetedModel, Ledger

ProviderFactory = Callable[[ModelSection], ModelClient]

PROVIDERS: Registry[ProviderFactory] = Registry("model provider")


def _anthropic(config: ModelSection) -> ModelClient:
    from praxis.runtime.models.anthropic_client import AnthropicModel

    return AnthropicModel(config)


def _openai(config: ModelSection) -> ModelClient:
    from praxis.runtime.models.openai_client import OpenAIModel

    return OpenAIModel(config)


PROVIDERS.register("anthropic", _anthropic)
PROVIDERS.register("bedrock", _anthropic)  # Claude on AWS Bedrock
PROVIDERS.register("vertex", _anthropic)  # Claude on Google Vertex AI
PROVIDERS.register("openai", _openai)


def _scripted(config: ModelSection) -> ModelClient:
    from praxis.runtime.models.scripted import from_config

    return from_config(config)


PROVIDERS.register("scripted", _scripted)


def create_model(config: ModelSection) -> ModelClient:
    """Builds the configured provider, wrapped in the cost guard if one is set."""
    try:
        client = PROVIDERS.get(config.provider)(config)
    except RuntimeFault:
        raise
    except ImportError as exc:
        raise ConfigError(
            f"the '{config.provider}' provider needs a package that is not installed: {exc}"
        ) from exc
    except Exception as exc:  # noqa: BLE001 - e.g. a missing or malformed script file
        raise ConfigError(f"could not create the '{config.provider}' model: {exc}") from exc
    if config.fallback_models:
        from praxis.runtime.models.fallback import FallbackModel

        client = FallbackModel(client, config)
    if config.max_budget_usd is not None:
        from praxis.runtime.models.budget import DollarBudget

        if config.price_input_per_mtok is None or config.price_output_per_mtok is None:
            raise ConfigError(
                "max_budget_usd needs model.price_input_per_mtok and model.price_output_per_mtok"
            )
        ledger = Ledger(f"{config.budget_ledger}.usd" if config.budget_ledger else None)
        client = DollarBudget(
            client,
            config.max_budget_usd,
            config.price_input_per_mtok,
            config.price_output_per_mtok,
            ledger,
        )
    if config.budget_tokens is not None:
        return BudgetedModel(client, config.budget_tokens, Ledger(config.budget_ledger))
    return client
