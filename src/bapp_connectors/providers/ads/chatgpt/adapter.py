"""Campaign and account reporting, https://developers.openai.com/ads/reporting."""

import json
from datetime import datetime

from bapp_connectors.core.dto import ConnectionTestResult, PaginatedResult
from bapp_connectors.core.dto.ads import AdCampaign, AdInsights, AdInsightsLevel
from bapp_connectors.core.errors import ConnectorError, ProviderError, UnsupportedFeatureError, ValidationError
from bapp_connectors.core.http import BearerAuth, ResilientHttpClient
from bapp_connectors.core.ports import AdsReportingPort
from bapp_connectors.providers.ads.chatgpt import mappers
from bapp_connectors.providers.ads.chatgpt.client import ChatGPTAdsClient
from bapp_connectors.providers.ads.chatgpt.errors import parse
from bapp_connectors.providers.ads.chatgpt.manifest import manifest
from bapp_connectors.providers.ads.chatgpt.models import Campaign, Insights


class ChatGPTAdsAdapter(AdsReportingPort):
    manifest = manifest

    def __init__(
        self, credentials: dict, http_client: ResilientHttpClient | None = None, config: dict | None = None, **kwargs
    ):
        token = credentials.get("token", "")
        self._configured = bool(token.strip())
        self.client = ChatGPTAdsClient(
            http_client
            or ResilientHttpClient(
                base_url=manifest.base_url, auth=BearerAuth(token=token), provider_name=manifest.name
            )
        )

    def validate_credentials(self) -> bool:
        return self._configured

    def test_connection(self) -> ConnectionTestResult:
        if self.validate_credentials():
            try:
                account = self.client.account()
                return ConnectionTestResult(
                    success=True,
                    message="OpenAI Ads connected.",
                    details={"currency": account.currency_code, "timezone": account.timezone},
                )
            except ConnectorError:
                pass
        return ConnectionTestResult(success=False, message="Cannot read the OpenAI Ads account.")

    def list_campaigns(self, cursor: str | None = None) -> PaginatedResult[AdCampaign]:
        page = self.client.campaigns(cursor)
        if page.has_more and (not page.last_id or cursor == page.last_id):
            raise ProviderError("Invalid OpenAI Ads campaign cursor.")
        return PaginatedResult[AdCampaign](
            items=[mappers.campaign(parse(Campaign, row)) for row in page.data],
            cursor=page.last_id if page.has_more else None,
            has_more=page.has_more,
        )

    def get_campaign(self, campaign_id: str) -> AdCampaign:
        result = self.client.campaign(campaign_id)
        if result.id != campaign_id:
            raise ProviderError("Unexpected OpenAI Ads campaign.")
        return mappers.campaign(result)

    def get_insights(
        self,
        level: AdInsightsLevel,
        entity_id: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[AdInsights]:
        level = AdInsightsLevel(level)
        if level not in (AdInsightsLevel.ACCOUNT, AdInsightsLevel.CAMPAIGN):
            raise UnsupportedFeatureError("OpenAI Ads supports account and campaign reporting.")
        if (since is None) != (until is None) or (since and until and since.date() > until.date()):
            raise ValidationError("Supply both dates of an inclusive reporting period.")
        account = self.client.account()
        fields = ["impressions", "clicks", "spend", "conversions", "order_created_attributed_sales"]
        if level == AdInsightsLevel.CAMPAIGN:
            fields.append("campaign_id")
        else:
            entity_id = None
        params = {
            "aggregation_level": level.value if level == AdInsightsLevel.CAMPAIGN else "ad_account",
            "time_granularity": "none",
            "fields[]": fields,
        }
        if since and until:
            params["time_ranges[]"] = json.dumps(
                {
                    "type": "date_range",
                    "since": since.date().isoformat(),
                    "until": until.date().isoformat(),
                    "timezone": account.timezone,
                }
            )
        rows = {}
        cursors = set()
        while True:
            page = self.client.insights(entity_id, params)
            if (page.coverage or {}).get("has_retention_gap"):
                raise ProviderError("Incomplete OpenAI Ads reporting period.")
            for raw in page.data:
                item = mappers.insight(parse(Insights, raw), level, account)
                if (entity_id and item.entity_id != entity_id) or item.entity_id in rows:
                    raise ProviderError("Unexpected or duplicate OpenAI Ads report row.")
                rows[item.entity_id] = item
            if not page.has_more:
                return list(rows.values())
            if not page.last_id or page.last_id in cursors or len(cursors) >= 100:
                raise ProviderError("Incomplete OpenAI Ads report.")
            cursors.add(page.last_id)
            params["after"] = page.last_id
