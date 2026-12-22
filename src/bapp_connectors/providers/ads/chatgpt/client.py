"""Only read operations against the fixed OpenAI Ads API host."""

import re
from typing import TYPE_CHECKING

from bapp_connectors.core.errors import ProviderError, ValidationError
from bapp_connectors.providers.ads.chatgpt.errors import parse
from bapp_connectors.providers.ads.chatgpt.models import Account, Campaign, Page

if TYPE_CHECKING:
    from bapp_connectors.core.http import ResilientHttpClient


def campaign_path(campaign_id: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", campaign_id):
        raise ValidationError("Invalid campaign ID.")
    return f"campaigns/{campaign_id}"


class ChatGPTAdsClient:
    def __init__(self, http: "ResilientHttpClient"):
        self.http = http

    def _get(self, path: str, **params) -> dict:
        data = self.http.get(path, params=params, allow_redirects=False, timeout=15)
        if not isinstance(data, dict) or data.get("error"):
            raise ProviderError("Invalid OpenAI Ads response.")
        return data

    def account(self) -> Account:
        return parse(Account, self._get("ad_account"))

    def campaigns(self, cursor: str | None) -> Page:
        return parse(Page, self._get("campaigns", **({"after": cursor} if cursor else {})))

    def campaign(self, campaign_id: str) -> Campaign:
        return parse(Campaign, self._get(campaign_path(campaign_id)))

    def insights(self, entity_id: str | None, params: dict) -> Page:
        resource = campaign_path(entity_id) if entity_id else "ad_account"
        return parse(Page, self._get(f"{resource}/insights", **params))
