from datetime import UTC, datetime
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch

from requests import Response

from bapp_connectors.core.dto.ads import AdInsightsLevel
from bapp_connectors.core.errors import ProviderError, UnsupportedFeatureError, ValidationError
from bapp_connectors.core.ports import AdsPort, AdsReportingPort
from bapp_connectors.core.registry import registry
from bapp_connectors.providers.ads.chatgpt import ChatGPTAdsAdapter


class ChatGPTAdsTests(TestCase):
    def setUp(self):
        self.adapter = registry.create_adapter("ads", "chatgpt", credentials={"token": "fixture"})
        self.now = datetime.now(UTC)

    def report(self):
        return self.adapter.get_insights(AdInsightsLevel.CAMPAIGN, "cmp_1", self.now, self.now)

    @patch("requests.Session.request")
    def test_api_contract(self, request):
        def reply(data):
            response = Response()
            response.status_code = 200
            response._content = data
            return response

        account = reply(b'{"id":"acc","currency_code":"USD","timezone":"UTC"}')
        request.side_effect = [
            account,
            reply(b'{"data":[{"name":"Launch","id":"cmp_1"}],"has_more":true,"last_id":"cmp_1"}'),
            account,
            reply(b'{"data":[{"campaign_id":"cmp_1","spend":12.5,"clicks":2}]}'),
            account,
            reply(b'{"data":[{"campaign_id":"cmp_1","spend_micros":1230000}]}'),
            account,
            reply(b'{"data":[],"has_more":true}'),
        ]
        self.assertTrue(self.adapter.test_connection().success)
        self.assertEqual(self.adapter.list_campaigns().cursor, "cmp_1")
        insight = self.report()[0]
        self.assertEqual((insight.spend, insight.currency, insight.clicks), (Decimal("12.5"), "USD", 2))
        self.assertEqual(request.call_args.args, ("GET", "https://api.ads.openai.com/v1/campaigns/cmp_1/insights"))
        self.assertEqual(request.call_args.kwargs["headers"]["Authorization"], "Bearer fixture")
        self.assertEqual(request.call_args.kwargs["params"]["time_granularity"], "none")
        self.assertFalse(request.call_args.kwargs["allow_redirects"])
        self.assertEqual(self.report()[0].spend, Decimal("1.23"))
        with self.assertRaises(ProviderError):
            self.report()
        self.assertTrue(all(call.args[0] == "GET" for call in request.call_args_list))

    def test_registration_and_permissions(self):
        self.assertIsInstance(self.adapter, ChatGPTAdsAdapter)
        self.assertIsInstance(self.adapter, AdsReportingPort)
        self.assertNotIsInstance(self.adapter, AdsPort)
        self.assertFalse(hasattr(self.adapter, "create_campaign"))
        self.assertTrue(self.adapter.manifest.auth.required_fields[0].sensitive)
        self.assertFalse(ChatGPTAdsAdapter({}).test_connection().success)
        with self.assertRaises(ValidationError):
            self.adapter.get_campaign("../campaigns")
        with self.assertRaises(UnsupportedFeatureError):
            self.adapter.get_insights(AdInsightsLevel.AD)
        with self.assertRaises(ValidationError):
            self.adapter.get_insights(AdInsightsLevel.CAMPAIGN, since=self.now)

    def test_pagination_and_missing_metrics(self):
        http = Mock()
        adapter = ChatGPTAdsAdapter({"token": "test"}, http_client=http)
        account = {"id": "account1", "currency_code": "RON", "timezone": "Europe/Bucharest"}
        http.get.side_effect = [
            {"id": "campaign1", "name": "New", "status": "active"},
            account,
            {"data": [{"campaign_id": "campaign1", "spend": 0}], "has_more": True, "last_id": "first"},
            {"data": [{"campaign_id": "campaign2", "conversions": 1.5}]},
            account,
            {"data": [{"clicks": 2}]},
            account,
            {"data": [], "coverage": {"has_retention_gap": True}},
        ]
        self.assertEqual(adapter.get_campaign("campaign1").status, "active")
        first, second = adapter.get_insights(AdInsightsLevel.CAMPAIGN)
        self.assertEqual(http.get.call_args.kwargs["params"]["after"], "first")
        self.assertEqual(first.spend, 0)
        self.assertIsNone(second.spend)
        self.assertEqual(second.conversions, 1.5)
        total = adapter.get_insights(AdInsightsLevel.ACCOUNT)[0]
        self.assertEqual((total.entity_id, total.currency, total.clicks), ("account1", "RON", 2))
        with self.assertRaises(ProviderError):
            adapter.get_insights(AdInsightsLevel.ACCOUNT)
