"""
Gomag provider manifest — declares capabilities, auth, rate limits, and webhook config.
"""

from bapp_connectors.core.capabilities import (
    AttributeManagementCapability,
    BulkUpdateCapability,
    CategoryManagementCapability,
    OrderLookupCapability,
    OrderStatusCatalogCapability,
    ProductCreationCapability,
    ProductFullUpdateCapability,
    ShippingCapability,
)
from bapp_connectors.core.manifest import (
    AuthConfig,
    CredentialField,
    ProviderManifest,
    RateLimitConfig,
    RetryConfig,
    SettingsConfig,
    SettingsField,
    WebhookConfig,
)
from bapp_connectors.core.ports import ShopPort
from bapp_connectors.core.types import AuthStrategy, BackoffStrategy, FieldType, ProviderFamily

manifest = ProviderManifest(
    name="gomag",
    family=ProviderFamily.SHOP,
    allow_multiple=True,
    display_name="Gomag",
    description="Gomag e-commerce platform integration for orders, products, and inventory management.",
    base_url="https://api.gomag.ro/api/v1/",
    auth=AuthConfig(
        strategy=AuthStrategy.CUSTOM,
        required_fields=[
            CredentialField(name="token", label="API Key", sensitive=True),
            CredentialField(name="shop_site", label="Shop Domain", sensitive=False, help_text="e.g. myshop.gomag.ro",
                            role="endpoint"),
        ],
    ),
    settings=SettingsConfig(
        fields=[
            SettingsField(name="order_status_ids", label="Statusuri Gomag din care se preiau comenzile", field_type=FieldType.STR,
                          default="", required=False,
                          help_text="ID-urile statusurilor, separate prin virgulă (ex. 33). Gol = toate comenzile."),
        ]
    ),
    capabilities=[
        ShopPort,
        ProductCreationCapability,
        ProductFullUpdateCapability,
        BulkUpdateCapability,
        CategoryManagementCapability,
        AttributeManagementCapability,
        ShippingCapability,
        OrderLookupCapability,
        OrderStatusCatalogCapability,
    ],
    rate_limit=RateLimitConfig(
        requests_per_second=1,
        burst=2,
    ),
    retry=RetryConfig(
        max_retries=3,
        backoff=BackoffStrategy.EXPONENTIAL,
        retryable_status_codes=[428, 429, 500, 502, 503, 504],
        non_retryable_status_codes=[400, 401, 403, 404],
    ),
    webhooks=WebhookConfig(
        supported=False,
    ),
)
