# Changelog

## 0.57.0

- WhatsApp, Messenger and Instagram messaging now default to Graph API v26.0 (v21.0 expires on 2027-01-21).
  A connection with its own `api_version` setting keeps it.

## 0.56.0

- Added read-only ChatGPT Ads campaign and account reporting, including spend and conversions.
- Added AdsReportingPort for applications that only need access to reports.
- Updated Google Ads search to v26 and Meta Marketing API to v27.0.
- Scoped Facebook Ads reports to the connected ad account and included the requested entity ID.
- Added TikTok advertiser currency lookup, date-range splitting and pagination for daily reports.
