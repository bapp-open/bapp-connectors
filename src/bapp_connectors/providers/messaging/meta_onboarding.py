"""
Meta onboarding client — the Graph API calls behind BAPP's own Meta app.

WhatsApp Embedded Signup (code exchange, WABA subscription, phone registration) and Messenger
page subscription. Raw HTTP only: storing tokens and building connections is the caller's job.

Access tokens travel in the `Authorization: Bearer` header, never in a URL. The two
`oauth/access_token` exchanges keep their parameters (code, app secret, short token) in the query
string, the only form Meta documents for them; callers must keep those URLs out of their logs
and error reports. No secret ever reaches the text of a `MetaOnboardingError`, which is safe to
log or show.
"""

from __future__ import annotations

from typing import Any

import requests

from bapp_connectors.core.http import ResilientHttpClient

GRAPH_BASE_URL = "https://graph.facebook.com/{api_version}/"
PHONE_NUMBER_FIELDS = "display_phone_number,verified_name,quality_rating,code_verification_status"
PAGE_FIELDS = "id,name,access_token,tasks"
WABA_PHONE_NUMBER_FIELDS = "id,display_phone_number,verified_name"
# Result pages followed by a listing; a company has a handful of pages / numbers, never thousands.
MAX_RESULT_PAGES = 20

# Request parameters whose values are secrets, scrubbed from every error message.
_SECRET_PARAMS = ("client_secret", "code", "fb_exchange_token")


class MetaOnboardingError(Exception):
    """A Graph API call failed. The message is Meta's own, with every secret removed."""

    def __init__(self, message: str, *, code: int | None = None, subcode: int | None = None):
        super().__init__(message)
        self.code = code
        self.subcode = subcode


class MetaOnboardingClient:
    """Graph API calls that connect a company's WhatsApp number or Facebook pages to the app."""

    def __init__(
        self,
        app_id: str,
        app_secret: str,
        api_version: str = "v26.0",
        http_client: ResilientHttpClient | None = None,
    ):
        self.app_id = app_id
        self._app_secret = app_secret
        self.http = http_client or ResilientHttpClient(
            base_url=GRAPH_BASE_URL.format(api_version=api_version),
            provider_name="meta_onboarding",
            timeout=20,
        )

    # ── OAuth ──

    def exchange_code(self, code: str) -> str:
        """Embedded Signup code → access token. The code lives 5 minutes: exchange it at once."""
        body = self._request(
            "GET",
            "oauth/access_token",
            {"client_id": self.app_id, "client_secret": self._app_secret, "code": code},
        )
        return self._access_token(body)

    def long_lived_user_token(self, token: str) -> str:
        """Short-lived user token → long-lived one (about 60 days)."""
        body = self._request(
            "GET",
            "oauth/access_token",
            {
                "grant_type": "fb_exchange_token",
                "client_id": self.app_id,
                "client_secret": self._app_secret,
                "fb_exchange_token": token,
            },
        )
        return self._access_token(body)

    # ── WhatsApp Business Account ──

    def subscribe_waba(self, waba_id: str, token: str) -> None:
        """Send the WABA's webhooks to this app."""
        self._expect_success(self._request("POST", f"{waba_id}/subscribed_apps", {}, token=token))

    def unsubscribe_waba(self, waba_id: str, token: str) -> None:
        self._expect_success(self._request("DELETE", f"{waba_id}/subscribed_apps", {}, token=token))

    def register_phone(self, phone_number_id: str, token: str, pin: str) -> None:
        """Register the number for Cloud API messaging; `pin` is its two-step verification PIN."""
        body = self._request(
            "POST",
            f"{phone_number_id}/register",
            {},
            token=token,
            json={"messaging_product": "whatsapp", "pin": pin},
            secrets=(pin,),
        )
        self._expect_success(body)

    def get_phone_number(self, phone_number_id: str, token: str) -> dict:
        return self._request("GET", phone_number_id, {"fields": PHONE_NUMBER_FIELDS}, token=token)

    def list_phone_numbers(self, waba_id: str, token: str) -> list[dict]:
        """The WABA's phone numbers (id, display_phone_number, verified_name), across all result pages.

        Embedded Signup for WhatsApp Business app users (coexistence) reports only the WABA id."""
        return self._list(f"{waba_id}/phone_numbers", {"fields": WABA_PHONE_NUMBER_FIELDS}, token)

    # ── Messenger pages ──

    def list_pages(self, user_token: str) -> list[dict]:
        """Every page the user granted, each with its own page token, across all result pages."""
        return self._list("me/accounts", {"fields": PAGE_FIELDS}, user_token)

    def subscribe_page(self, page_id: str, page_token: str, fields: list[str]) -> None:
        """Send the page's webhooks (`fields`, e.g. messages, messaging_postbacks) to this app."""
        params = {"subscribed_fields": ",".join(fields)}
        self._expect_success(self._request("POST", f"{page_id}/subscribed_apps", params, token=page_token))

    def unsubscribe_page(self, page_id: str, page_token: str) -> None:
        self._expect_success(self._request("DELETE", f"{page_id}/subscribed_apps", {}, token=page_token))

    # ── Internals ──

    def _list(self, path: str, params: dict[str, Any], token: str) -> list[dict]:
        """A Graph listing, following the `after` cursor for at most `MAX_RESULT_PAGES` result pages."""
        items: list[dict] = []
        params = dict(params)
        for _ in range(MAX_RESULT_PAGES):
            body = self._request("GET", path, dict(params), token=token)
            items.extend(body.get("data") or [])
            paging = body.get("paging") or {}
            after = (paging.get("cursors") or {}).get("after")
            if not paging.get("next") or not after:
                break
            params["after"] = after
        return items

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any],
        token: str | None = None,
        json: dict | None = None,
        secrets: tuple[str, ...] = (),
    ) -> dict:
        """One Graph call; `token` goes in the Authorization header. Any failure becomes a
        `MetaOnboardingError` without secrets."""
        hidden = [self._app_secret, token or "", *secrets, *(str(params[k]) for k in _SECRET_PARAMS if params.get(k))]
        kwargs: dict[str, Any] = {"params": params}
        if token:
            kwargs["headers"] = {"Authorization": f"Bearer {token}"}
        if json is not None:
            kwargs["json"] = json
        try:
            response = self.http.call(method, path, direct_response=True, **kwargs)
        except requests.RequestException as exc:
            # requests puts the full URL, query string included, in its messages: drop it.
            raise MetaOnboardingError(f"Graph API unreachable ({type(exc).__name__})") from None

        try:
            body = response.json()
        except ValueError:
            body = None

        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            error = body["error"]
            message = _scrub(str(error.get("message") or "Graph API error"), hidden)
            raise MetaOnboardingError(message, code=_int(error.get("code")), subcode=_int(error.get("error_subcode")))
        if not response.ok:
            raise MetaOnboardingError(f"Graph API HTTP {response.status_code}")
        return body if isinstance(body, dict) else {}

    @staticmethod
    def _access_token(body: dict) -> str:
        token = body.get("access_token")
        if not token:
            raise MetaOnboardingError("Graph API answered without an access token")
        return token

    @staticmethod
    def _expect_success(body: dict) -> None:
        if body.get("success") is False:
            raise MetaOnboardingError("Graph API answered success=false")


def _scrub(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
