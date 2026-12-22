# Connecting ChatGPT Ads

1. Obtain an OpenAI Ads API key for the ad account you intend to report on. Use the narrowest available reporting permissions.
2. Select **Ads → ChatGPT Ads** and store the key in the sensitive `token` field. Create a separate connection for each account.
3. Test the connection. The adapter checks the account, currency and timezone through [Get Ad Account](https://developers.openai.com/ads/reference/resources/ad_account/methods/get_ad_account).
4. Select a campaign from `list_campaigns()`. Pass its ID to `get_insights(AdInsightsLevel.CAMPAIGN, entity_id=...)`. To report across campaigns, omit the ID. Use `AdInsightsLevel.ACCOUNT` for one account total.

The adapter uses the shared HTTP client and Bearer authentication. All requests are GET requests. It has no operations to create ads, change budgets or upload conversions. Access to the Ads API and an account-specific key are required separately from an LLM connection.

The reporting period uses inclusive dates in the account's timezone. Omit both dates for the provider default. Reports return spend in the account currency, impressions, clicks, conversions and attributed sales where supplied. Partial pages or gaps in retention raise an error. Conversion totals may change as reporting settles. See [OpenAI Ads reporting](https://developers.openai.com/ads/reporting).
