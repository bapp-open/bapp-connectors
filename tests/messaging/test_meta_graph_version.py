"""The three Meta messaging providers must share one live Graph API version."""

import pytest

from bapp_connectors.providers.messaging.instagram.adapter import InstagramMessagingAdapter
from bapp_connectors.providers.messaging.messenger.adapter import MessengerMessagingAdapter
from bapp_connectors.providers.messaging.whatsapp.adapter import WhatsAppMessagingAdapter

ADAPTERS = [WhatsAppMessagingAdapter, MessengerMessagingAdapter, InstagramMessagingAdapter]


@pytest.mark.parametrize("adapter_cls", ADAPTERS)
def test_default_graph_version(adapter_cls):
    adapter = adapter_cls(credentials={})
    assert adapter.client.http.base_url == "https://graph.facebook.com/v26.0/"
    assert adapter.manifest.base_url == "https://graph.facebook.com/v26.0/"
    setting = next(f for f in adapter.manifest.settings.fields if f.name == "api_version")
    assert setting.default == "v26.0"


@pytest.mark.parametrize("adapter_cls", ADAPTERS)
def test_connection_setting_overrides_graph_version(adapter_cls):
    adapter = adapter_cls(credentials={}, config={"api_version": "v24.0"})
    assert adapter.client.http.base_url == "https://graph.facebook.com/v24.0/"
