# This file has been edited with the assistance of an AI tool.
"""LiteLLM Bedrock provider — routes Claude Code through AWS Bedrock."""

import json
from typing import TYPE_CHECKING, Any, ClassVar, override

from agent_wrap.domain.providers.base import Provider
from agent_wrap.domain.providers.litellm_bedrock.constants import (
    CACHE_WRITE_INFERENCE_TYPE,
    DEFAULT_REGION_LABEL,
    INFERENCE_FIELDS,
    MODEL_NAME_RE,
    ON_DEMAND_FEATURE,
    PRICE_UNIT,
    PRICING_URL,
    REQUIRED_PRICE_FIELDS,
)
from agent_wrap.domain.providers.pricing import PricingCache

if TYPE_CHECKING:
    from pathlib import Path

    from agent_wrap.domain.display.service import DisplayService
    from agent_wrap.domain.providers.models import PriceTable


class _BedrockPricing:
    """Fetches AWS Bedrock Claude prices and caches the result."""

    @staticmethod
    def _model_key(attributes: dict[str, Any]) -> str | None:
        match = MODEL_NAME_RE.match(attributes.get("model", ""))
        if match is None:
            return None
        family = match.group("family") or match.group("family_last")
        version = match.group("version") or match.group("version_first")
        return f"claude-{family.lower()}-{version.replace('.', '-')}"

    @staticmethod
    def _price_field(inference_type: str, description: str) -> str | None:
        if inference_type == CACHE_WRITE_INFERENCE_TYPE:
            marker = description.lower()
            return "cw_1h" if ("1h" in marker or "1 hour" in marker) else "cw_5m"
        return INFERENCE_FIELDS.get(inference_type)

    @staticmethod
    def _rate(
        attributes: dict[str, Any], dimension: dict[str, Any]
    ) -> tuple[str, str, float] | None:
        description = dimension.get("description", "")
        if "Long Context" in description or dimension.get("unit") != PRICE_UNIT:
            return None
        field = _BedrockPricing._price_field(attributes.get("inferenceType", ""), description)
        if field is None:
            return None
        try:
            price = float(dimension["pricePerUnit"]["USD"])
        except KeyError, TypeError, ValueError:
            return None
        tier = "global" if "Global" in description else "regional"
        return field, tier, price

    @staticmethod
    def _collect_rates(
        data_json: dict[str, Any],
    ) -> dict[str, dict[str, dict[str, float]]]:
        rates: dict[str, dict[str, dict[str, float]]] = {}
        on_demand = data_json.get("terms", {}).get("OnDemand", {})
        for sku, product in data_json.get("products", {}).items():
            attributes = product.get("attributes", {})
            if attributes.get("feature") != ON_DEMAND_FEATURE:
                continue
            canonical = _BedrockPricing._model_key(attributes)
            if canonical is None:
                continue
            for term in on_demand.get(sku, {}).values():
                for dimension in term.get("priceDimensions", {}).values():
                    rate = _BedrockPricing._rate(attributes, dimension)
                    if rate is None:
                        continue
                    field, tier, price = rate
                    rates.setdefault(canonical, {}).setdefault(tier, {})[field] = price
        return rates

    @staticmethod
    def build_pricing_table(data_json: dict[str, Any]) -> dict[str, dict[str, float]]:
        table: dict[str, dict[str, float]] = {}
        for canonical, tiers in _BedrockPricing._collect_rates(data_json).items():
            for tier in ("regional", "global"):
                row = tiers.get(tier)
                if row is not None and all(field in row for field in REQUIRED_PRICE_FIELDS):
                    table[canonical] = {field: row[field] for field in REQUIRED_PRICE_FIELDS}
                    break
        return table

    @staticmethod
    def scrape() -> tuple[PriceTable, dict[str, Any]]:
        data = json.loads(PricingCache.http_get(PRICING_URL))
        prices = _BedrockPricing.build_pricing_table(data)
        return prices, {"region": DEFAULT_REGION_LABEL}

    @staticmethod
    def load_prices(
        cache_path: Path,
        display: DisplayService,
        provider: str,
        *,
        refresh_pricing_data: bool = False,
    ) -> PriceTable:
        return PricingCache.load(
            cache_path,
            display,
            provider,
            refresh=refresh_pricing_data,
            scrape=_BedrockPricing.scrape,
            # A document from a different region is fresh and useless at once: every
            # figure in it is a price somewhere the agent is not running.
            still_valid=lambda cached: cached.get("region") == DEFAULT_REGION_LABEL,
        )


class BedrockProvider(Provider):
    name = "litellm-bedrock"
    secret_description: ClassVar[str] = "AWS Bedrock Bearer Token"  # noqa: S105

    @override
    def get_sidecar_env(self, secrets: dict[str, Any]) -> dict[str, str]:
        return {
            "AWS_BEARER_TOKEN_BEDROCK": secrets.get("api_key", ""),
            "AWS_REGION_NAME": "us-east-1",
        }

    @override
    def get_agent_env(self, master_key: str, base_url: str) -> dict[str, str]:
        return {
            "AWS_BEARER_TOKEN_BEDROCK": master_key,
            "ANTHROPIC_BEDROCK_BASE_URL": f"{base_url}/bedrock",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "AWS_REGION": "us-east-1",
        }

    @override
    def _get_pricing(self, *, refresh_pricing_data: bool = False) -> PriceTable:
        return _BedrockPricing.load_prices(
            self._pricing_cache_path(),
            self._display,
            self.name,
            refresh_pricing_data=refresh_pricing_data,
        )
