"""OpenAI Ads API. Credentials are scoped to one ad account."""

from bapp_connectors.core.manifest import AuthConfig, CredentialField, ProviderManifest
from bapp_connectors.core.ports import AdsReportingPort
from bapp_connectors.core.types import AuthStrategy, ProviderFamily

manifest = ProviderManifest(
    name="chatgpt",
    family=ProviderFamily.ADS,
    display_name="ChatGPT Ads",
    description="Read campaigns, spend and performance from the OpenAI Ads API.",
    base_url="https://api.ads.openai.com/v1/",
    allow_multiple=True,
    auth=AuthConfig(
        strategy=AuthStrategy.BEARER,
        required_fields=[
            CredentialField(
                name="token",
                label="OpenAI Ads API key",
                sensitive=True,
                help_text="Use the ad account key from Ads Manager.",
            )
        ],
    ),
    capabilities=[AdsReportingPort],
)
