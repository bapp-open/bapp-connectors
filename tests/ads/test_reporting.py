"""Regression coverage for tenant-scoped campaign reporting."""

import json
from datetime import datetime
from unittest.mock import Mock

import pytest

from bapp_connectors.core.dto.ads import AdInsightsLevel
from bapp_connectors.core.errors import ProviderError
from bapp_connectors.providers.ads.facebook import MetaAdsAdapter
from bapp_connectors.providers.ads.tiktok import TikTokAdsAdapter


def test_facebook_campaign_report_uses_connected_account_and_pagination():
    http = Mock()
    adapter = MetaAdsAdapter({"ad_account_id": "act_12", "token": "test"}, http_client=http)
    row = {"account_id": "12", "campaign_id": "55", "account_currency": "EUR", "spend": "10"}
    http.call.side_effect = [
        {"data": [row], "paging": {"next": "https://example.invalid/", "cursors": {"after": "next"}}},
        {"data": []},
        {"data": [{**row, "account_id": "13"}]},
    ]
    report = adapter.get_insights(AdInsightsLevel.CAMPAIGN, entity_id="55")
    assert report[0].currency == "EUR"
    assert report[0].entity_id == "55"
    assert report[0].spend == 10
    for call in http.call.call_args_list:
        assert call.args == ("GET", "act_12/insights")
        params = call.kwargs["params"]
        assert {"account_id", "campaign_id", "account_currency"} <= set(params["fields"].split(","))
        assert json.loads(params["filtering"]) == [{"field": "campaign.id", "operator": "EQUAL", "value": "55"}]
    assert http.call.call_args.kwargs["params"]["after"] == "next"
    with pytest.raises(ProviderError, match="Unexpected account"):
        adapter.get_insights(AdInsightsLevel.CAMPAIGN, entity_id="55")


def test_tiktok_daily_campaign_period_pages_and_currency():
    http = Mock()
    adapter = TikTokAdsAdapter({"advertiser_id": "23", "access_token": "test"}, http_client=http)
    accounts = [{"advertiser_id": "42", "currency": "USD"}, {"advertiser_id": "23", "currency": "EUR"}]

    def page(day, number=1, total=1):
        row = {"dimensions": {"campaign_id": "123", "stat_time_day": day}, "metrics": {"spend": "4.15"}}
        return {"code": 0, "data": {"list": [row], "page_info": {"page": number, "total_page": total}}}

    http.call.side_effect = [
        {"code": 0, "data": {"list": accounts}},
        page("2026-01-01", 1, 2),
        page("2026-01-30", 2, 2),
        page("2026-01-31"),
        page("2026-03-02"),
    ]
    report = adapter.get_insights(AdInsightsLevel.CAMPAIGN, "123", datetime(2026, 1, 1), datetime(2026, 3, 31))
    assert len(report) == 4
    assert report[0].date_start == datetime(2026, 1, 1)
    assert {r.currency for r in report} == {"EUR"}
    calls = http.call.call_args_list
    assert calls[0].args == ("GET", "advertiser/info/")
    assert json.loads(calls[0].kwargs["params"]["advertiser_ids"]) == ["23"]
    periods = []
    for call in calls[1:]:
        assert call.args == ("GET", "report/integrated/get/")
        params = call.kwargs["params"]
        assert params["advertiser_id"] == "23"
        assert params["report_type"] == "BASIC"
        assert json.loads(json.loads(params["filtering"])[0]["filter_value"]) == ["123"]
        periods.append((params["start_date"], params["end_date"], params["page"]))
    assert periods == [
        ("2026-01-01", "2026-01-30", 1),
        ("2026-01-01", "2026-01-30", 2),
        ("2026-01-31", "2026-03-01", 1),
        ("2026-03-02", "2026-03-31", 1),
    ]
