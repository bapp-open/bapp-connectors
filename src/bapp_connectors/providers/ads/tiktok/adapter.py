"""
TikTok Ads adapter — implements AdsPort via the TikTok Business API v1.3.

Manages the normalized campaign → ad group → ad hierarchy (TikTok "adgroup")
and reports performance through the universal AdInsights DTO.

Auth: access token sent as the ``Access-Token`` header on every call, so the
HTTP client itself uses NoAuth.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

from bapp_connectors.core.capabilities import CreativeUploadCapability, OAuthCapability
from bapp_connectors.core.capabilities.oauth import OAuthTokens
from bapp_connectors.core.dto import (
    Ad,
    AdCampaign,
    AdCreative,
    AdEntityStatus,
    AdGroup,
    AdInsights,
    AdInsightsLevel,
    AdMediaAsset,
    AdMediaType,
    ConnectionTestResult,
    PaginatedResult,
    UploadedAdMedia,
)
from bapp_connectors.core.errors import PermanentProviderError, ProviderError, UnsupportedFeatureError, ValidationError
from bapp_connectors.core.http import NoAuth, ResilientHttpClient
from bapp_connectors.core.ports import AdsPort
from bapp_connectors.providers.ads.tiktok.client import TikTokAdsClient
from bapp_connectors.providers.ads.tiktok.errors import check_response
from bapp_connectors.providers.ads.tiktok.manifest import manifest
from bapp_connectors.providers.ads.tiktok.mappers import (
    ad_creative_to_tiktok,
    ad_from_tiktok,
    ad_group_from_tiktok,
    ad_group_to_tiktok_payload,
    ad_to_tiktok_payload,
    campaign_from_tiktok,
    campaign_to_tiktok_payload,
    insights_from_tiktok,
    level_id_dimension,
    status_to_tiktok,
)

DEFAULT_PAGE_SIZE = 20

_TIKTOK_BUSINESS_AUTH_URL = "https://business-api.tiktok.com/portal/auth"

DATA_LEVELS = {
    AdInsightsLevel.ACCOUNT: "AUCTION_ADVERTISER",
    AdInsightsLevel.CAMPAIGN: "AUCTION_CAMPAIGN",
    AdInsightsLevel.AD_GROUP: "AUCTION_ADGROUP",
    AdInsightsLevel.AD: "AUCTION_AD",
}

REPORT_METRICS = [
    "spend",
    "impressions",
    "clicks",
    "ctr",
    "cpc",
    "cpm",
    "reach",
    "frequency",
    "conversion",
    "video_play_actions",
]


class TikTokAdsAdapter(AdsPort, CreativeUploadCapability, OAuthCapability):
    """
    TikTok Business API v1.3 ads adapter.

    Implements AdsPort: campaign/adgroup/ad CRUD + status changes with
    page-number cursor pagination, and the universal insights interface via
    the synchronous integrated report. CreativeUploadCapability uploads
    images/videos to the asset library and prepares inline creatives.
    OAuthCapability drives the TikTok for Business portal authorization —
    the resulting access token is long-term and has no refresh endpoint.
    """

    manifest = manifest

    def __init__(
        self,
        credentials: dict,
        http_client: ResilientHttpClient | None = None,
        config: dict | None = None,
        **kwargs,
    ):
        self.credentials = credentials
        self.config = config or {}
        self.advertiser_id = str(credentials.get("advertiser_id", ""))
        self._app_id = credentials.get("app_id", "")
        self._app_secret = credentials.get("app_secret", "")

        if http_client is None:
            http_client = ResilientHttpClient(
                base_url=manifest.base_url,
                auth=NoAuth(),  # token goes in the Access-Token header per call
                provider_name="tiktok",
            )

        self.client = TikTokAdsClient(
            http_client=http_client,
            access_token=credentials.get("access_token", ""),
            advertiser_id=self.advertiser_id,
        )

    # ── BasePort ──

    def validate_credentials(self) -> bool:
        missing = self.manifest.auth.validate_credentials(self.credentials)
        if missing:
            return False
        # Either a ready-to-use access token, or the developer app
        # credentials needed to obtain one via the OAuth flow.
        has_token = bool(self.credentials.get("access_token"))
        has_oauth_app = bool(self._app_id and self._app_secret)
        return has_token or has_oauth_app

    def test_connection(self) -> ConnectionTestResult:
        try:
            self.client.get_campaigns(page=1, page_size=1)
            return ConnectionTestResult(
                success=True,
                message=f"Connected to TikTok Ads advertiser {self.advertiser_id}",
            )
        except Exception as e:
            return ConnectionTestResult(success=False, message=str(e))

    # ── OAuthCapability ──

    def get_authorize_url(self, redirect_uri: str, state: str = "") -> str:
        # Business API scopes are configured on the developer app, not the URL.
        params = {
            "app_id": self._app_id,
            "state": state,
            "redirect_uri": redirect_uri,
        }
        return f"{_TIKTOK_BUSINESS_AUTH_URL}?{urlencode(params)}"

    def exchange_code_for_token(self, code: str, redirect_uri: str, state: str = "") -> OAuthTokens:
        response = self.client.http.call(
            "POST",
            "oauth2/access_token/",
            json={
                "app_id": self._app_id,
                "secret": self._app_secret,
                "auth_code": code,
            },
        )
        data = check_response(response)
        access_token = data.get("access_token", "")
        return OAuthTokens(
            access_token=access_token,
            extra={
                "credentials": {
                    "access_token": access_token,
                    "app_id": self._app_id,
                    "app_secret": self._app_secret,
                },
                # Handy for picking the advertiser_id credential afterwards.
                "advertiser_ids": data.get("advertiser_ids", []),
                "scope": data.get("scope", []),
            },
        )

    def refresh_token(self, refresh_token: str) -> OAuthTokens:
        raise UnsupportedFeatureError(
            "TikTok Business access tokens are long-term and cannot be refreshed; "
            "re-run the authorization flow to rotate them."
        )

    # ── Pagination ──

    @staticmethod
    def _paginate(data: dict, mapper) -> PaginatedResult:
        """Build a PaginatedResult from a TikTok list envelope.

        The framework cursor is the stringified next page number.
        """
        page_info = data.get("page_info", {}) or {}
        page = int(page_info.get("page", 1))
        total_page = int(page_info.get("total_page", 1))
        has_more = page < total_page
        return PaginatedResult(
            items=[mapper(row) for row in data.get("list", [])],
            cursor=str(page + 1) if has_more else None,
            has_more=has_more,
            total=page_info.get("total_number"),
        )

    @staticmethod
    def _page(cursor: str | None) -> int:
        return int(cursor) if cursor else 1

    # ── Campaigns ──

    def list_campaigns(self, cursor: str | None = None) -> PaginatedResult[AdCampaign]:
        data = self.client.get_campaigns(page=self._page(cursor), page_size=DEFAULT_PAGE_SIZE)
        return self._paginate(data, campaign_from_tiktok)

    def get_campaign(self, campaign_id: str) -> AdCampaign:
        data = self.client.get_campaigns(page=1, page_size=1, campaign_ids=[campaign_id])
        rows = data.get("list", [])
        if not rows:
            raise PermanentProviderError(f"TikTok campaign not found: {campaign_id}")
        return campaign_from_tiktok(rows[0])

    def create_campaign(self, campaign: AdCampaign) -> AdCampaign:
        payload = campaign_to_tiktok_payload(campaign.model_dump(exclude={"provider_meta"}))
        data = self.client.create_campaign(payload)
        return self.get_campaign(str(data.get("campaign_id", "")))

    def update_campaign(self, campaign_id: str, changes: dict) -> AdCampaign:
        payload = campaign_to_tiktok_payload(changes, partial=True)
        payload["campaign_id"] = campaign_id
        self.client.update_campaign(payload)
        return self.get_campaign(campaign_id)

    def set_campaign_status(self, campaign_id: str, status: AdEntityStatus) -> AdCampaign:
        self.client.update_campaign_status([campaign_id], status_to_tiktok(status))
        return self.get_campaign(campaign_id)

    # ── Ad groups ──

    def list_ad_groups(self, campaign_id: str | None = None, cursor: str | None = None) -> PaginatedResult[AdGroup]:
        data = self.client.get_adgroups(page=self._page(cursor), page_size=DEFAULT_PAGE_SIZE, campaign_id=campaign_id)
        return self._paginate(data, ad_group_from_tiktok)

    def get_ad_group(self, ad_group_id: str) -> AdGroup:
        data = self.client.get_adgroups(page=1, page_size=1, adgroup_ids=[ad_group_id])
        rows = data.get("list", [])
        if not rows:
            raise PermanentProviderError(f"TikTok ad group not found: {ad_group_id}")
        return ad_group_from_tiktok(rows[0])

    def create_ad_group(self, ad_group: AdGroup) -> AdGroup:
        payload = ad_group_to_tiktok_payload(ad_group.model_dump(exclude={"provider_meta"}))
        data = self.client.create_adgroup(payload)
        return self.get_ad_group(str(data.get("adgroup_id", "")))

    def update_ad_group(self, ad_group_id: str, changes: dict) -> AdGroup:
        payload = ad_group_to_tiktok_payload(changes, partial=True)
        payload["adgroup_id"] = ad_group_id
        self.client.update_adgroup(payload)
        return self.get_ad_group(ad_group_id)

    def set_ad_group_status(self, ad_group_id: str, status: AdEntityStatus) -> AdGroup:
        self.client.update_adgroup_status([ad_group_id], status_to_tiktok(status))
        return self.get_ad_group(ad_group_id)

    # ── Ads ──

    def list_ads(self, ad_group_id: str | None = None, cursor: str | None = None) -> PaginatedResult[Ad]:
        data = self.client.get_ads(page=self._page(cursor), page_size=DEFAULT_PAGE_SIZE, adgroup_id=ad_group_id)
        return self._paginate(data, ad_from_tiktok)

    def get_ad(self, ad_id: str) -> Ad:
        data = self.client.get_ads(page=1, page_size=1, ad_ids=[ad_id])
        rows = data.get("list", [])
        if not rows:
            raise PermanentProviderError(f"TikTok ad not found: {ad_id}")
        return ad_from_tiktok(rows[0])

    def create_ad(self, ad: Ad) -> Ad:
        payload = ad_to_tiktok_payload(ad.model_dump(exclude={"provider_meta"}))
        data = self.client.create_ad(payload)
        ad_ids = data.get("ad_ids") or ([data["ad_id"]] if data.get("ad_id") else [])
        if not ad_ids:
            raise PermanentProviderError("TikTok ad/create/ returned no ad ID.")
        return self.get_ad(str(ad_ids[0]))

    def update_ad(self, ad_id: str, changes: dict) -> Ad:
        creative = ad_creative_to_tiktok(changes)
        creative["ad_id"] = ad_id
        payload: dict = {"creatives": [creative]}
        if changes.get("ad_group_id"):
            payload["adgroup_id"] = changes["ad_group_id"]
        self.client.update_ad(payload)
        return self.get_ad(ad_id)

    def set_ad_status(self, ad_id: str, status: AdEntityStatus) -> Ad:
        self.client.update_ad_status([ad_id], status_to_tiktok(status))
        return self.get_ad(ad_id)

    # ── Creative upload ──

    def upload_media(self, asset: AdMediaAsset) -> UploadedAdMedia:
        """Upload an image or video to the TikTok Ads asset library.

        Accepts any AdMediaAsset source: ``url`` becomes an UPLOAD_BY_URL JSON
        request, ``content``/``file_path`` become an UPLOAD_BY_FILE multipart
        request with the MD5 signature TikTok requires.
        """
        media_type = AdMediaType(asset.media_type)
        kind = "video" if media_type == AdMediaType.VIDEO else "image"
        upload = self.client.upload_video if media_type == AdMediaType.VIDEO else self.client.upload_image

        if asset.url:
            payload: dict = {"upload_type": "UPLOAD_BY_URL", f"{kind}_url": asset.url}
            if asset.filename:
                payload["file_name"] = asset.filename
            data = upload(payload=payload)
        elif asset.content is not None or asset.file_path:
            content = asset.content if asset.content is not None else Path(asset.file_path).read_bytes()
            filename = asset.filename or (Path(asset.file_path).name if asset.file_path else f"upload.{kind}")
            signature = hashlib.md5(content).hexdigest()
            data = upload(
                files={f"{kind}_file": (filename, content)},
                data={"upload_type": "UPLOAD_BY_FILE", f"{kind}_signature": signature, "file_name": filename},
            )
        else:
            raise ValidationError("TikTok media upload needs a url, file_path, or content on the AdMediaAsset.")

        # Image uploads return a dict; video uploads return a list of dicts.
        # Tolerate both shapes for both media types.
        entry = data[0] if isinstance(data, list) else data
        entry = entry or {}
        media_id = str(entry.get(f"{kind}_id", ""))
        if not media_id:
            raise PermanentProviderError(f"TikTok {kind} upload returned no {kind}_id.")

        url = entry.get("image_url") or entry.get("url") or entry.get("video_cover_url") or ""
        return UploadedAdMedia(id=media_id, media_type=media_type, url=url, extra=entry)

    def create_creative(self, creative: AdCreative, media: UploadedAdMedia | None = None) -> AdCreative:
        """Prepare an inline TikTok creative — no platform call is made.

        TikTok has no standalone creative resource: creatives live inline in
        the ``creatives`` list of ad/create/. This merges the uploaded media
        reference into ``creative.extra`` (video → ``extra["video_id"]``,
        image → appended to ``extra["image_ids"]``) so the returned creative
        can be set as ``Ad.creative`` and fed to :meth:`create_ad`, whose
        payload mapper picks video_id/image_ids up from the creative's extra.
        Without ``media`` the creative is returned unchanged.
        """
        if media is None:
            return creative

        extra = dict(creative.extra)
        if AdMediaType(media.media_type) == AdMediaType.VIDEO:
            extra["video_id"] = media.id
        else:
            extra["image_ids"] = [*extra.get("image_ids", []), media.id]
        return creative.model_copy(update={"extra": extra})

    # ── Universal insights ──

    def get_insights(
        self,
        level: AdInsightsLevel,
        entity_id: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[AdInsights]:
        level = AdInsightsLevel(level)
        until = until or datetime.now(UTC)
        since = since or until - timedelta(days=7)
        id_dimension = level_id_dimension(level)

        if since.date() > until.date():
            raise ValidationError("Invalid TikTok Ads date range.")
        currency = self.client._account_currency()
        params: dict = {
            "report_type": "BASIC",
            "data_level": DATA_LEVELS[level],
            "dimensions": [id_dimension, "stat_time_day"],
            "metrics": REPORT_METRICS,
            "page_size": 1000,
        }
        if entity_id and level != AdInsightsLevel.ACCOUNT:
            params["filtering"] = [
                {"field_name": f"{id_dimension}s", "filter_type": "IN", "filter_value": json.dumps([entity_id])}
            ]

        # Daily buckets let us concatenate disjoint inclusive periods without double counting.
        start = since.date()
        rows = []
        while start <= until.date():
            end = min(start + timedelta(days=29), until.date())
            page = 1
            while True:
                data = self.client.get_report(
                    dict(params, start_date=start.isoformat(), end_date=end.isoformat(), page=page)
                )
                for raw in data["list"]:
                    item = insights_from_tiktok(raw, level)
                    rows.append(item.model_copy(update={"currency": currency}))
                info = data.get("page_info") or {}
                if int(info.get("page", page)) != page:
                    raise ProviderError("Unexpected TikTok Ads report page.")
                if page >= int(info.get("total_page", 1)):
                    break
                if page >= 100 or not data["list"]:
                    raise ProviderError("Incomplete TikTok Ads report.")
                page += 1
            start = end + timedelta(days=1)
        return rows
