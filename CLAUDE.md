# Claude Code Context — bapp-connectors

This file provides context for Claude Code when working in this repository.

## Architecture

Ports-and-adapters integration framework. Zero Django dependencies in the core package.

### Provider Families (18)

| Family | Port | Providers |
|--------|------|-----------|
| shop | `ShopPort` | CEL.ro, eMAG, Gomag, Okazii, PrestaShop, Temu, Trendyol, Vendigo, WooCommerce |
| courier | `CourierPort` | Colete Online, GLS, Sameday |
| payment | `PaymentPort` | Netopia, Stripe |
| messaging | `MessagingPort` | GoIP, RoboSMS, Telegram, WhatsApp |
| email | `EmailPort` | SMTP, Gmail, Mailchimp Transactional, Amazon SES |
| storage | `StoragePort` | Dropbox, FTP, SFTP, S3, WebDAV |
| llm | `LLMPort` | OpenAI, Anthropic, Ollama, Gemini |
| feed | `FeedPort` | Google Merchant, Facebook Commerce, Compari.ro |
| social | `SocialPort` | TikTok, YouTube Shorts, Facebook Page, Instagram, Threads, LinkedIn Page, Pinterest |
| ads | `AdsPort` | Facebook Ads, TikTok Ads, Google Ads, Microsoft Ads, LinkedIn Ads, Pinterest Ads |
| network | `NetworkPort` | pfSense |
| hosting | `HostingPort` | cPanel |
| dns | `DnsPort` | cPanel (through its hosting connection) |
| appstore | `AppStorePort` (sales, refunds, reviews, stats) | Apple App Store, Google Play, Steam |
| erp | `ErpPort` (capabilities, print a file, send SMS; also `MessagingPort`) | BAPP |
| devops | `DevOpsPort` (+ `IssueManagementCapability`) | GitLab |
| monitoring | `MonitoringPort` (+ `IssueTriageCapability`, `ProjectProvisioningCapability`) | Sentry |
| accounting | `AccountingPort` (import XML, stock, balances, trial balance, article) | SAGA Web |

### Provider File Structure (7 files each)

```
providers/{family}/{provider}/
├── manifest.py    # ProviderManifest: auth, settings, capabilities, rate limits
├── client.py      # Raw HTTP calls only (uses ResilientHttpClient)
├── adapter.py     # Implements port interface + capabilities
├── mappers.py     # Converts between provider API ↔ framework DTOs
├── models.py      # Pydantic models for raw API payloads (NOT DTOs)
├── errors.py      # Maps provider errors to framework error hierarchy
└── __init__.py    # Auto-registers with global registry
```

### Key Patterns

- **Adapter __init__ signature:** `(credentials: dict, http_client=None, config=None, **kwargs)`
- **Settings flow:** `ProviderManifest.settings` → `Connection.config` JSONField → `registry.create_adapter(config=)` → adapter
- **StoragePort mirrors Django's Storage API:** save, open, delete, exists, listdir, size
- **MessagingPort.reply():** Concrete method that builds OutboundMessage with reply_to from InboundMessage
- **LLM platform-key fallback:** `api_key` credential is `required=False`, adapter checks `credentials.api_key` OR `config.platform_api_key`
- **Conditional registration:** SFTP, S3, and MobilPay providers only register if paramiko/boto3/pyOpenSSL are installed
- **Universal social stats:** `SocialPostStats`/`SocialAccountStats` fields are `None` when a platform doesn't expose a metric (never 0); platform-specific metrics go in `extra`
- **An adapter may implement several ports:** the manifest's `capabilities` list holds ports and
  capabilities alike, and the registry only checks `issubclass`. cPanel is filed under `hosting`
  but also satisfies `DnsPort`, so `registry.list_providers(capability=DnsPort)` finds it.
  Family says what a provider *is*; ports say what it *can do*.
- **Report-file providers (appstore):** data arrives as daily/monthly files; `core/reports.py` helpers; `PaginatedResult.cursor` = next period; one page = one file.
- **Universal ads insights:** `AdsPort.get_insights(level, ...)` returns normalized `AdInsights` on the campaign → ad group → ad hierarchy (Meta "ad set" = TikTok "adgroup" = Google "ad group"); status changes go through `set_*_status`
- **Rotating credentials:** a manifest with `auth.rotating_credentials=True` gets `on_credentials_update(patch)` from `ConnectionService.get_adapter`; the adapter must call it on every response that rotates a key, including errors.

### Optional Capabilities

EmbeddingCapability, TranscriptionCapability, StreamingCapability, ImageGenerationCapability, BulkUpdateCapability, BulkImportCapability, WebhookCapability, OAuthCapability, InvoiceAttachmentCapability, ProductFeedCapability, FeedUploadCapability, CreativeUploadCapability (ads: media upload + creative creation), SocialPublishCapability (social: post publishing with async status polling), DnsAllowlistCapability (network: per-segment DNS allowlist, e.g. an Unbound view on pfSense), IssueManagementCapability (devops: create/update/close/reopen/comment issues), IssueTriageCapability (monitoring: resolve/unresolve/ignore/assign issues), ProjectProvisioningCapability (monitoring: list teams, create projects, list client keys / DSN), FulfillmentCapability (shop: confirm own-courier shipment or buy a marketplace label; Temu), OrderAmountCapability (shop: order money fetched separately from the order; Temu), CustomerDetailsCapability (shop: decrypted buyer on demand; Temu), LiveMailboxCapability (email: browse, read and change a mailbox over one IMAP session; smtp)

## Testing

### Unit tests (always run)

```bash
uv run --extra dev pytest tests/ -v
```

Integration tests are auto-skipped via `addopts = "-m 'not integration'"` in pyproject.toml.

### Integration tests (local Docker)

```bash
docker compose -f docker-compose.test.yml up -d
python scripts/setup_woocommerce.py  # one-time WooCommerce setup
uv run --extra dev --extra sftp --extra s3 pytest tests/ -v -m integration
docker compose -f docker-compose.test.yml down -v
```

### Test structure convention

```
tests/{family}/{provider}/test_integration.py
```

Each family has a `contract.py` with reusable tests that every provider must pass.

### Docker test services

| Service | Local port | Credentials |
|---------|-----------|-------------|
| MinIO (S3) | 19000 | minioadmin / minioadmin |
| FTP | 2121 | testuser / testpass |
| SFTP | 2222 | testuser / testpass |
| WebDAV | 8080 | testuser / testpass |
| WooCommerce | 8888 | ck_testkey123456789 / cs_testsecret123456789 |

## Build & CI

- **Build:** `uv` with hatchling backend
- **Extras:** `dev`, `sftp` (paramiko), `s3` (boto3), `mobilpay` (pyOpenSSL + cryptography), `oauth` (oauthlib)
- **CI:** GitLab — unit tests + ruff on every push, publish on tags
- **Pre-commit hook:** Auto-updates README.md providers table via `scripts/update_readme.py`

## Django Integration

Separate package at `packages/django/` (`django-bapp-connectors`). Provides abstract models (Connection, SyncState, ExecutionLog, WebhookEvent), services, Celery tasks, circuit breaker. Fully family-agnostic — no modifications needed for new families.

## Docs

- `docs/PROVIDER_GUIDE.md` — How to add a new provider
- `docs/DJANGO_INTEGRATION.md` — How to use the Django package
- `docs/connecting/` — Credential setup guides for social and ads providers
