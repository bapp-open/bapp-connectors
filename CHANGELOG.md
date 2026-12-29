# Changelog

## 0.60.0

- SMTP Email can browse a mailbox live over IMAP, without keeping a copy (`open_mailbox()`): folders, paged list, search,
  conversations, full message with inline pictures, attachments, read flag and move. Every row carries the `uidvalidity`
  of its folder; sent back with the UID, it stops an old UID from reaching another message.
- SMTP Email sends to several `To` addresses (`extra["to"]`), can put a copy in the Sent folder (`extra["sent_copy"]`) and
  reports the exact outcome (`extra["outcome"]`: `sent`, `partial`, `failed`, `unknown`). Without these keys nothing changes.

## 0.59.0

- Gomag order contacts keep the two parts of the name in `Contact.extra` (`first_name`, `last_name`); `name` is unchanged.

## 0.58.0

- Gomag orders follow the live API: nested billing/shipping addresses, currency, payment type and paid flag, delivery cost
  (`extra["shipping_lines"]`), discounts (`extra["discount_lines"]`), order times and a link to the shop admin.
  **`OrderItem.unit_price` is now net** (it was the VAT-included price); the gross line total is in `extra["subtotal"]`.
- Gomag `get_orders(since=)` asks only for changed orders; the new `order_status_ids` setting limits it to chosen statuses.
- Gomag `shop_site` is marked as the connection's endpoint. The agent filter `status`, which Gomag ignores, became `statusIds`.

## 0.57.0

- WhatsApp, Messenger and Instagram messaging now default to Graph API v26.0 (v21.0 expires on 2027-01-21).
  A connection with its own `api_version` setting keeps it.

## 0.56.0

- Added read-only ChatGPT Ads campaign and account reporting, including spend and conversions.
- Added AdsReportingPort for applications that only need access to reports.
- Updated Google Ads search to v26 and Meta Marketing API to v27.0.
- Scoped Facebook Ads reports to the connected ad account and included the requested entity ID.
- Added TikTok advertiser currency lookup, date-range splitting and pagination for daily reports.
