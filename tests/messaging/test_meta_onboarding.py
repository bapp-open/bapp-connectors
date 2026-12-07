"""
Meta onboarding client — unit tests, no network.

The HTTP layer is a mock whose `call` answers with real `requests.Response` objects, so the
client's own parsing of Graph answers and errors runs as in production.
"""

from __future__ import annotations

import json
from unittest import mock

import pytest
import requests

from bapp_connectors.providers.messaging.meta_onboarding import (
    MAX_RESULT_PAGES,
    MetaOnboardingClient,
    MetaOnboardingError,
)

APP_ID = "712878213893595"
APP_SECRET = "app-secret-value"
TOKEN = "EAAG-business-token"


def _response(body, status: int = 200) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    response.headers["Content-Type"] = "application/json"
    return response


BEARER = {"Authorization": f"Bearer {TOKEN}"}


def _assert_no_token_in_url(call, token: str = TOKEN) -> None:
    """The token travels only in the Authorization header, never as a query parameter."""
    assert "access_token" not in call.kwargs.get("params", {})
    assert token not in str(call.args) and token not in str(call.kwargs.get("params"))


def _client(*answers) -> MetaOnboardingClient:
    http = mock.Mock()
    http.call.side_effect = list(answers)
    return MetaOnboardingClient(APP_ID, APP_SECRET, http_client=http)


def test_default_http_client_targets_graph_version():
    client = MetaOnboardingClient(APP_ID, APP_SECRET)
    assert client.http.base_url == "https://graph.facebook.com/v26.0/"
    assert MetaOnboardingClient(APP_ID, APP_SECRET, api_version="v22.0").http.base_url == (
        "https://graph.facebook.com/v22.0/"
    )


def test_exchange_code_sends_app_credentials():
    client = _client(_response({"access_token": TOKEN, "token_type": "bearer"}))
    assert client.exchange_code("ES-CODE") == TOKEN
    call = client.http.call.call_args
    # Meta documents only GET with query parameters for this exchange; no bearer token here.
    assert call.args == ("GET", "oauth/access_token")
    assert call.kwargs["params"] == {"client_id": APP_ID, "client_secret": APP_SECRET, "code": "ES-CODE"}
    assert "headers" not in call.kwargs


def test_long_lived_user_token_uses_fb_exchange_token():
    client = _client(_response({"access_token": "LONG", "token_type": "bearer", "expires_in": 5183944}))
    assert client.long_lived_user_token("SHORT") == "LONG"
    params = client.http.call.call_args.kwargs["params"]
    assert params == {
        "grant_type": "fb_exchange_token",
        "client_id": APP_ID,
        "client_secret": APP_SECRET,
        "fb_exchange_token": "SHORT",
    }


def test_exchange_without_access_token_raises():
    client = _client(_response({"token_type": "bearer"}))
    with pytest.raises(MetaOnboardingError):
        client.exchange_code("ES-CODE")


def test_subscribe_and_unsubscribe_waba():
    client = _client(_response({"success": True}), _response({"success": True}))
    client.subscribe_waba("WABA1", TOKEN)
    client.unsubscribe_waba("WABA1", TOKEN)
    subscribe, unsubscribe = client.http.call.call_args_list
    assert subscribe.args == ("POST", "WABA1/subscribed_apps")
    assert subscribe.kwargs["headers"] == BEARER
    assert unsubscribe.args == ("DELETE", "WABA1/subscribed_apps")
    assert unsubscribe.kwargs["headers"] == BEARER
    _assert_no_token_in_url(subscribe)
    _assert_no_token_in_url(unsubscribe)


def test_success_false_raises():
    client = _client(_response({"success": False}))
    with pytest.raises(MetaOnboardingError):
        client.subscribe_waba("WABA1", TOKEN)


def test_register_phone_payload():
    client = _client(_response({"success": True}))
    client.register_phone("PHONE1", TOKEN, "123456")
    call = client.http.call.call_args
    assert call.args == ("POST", "PHONE1/register")
    assert call.kwargs["json"] == {"messaging_product": "whatsapp", "pin": "123456"}
    assert call.kwargs["headers"] == BEARER
    assert "123456" not in str(call.kwargs["params"])
    _assert_no_token_in_url(call)


def test_get_phone_number_fields():
    number = {"id": "PHONE1", "display_phone_number": "+40 721 000 000", "verified_name": "Firma"}
    client = _client(_response(number))
    assert client.get_phone_number("PHONE1", TOKEN) == number
    call = client.http.call.call_args
    assert call.args == ("GET", "PHONE1")
    assert call.kwargs["params"] == {
        "fields": "display_phone_number,verified_name,quality_rating,code_verification_status",
    }
    assert call.kwargs["headers"] == BEARER


def test_list_pages_follows_paging():
    client = _client(
        _response(
            {
                "data": [{"id": "P1", "name": "Unu"}, {"id": "P2", "name": "Doi"}],
                "paging": {"cursors": {"before": "B", "after": "CUR"}, "next": "https://graph.facebook.com/next"},
            }
        ),
        _response({"data": [{"id": "P3", "name": "Trei"}], "paging": {"cursors": {"before": "C", "after": "END"}}}),
    )
    pages = client.list_pages(TOKEN)
    assert [p["id"] for p in pages] == ["P1", "P2", "P3"]
    first, second = client.http.call.call_args_list
    assert first.args == ("GET", "me/accounts")
    assert first.kwargs["params"]["fields"] == "id,name,access_token,tasks"
    assert first.kwargs["headers"] == BEARER
    assert "after" not in first.kwargs["params"]
    assert second.kwargs["params"]["after"] == "CUR"
    assert second.kwargs["headers"] == BEARER
    _assert_no_token_in_url(first)
    _assert_no_token_in_url(second)


def test_list_phone_numbers_follows_paging():
    client = _client(
        _response(
            {
                "data": [{"id": "PN1", "display_phone_number": "+40 721 000 111", "verified_name": "Firma"}],
                "paging": {"cursors": {"after": "CUR"}, "next": "https://graph.facebook.com/next"},
            }
        ),
        _response({"data": [{"id": "PN2", "display_phone_number": "+40 721 000 222"}], "paging": {"cursors": {}}}),
    )
    numbers = client.list_phone_numbers("WABA1", TOKEN)
    assert [n["id"] for n in numbers] == ["PN1", "PN2"]
    first, second = client.http.call.call_args_list
    assert first.args == ("GET", "WABA1/phone_numbers")
    assert first.kwargs["params"] == {"fields": "id,display_phone_number,verified_name"}
    assert first.kwargs["headers"] == BEARER
    assert second.kwargs["params"]["after"] == "CUR"
    _assert_no_token_in_url(second)


def test_listing_stops_after_page_cap():
    endless = {
        "data": [{"id": "PN"}],
        "paging": {"cursors": {"after": "CUR"}, "next": "https://graph.facebook.com/next"},
    }
    client = _client(*[_response(endless) for _ in range(MAX_RESULT_PAGES + 5)])
    assert len(client.list_phone_numbers("WABA1", TOKEN)) == MAX_RESULT_PAGES
    assert client.http.call.call_count == MAX_RESULT_PAGES


def test_subscribe_and_unsubscribe_page():
    client = _client(_response({"success": True}), _response({"success": True}))
    client.subscribe_page("PAGE1", "PAGE-TOKEN", ["messages", "messaging_postbacks"])
    client.unsubscribe_page("PAGE1", "PAGE-TOKEN")
    subscribe, unsubscribe = client.http.call.call_args_list
    assert subscribe.args == ("POST", "PAGE1/subscribed_apps")
    assert subscribe.kwargs["params"] == {"subscribed_fields": "messages,messaging_postbacks"}
    assert subscribe.kwargs["headers"] == {"Authorization": "Bearer PAGE-TOKEN"}
    assert unsubscribe.args == ("DELETE", "PAGE1/subscribed_apps")
    assert unsubscribe.kwargs["params"] == {}
    assert unsubscribe.kwargs["headers"] == {"Authorization": "Bearer PAGE-TOKEN"}
    _assert_no_token_in_url(subscribe, "PAGE-TOKEN")
    _assert_no_token_in_url(unsubscribe, "PAGE-TOKEN")


def test_graph_error_raises_without_token():
    error = {
        "error": {
            "code": 100,
            "error_subcode": 2655093,
            "type": "OAuthException",
            # Meta does not normally echo the token; this one does, to prove it is scrubbed.
            "message": f"Invalid parameter for token {TOKEN}",
            "fbtrace_id": "AbC",
        }
    }
    client = _client(_response(error, status=400))
    with pytest.raises(MetaOnboardingError) as caught:
        client.register_phone("PHONE1", TOKEN, "123456")
    exc = caught.value
    assert exc.code == 100
    assert exc.subcode == 2655093
    assert "Invalid parameter" in str(exc)
    assert TOKEN not in str(exc)
    assert "123456" not in str(exc)


def test_exchange_error_hides_code_and_secret():
    error = {"error": {"code": 100, "message": f"Bad code ES-CODE for secret {APP_SECRET}"}}
    client = _client(_response(error, status=400))
    with pytest.raises(MetaOnboardingError) as caught:
        client.exchange_code("ES-CODE")
    assert "ES-CODE" not in str(caught.value)
    assert APP_SECRET not in str(caught.value)
    assert caught.value.subcode is None


def test_http_error_without_graph_body():
    client = _client(_response("<html>bad gateway</html>", status=502))
    with pytest.raises(MetaOnboardingError) as caught:
        client.subscribe_waba("WABA1", TOKEN)
    assert caught.value.code is None
    assert "502" in str(caught.value)


def test_network_error_does_not_leak_url_secrets():
    leaky = requests.ConnectionError(
        f"Max retries exceeded with url: /v26.0/oauth/access_token?client_secret={APP_SECRET}&code=ES-CODE"
    )
    client = _client(leaky)
    with pytest.raises(MetaOnboardingError) as caught:
        client.exchange_code("ES-CODE")
    exc = caught.value
    assert APP_SECRET not in str(exc) and "ES-CODE" not in str(exc)
    assert exc.__cause__ is None
    assert exc.__suppress_context__ is True
