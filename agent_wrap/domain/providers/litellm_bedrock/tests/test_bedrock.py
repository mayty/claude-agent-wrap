# This file has been edited with the assistance of an AI tool.
"""Tests for the litellm-bedrock provider."""

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import httpx2
import pytest

from agent_wrap.domain.display.service import DisplayService
from agent_wrap.domain.providers import litellm_bedrock as provider_module
from agent_wrap.domain.providers.base import Provider
from agent_wrap.domain.providers.litellm_bedrock.constants import (
    DEFAULT_REGION_LABEL,
    PRICING_URL,
)
from agent_wrap.domain.providers.litellm_bedrock.provider import (
    _BedrockPricing,
)
from agent_wrap.domain.providers.pricing import PricingCache
from agent_wrap.domain.providers.service import ProviderService
from agent_wrap.domain.sidecars.service import (
    LiteLLMSidecar,
    SidecarService,
)

if TYPE_CHECKING:
    import pytest_mock


@pytest.fixture
def bedrock() -> Provider:
    """Return a Provider for litellm-bedrock with no-op sidecar."""
    svc = Mock(spec=SidecarService)
    svc.create_litellm_sidecar.return_value = Mock(spec=LiteLLMSidecar)
    ps = ProviderService(sidecar_service=svc, display_service=Mock(spec=DisplayService))
    p = ps.get_provider("litellm-bedrock")
    assert isinstance(p, Provider)
    return p


@pytest.fixture
def bedrock_spec(mocker: pytest_mock.MockFixture) -> Provider:
    """Return a Provider with spec-mocked sidecar for sidecar tests."""
    svc = mocker.Mock(spec=SidecarService)
    svc.create_litellm_sidecar.return_value = mocker.Mock(spec=LiteLLMSidecar)
    ps = ProviderService(sidecar_service=svc, display_service=Mock(spec=DisplayService))
    p = ps.get_provider("litellm-bedrock")
    assert isinstance(p, Provider)
    return p


def test_bedrock_master_key_prefix(bedrock: Provider):
    p = bedrock
    assert p.master_key_prefix == "sk-aw-"


def test_bedrock_declares_litellm_sidecar(bedrock_spec: Provider):
    p = bedrock_spec
    assert p.sidecar() is p._sidecar_service.create_litellm_sidecar.return_value  # pyrefly: ignore [missing-attribute]


def test_bedrock_get_sidecar_env(bedrock: Provider):
    p = bedrock
    env = p.get_sidecar_env({"api_key": "my-aws-key"})
    assert "AWS_BEARER_TOKEN_BEDROCK" in env
    assert env["AWS_BEARER_TOKEN_BEDROCK"] == "my-aws-key"


def test_bedrock_get_agent_env(bedrock: Provider):
    p = bedrock
    env = p.get_agent_env("sk-aw-abc123", "http://proxy:4000/bedrock")
    assert env["AWS_BEARER_TOKEN_BEDROCK"] == "sk-aw-abc123"
    assert env["ANTHROPIC_BEDROCK_BASE_URL"] == "http://proxy:4000/bedrock/bedrock"
    assert env["CLAUDE_CODE_USE_BEDROCK"] == "1"
    assert env["AWS_REGION"] == "us-east-1"


def test_bedrock_secret_description(bedrock: Provider):
    p = bedrock
    assert p.secret_description == "AWS Bedrock Bearer Token"
    assert p.required_secrets() == [("api_key", p.secret_description)]


def _offer(*rows: tuple[str, str, str, float, str]) -> dict[str, Any]:
    products = {}
    terms = {}
    for index, (model, inference_type, description, price, feature) in enumerate(rows):
        sku = f"sku-{index}"
        products[sku] = {
            "attributes": {
                "model": model,
                "feature": feature,
                "inferenceType": inference_type,
            }
        }
        terms[sku] = {
            f"term-{index}": {
                "priceDimensions": {
                    f"dim-{index}": {
                        "description": description,
                        "unit": "1M tokens",
                        "pricePerUnit": {"USD": str(price)},
                    }
                }
            }
        }
    return {"products": products, "terms": {"OnDemand": terms}}


def _tier_rows(
    model: str,
    input_price: float,
    tier: str,
    *,
    feature: str = "On-demand Inference",
    long_context: bool = False,
) -> list[tuple[str, str, str, float, str]]:
    suffix = (", Global" if tier == "global" else "") + (", Long Context" if long_context else "")
    return [
        (model, "Input tokens", f"Input Tokens - Standard{suffix}", input_price, feature),
        (model, "Output tokens", f"Output Tokens - Standard{suffix}", input_price * 5, feature),
        (
            model,
            "Prompt cache write input tokens",
            f"Cache Write Tokens - Standard{suffix}",
            input_price * 1.25,
            feature,
        ),
        (
            model,
            "Prompt cache write input tokens",
            f"Cache Write Tokens (1h TTL) - Standard{suffix}",
            input_price * 2,
            feature,
        ),
        (
            model,
            "Prompt cache read input tokens",
            f"Cache Read Tokens - Standard{suffix}",
            input_price / 10,
            feature,
        ),
    ]


@pytest.mark.parametrize("tiers", [("regional", "global"), ("global", "regional")])
def test_build_pricing_table_prefers_regional_rates(tiers: tuple[str, str]) -> None:
    rows = []
    for tier in tiers:
        rows.extend(_tier_rows("Claude Opus 4.8", 10.0 if tier == "regional" else 8.0, tier))

    table = _BedrockPricing.build_pricing_table(_offer(*rows))

    assert table["claude-opus-4-8"] == {
        "in": 10.0,
        "out": 50.0,
        "cw_5m": 12.5,
        "cw_1h": 20.0,
        "cr": 1.0,
    }


def test_build_pricing_table_falls_back_to_global_rates() -> None:
    table = _BedrockPricing.build_pricing_table(
        _offer(*_tier_rows("Claude Fable 5", 8.0, "global"))
    )
    assert table["claude-fable-5"]["in"] == 8.0
    assert table["claude-fable-5"]["cw_1h"] == 16.0


def test_build_pricing_table_splits_the_cache_write_ttls() -> None:
    table = _BedrockPricing.build_pricing_table(
        _offer(*_tier_rows("Claude Sonnet 4.6", 10.0, "regional"))
    )
    row = table["claude-sonnet-4-6"]
    assert row["cw_5m"] == 12.5
    assert row["cw_1h"] == 20.0


def test_build_pricing_table_drops_a_model_missing_a_rate() -> None:
    rows = [
        row
        for row in _tier_rows("Claude Sonnet 4.6", 10.0, "regional")
        if not row[2].startswith("Cache Write Tokens (1h TTL)")
    ]
    assert _BedrockPricing.build_pricing_table(_offer(*rows)) == {}


def test_build_pricing_table_ignores_non_on_demand_and_non_claude_products() -> None:
    rows = [
        *_tier_rows("Claude Sonnet 5", 10.0, "regional", feature="Batch Inference"),
        *_tier_rows(
            "Claude Opus 5",
            10.0,
            "regional",
            feature="Provisioned Throughput Inference",
        ),
        *_tier_rows("Other Model", 10.0, "regional"),
    ]
    assert _BedrockPricing.build_pricing_table(_offer(*rows)) == {}


def test_build_pricing_table_ignores_long_context_rates() -> None:
    rows = [
        *_tier_rows("Claude Haiku 5.5", 10.0, "regional"),
        *_tier_rows("Claude Haiku 5.5", 5.0, "regional", long_context=True),
        *_tier_rows("Claude Sonnet 5", 10.0, "regional", long_context=True),
    ]

    table = _BedrockPricing.build_pricing_table(_offer(*rows))

    assert set(table) == {"claude-haiku-5-5"}
    assert table["claude-haiku-5-5"]["in"] == 10.0


def test_build_pricing_table_reads_version_before_family() -> None:
    table = _BedrockPricing.build_pricing_table(
        _offer(*_tier_rows("Claude 4.5 Haiku", 10.0, "regional"))
    )
    assert "claude-haiku-4-5" in table


def test_scrape_fetches_the_offer_file(mocker: pytest_mock.MockFixture) -> None:
    http_get = mocker.patch.object(PricingCache, "http_get", autospec=True)
    http_get.return_value = _offer_json()

    prices, extra = _BedrockPricing.scrape()

    http_get.assert_called_once_with(PRICING_URL)
    assert prices["claude-opus-4-8"]["in"] == 3.0
    assert extra == {"region": DEFAULT_REGION_LABEL}


def _fresh_cache(tmp_path: Path) -> Path:
    """Write a brand-new pricing cache; return its path."""
    cache_path = tmp_path / "pricing.json"
    cache_path.write_text(
        json.dumps(
            {
                "region": DEFAULT_REGION_LABEL,
                "fetched_at": time.time(),
                "prices": {"claude-sonnet-4-5": {"in": 1.0}},
            }
        ),
        encoding="utf-8",
    )
    return cache_path


def _offer_json() -> bytes:
    return json.dumps(_offer(*_tier_rows("Claude Opus 4.8", 3.0, "regional"))).encode()


def test_load_prices_serves_fresh_cache_without_fetching(
    tmp_path: Path, mocker: pytest_mock.MockFixture
):
    cache_path = _fresh_cache(tmp_path)
    http_get = mocker.patch.object(PricingCache, "http_get", autospec=True)

    prices = _BedrockPricing.load_prices(cache_path, Mock(spec=DisplayService), "litellm-bedrock")

    assert prices == {"claude-sonnet-4-5": {"in": 1.0}}
    http_get.assert_not_called()


def test_load_prices_force_refetches_fresh_cache(tmp_path: Path, mocker: pytest_mock.MockFixture):
    """``refresh_pricing_data=True`` bypasses even a brand-new cache and re-fetches."""
    cache_path = _fresh_cache(tmp_path)
    http_get = mocker.patch.object(PricingCache, "http_get", autospec=True)
    http_get.return_value = _offer_json()

    display = Mock(spec=DisplayService)

    prices = _BedrockPricing.load_prices(
        cache_path, display, "litellm-bedrock", refresh_pricing_data=True
    )

    # Freshly built from the mocked offer file, not the cached placeholder row.
    assert prices["claude-opus-4-8"]["in"] == 3.0
    assert "claude-sonnet-4-5" not in prices
    http_get.assert_called_once()
    display.error.assert_not_called()


def test_load_prices_reports_fetch_failure_and_serves_stale_cache(
    tmp_path: Path, mocker: pytest_mock.MockFixture
):
    cache_path = _fresh_cache(tmp_path)
    http_get = mocker.patch.object(PricingCache, "http_get", autospec=True)
    http_get.side_effect = httpx2.ConnectError("connection refused")
    display = Mock(spec=DisplayService)

    prices = _BedrockPricing.load_prices(
        cache_path, display, "litellm-bedrock", refresh_pricing_data=True
    )

    assert prices == {"claude-sonnet-4-5": {"in": 1.0}}
    display.error.assert_called_once()
    message = display.error.call_args.args[0]
    assert message.startswith("litellm-bedrock: fetching pricing failed")
    assert "connection refused" in message
    assert "stale cached prices" in message


def test_load_prices_reports_unparseable_feed_without_cache(
    tmp_path: Path, mocker: pytest_mock.MockFixture
):
    """An offer the scraper finds nothing in is an error, not a provider that costs nothing."""
    cache_path = tmp_path / "pricing.json"
    http_get = mocker.patch.object(PricingCache, "http_get", autospec=True)
    http_get.return_value = json.dumps(_offer()).encode()
    display = Mock(spec=DisplayService)

    prices = _BedrockPricing.load_prices(cache_path, display, "litellm-bedrock")

    assert prices == {}
    assert not cache_path.exists()
    display.error.assert_called_once()
    message = display.error.call_args.args[0]
    assert "no prices found" in message
    assert "costs will be reported as unknown" in message


def test_bedrock_config_routes_every_model_through_the_bedrock_wildcard():
    """
    The `bedrock/*` wildcard is what lets `/bedrock/model/<id>/invoke*` resolve for any
    model ID — including inference profiles like `us.anthropic.claude-opus-4-7` — without
    enumerating each one. Narrowing it to named models would 404 every unlisted profile.
    """
    config_path = Path(provider_module.__file__).parent / "config.yaml"
    lines = [
        line
        for line in config_path.read_text(encoding="utf-8").splitlines()
        if not line.strip().startswith("#")
    ]
    text = "\n".join(lines)
    assert 'model: "bedrock/*"' in text
