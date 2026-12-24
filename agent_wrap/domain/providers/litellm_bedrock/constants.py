# This file has been created with the assistance of an AI tool.
"""Constants for the LiteLLM Bedrock provider."""

import re

# AWS publishes Claude's on-demand rates in the Foundation Models offer file. The pricing
# page's Anthropic tables are rendered in an iframe and no longer carry token-price data.
PRICING_URL = (
    "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/"
    "AmazonBedrockFoundationModels/current/us-east-1/index.json"
)
DEFAULT_REGION_LABEL = "US East (N. Virginia)"

ON_DEMAND_FEATURE = "On-demand Inference"
PRICE_UNIT = "1M tokens"
CACHE_WRITE_INFERENCE_TYPE = "Prompt cache write input tokens"
INFERENCE_FIELDS = {
    "Input tokens": "in",
    "Output tokens": "out",
    "Prompt cache read input tokens": "cr",
}
REQUIRED_PRICE_FIELDS = ("in", "out", "cw_5m", "cw_1h", "cr")

# Matched against the offer's model name, whole, so "Claude Sonnet 4.6 - Long Context"
# and non-Claude products contribute no key. The offer writes both "Claude Haiku 4.5"
# and "Claude 4.5 Haiku".
MODEL_NAME_RE = re.compile(
    r"^Claude\s+(?:"
    r"(?P<family>[A-Za-z]+)\s+(?P<version>\d+(?:\.\d+)*)"
    r"|(?P<version_first>\d+(?:\.\d+)*)\s+(?P<family_last>[A-Za-z]+)"
    r")\**$"
)
