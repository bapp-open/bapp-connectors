"""OpenAI Ads wire fields used by the reporting adapter."""

from decimal import Decimal

from pydantic import BaseModel, Field


class Account(BaseModel):
    id: str = Field(min_length=1)
    currency_code: str = Field(pattern=r"^[A-Z]{3}$")
    timezone: str = Field(min_length=1)


class Campaign(BaseModel):
    id: str = Field(min_length=1)
    name: str
    status: str = ""


class Insights(BaseModel):
    campaign_id: str | None = None
    impressions: int | None = Field(default=None, ge=0)
    clicks: int | None = Field(default=None, ge=0)
    spend: Decimal | None = Field(default=None, ge=0)
    spend_micros: int | None = Field(default=None, ge=0)
    conversions: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    order_created_attributed_sales: Decimal | None = None


class Page(BaseModel):
    data: list[dict]
    has_more: bool = False
    last_id: str | None = None
    coverage: dict | None = None
