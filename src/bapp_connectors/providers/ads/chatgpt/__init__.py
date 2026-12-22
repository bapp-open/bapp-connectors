"""Read-only reporting for ChatGPT Ads."""

from bapp_connectors.core.registry import registry
from bapp_connectors.providers.ads.chatgpt.adapter import ChatGPTAdsAdapter
from bapp_connectors.providers.ads.chatgpt.manifest import manifest

__all__ = ["ChatGPTAdsAdapter", "manifest"]

registry.register(ChatGPTAdsAdapter)
