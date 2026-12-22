"""Normalize campaign status and account-currency amounts."""

from decimal import Decimal

from bapp_connectors.core.dto.ads import AdCampaign, AdEntityStatus, AdInsights, AdInsightsLevel
from bapp_connectors.core.errors import ProviderError
from bapp_connectors.providers.ads.chatgpt.models import Account, Campaign, Insights


def campaign(row: Campaign) -> AdCampaign:
    try:
        status = AdEntityStatus(row.status.lower())
    except ValueError:
        status = AdEntityStatus.UNKNOWN
    return AdCampaign(id=row.id, name=row.name, status=status)


def insight(row: Insights, level: AdInsightsLevel, account: Account) -> AdInsights:
    entity_id = row.campaign_id if level == AdInsightsLevel.CAMPAIGN else account.id
    if not entity_id:
        raise ProviderError("Missing campaign ID in OpenAI Ads report.")
    spend = row.spend
    if spend is None and row.spend_micros is not None:
        spend = Decimal(row.spend_micros) / 1_000_000
    return AdInsights(
        level=level,
        entity_id=entity_id,
        currency=account.currency_code,
        impressions=row.impressions,
        clicks=row.clicks,
        spend=spend,
        conversions=row.conversions,
        conversion_value=row.order_created_attributed_sales,
    )
