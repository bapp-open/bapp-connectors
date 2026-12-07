"""
WhatsApp <-> DTO mappers.

Converts between raw WhatsApp Cloud API payloads and normalized framework DTOs.
"""

from __future__ import annotations

from datetime import UTC, datetime

from bapp_connectors.core.dto import (
    DeliveryReport,
    DeliveryStatus,
    InboundMessage,
    MessageAttachment,
    MessageChannel,
    MessageContact,
    MessageLocation,
    OutboundMessage,
    ProviderMeta,
    WebhookEvent,
    WebhookEventType,
)


def _extract_message_id(response: dict) -> str:
    """Extract the WhatsApp message ID (wamid) from an API response."""
    messages = response.get("messages", [])
    if messages and isinstance(messages[0], dict):
        return messages[0].get("id", "")
    return ""


def delivery_report_from_whatsapp(response: dict, original_message_id: str = "") -> DeliveryReport:
    """Map a WhatsApp send response to a DeliveryReport DTO."""
    wa_message_id = _extract_message_id(response)
    return DeliveryReport(
        message_id=wa_message_id or original_message_id,
        status=DeliveryStatus.SENT,
        extra={
            "wa_message_id": wa_message_id,
            "contacts": response.get("contacts", []),
        },
    )


def build_text_payload(message: OutboundMessage) -> dict:
    """Build a WhatsApp text message payload from an OutboundMessage DTO."""
    return {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": message.to,
        "type": "text",
        "text": {
            "preview_url": message.extra.get("preview_url", True) if message.extra else True,
            "body": message.body,
        },
    }


def build_template_payload(message: OutboundMessage) -> dict:
    """Build a WhatsApp template message payload from an OutboundMessage DTO."""
    payload: dict = {
        "messaging_product": "whatsapp",
        "to": message.to,
        "type": "template",
        "template": {
            "name": message.template_id,
            "language": {"code": message.extra.get("language", "en_US") if message.extra else "en_US"},
        },
    }
    if message.template_vars:
        components = message.template_vars.get("components", [])
        if components:
            payload["template"]["components"] = components
    return payload


def build_media_payload(message: OutboundMessage) -> dict | None:
    """Build a WhatsApp media message payload from an OutboundMessage DTO.

    Supports image, document, video, audio via message.extra:
      - extra.media_type: "image" | "document" | "video" | "audio"
      - extra.media_url or extra.media_id: the media source
      - extra.caption, extra.filename: optional
    """
    if not message.extra:
        return None

    media_type = message.extra.get("media_type")
    if media_type not in ("image", "document", "video", "audio", "sticker"):
        return None

    media_data: dict = {}
    if media_id := message.extra.get("media_id"):
        media_data["id"] = media_id
    elif media_url := message.extra.get("media_url"):
        media_data["link"] = media_url
    else:
        return None

    if caption := message.extra.get("caption"):
        media_data["caption"] = caption
    if filename := message.extra.get("filename"):
        media_data["filename"] = filename

    return {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": message.to,
        "type": media_type,
        media_type: media_data,
    }


def _apply_reply_context(payload: dict, reply_to: str) -> dict:
    """Add WhatsApp context (reply threading) to a payload if reply_to is set."""
    if reply_to:
        payload["context"] = {"message_id": reply_to}
    return payload


def build_location_payload(message: OutboundMessage) -> dict | None:
    """Build a WhatsApp location message payload from extra.location."""
    if not message.extra:
        return None
    loc = message.extra.get("location")
    if not loc:
        return None
    return {
        "messaging_product": "whatsapp",
        "to": message.to,
        "type": "location",
        "location": {
            "latitude": str(loc["latitude"]),
            "longitude": str(loc["longitude"]),
            "name": loc.get("name", ""),
            "address": loc.get("address", ""),
        },
    }


def build_contact_payload(message: OutboundMessage) -> dict | None:
    """Build a WhatsApp contacts message payload from extra.contact."""
    if not message.extra:
        return None
    contact = message.extra.get("contact")
    if not contact:
        return None

    name = contact.get("name", "")
    # Split name for WhatsApp's structured name format
    parts = name.split(" ", 1)
    first = parts[0]
    last = parts[1] if len(parts) > 1 else ""

    wa_contact: dict = {
        "name": {"formatted_name": name, "first_name": first, "last_name": last},
    }
    if phone := contact.get("phone"):
        wa_contact["phones"] = [{"phone": phone, "type": "CELL"}]
    if email := contact.get("email"):
        wa_contact["emails"] = [{"email": email, "type": "WORK"}]

    return {
        "messaging_product": "whatsapp",
        "to": message.to,
        "type": "contacts",
        "contacts": [wa_contact],
    }


def build_payload(message: OutboundMessage) -> dict:
    """Build the appropriate WhatsApp payload based on the message content."""
    # Template message
    if message.template_id:
        payload = build_template_payload(message)
    # Media message
    elif message.extra and message.extra.get("media_type"):
        payload = build_media_payload(message)
        if payload is None:
            payload = build_text_payload(message)
    # Location message
    elif message.extra and message.extra.get("location"):
        payload = build_location_payload(message)
        if payload is None:
            payload = build_text_payload(message)
    # Contact message
    elif message.extra and message.extra.get("contact"):
        payload = build_contact_payload(message)
        if payload is None:
            payload = build_text_payload(message)
    # Default: text message
    else:
        payload = build_text_payload(message)

    return _apply_reply_context(payload, message.reply_to)


# ── Webhook / Inbound mappers ──

WHATSAPP_STATUS_MAP: dict[str, WebhookEventType] = {
    "sent": WebhookEventType.MESSAGE_DELIVERED,
    "delivered": WebhookEventType.MESSAGE_DELIVERED,
    "read": WebhookEventType.MESSAGE_DELIVERED,
    "failed": WebhookEventType.MESSAGE_FAILED,
}


def _detect_message_type(msg: dict) -> str:
    """Detect the WhatsApp message type."""
    return msg.get("type", "unknown")


def inbound_message_from_whatsapp(msg: dict, wa_contacts: list[dict] | None = None) -> InboundMessage:
    """Parse a single WhatsApp webhook message into an InboundMessage DTO."""
    sender = msg.get("from", "")
    body = ""
    msg_type = msg.get("type", "text")

    if msg_type == "text":
        body = msg.get("text", {}).get("body", "")
    elif msg_type in ("image", "video", "audio", "document", "sticker"):
        body = msg.get(msg_type, {}).get("caption", "")

    timestamp = None
    if ts := msg.get("timestamp"):
        try:
            timestamp = datetime.fromtimestamp(int(ts), tz=UTC)
        except (ValueError, OSError):
            pass

    # Enrich sender name from contacts list
    sender_name = ""
    if wa_contacts:
        for c in wa_contacts:
            if c.get("wa_id") == sender:
                sender_name = c.get("profile", {}).get("name", "")
                break

    # Build normalized attachments, location, contacts
    attachments = []
    location = None
    contacts = []

    if msg_type in ("image", "video", "audio", "document", "sticker", "voice"):
        media = msg.get(msg_type, {})
        if media:
            attachments.append(MessageAttachment(
                type=msg_type,
                media_id=media.get("id", ""),
                mime_type=media.get("mime_type", ""),
                filename=media.get("filename", ""),
                caption=media.get("caption", ""),
                file_size=media.get("file_size"),
            ))
    elif msg_type == "location":
        loc = msg.get("location", {})
        location = MessageLocation(
            latitude=loc.get("latitude", 0.0),
            longitude=loc.get("longitude", 0.0),
            name=loc.get("name", ""),
            address=loc.get("address", ""),
        )
    elif msg_type == "contacts":
        for wa_contact in msg.get("contacts", []):
            name_obj = wa_contact.get("name", {})
            phones = wa_contact.get("phones", [])
            contacts.append(MessageContact(
                name=name_obj.get("formatted_name", ""),
                phone=phones[0].get("phone", "") if phones else "",
                extra=wa_contact,
            ))

    return InboundMessage(
        message_id=msg.get("id", ""),
        channel=MessageChannel.OTHER,
        sender=sender,
        sender_name=sender_name,
        body=body,
        received_at=timestamp,
        attachments=attachments,
        location=location,
        contacts=contacts,
        extra={
            "message_type": msg_type,
            "context": msg.get("context", {}),
            "raw_message": msg,
        },
        provider_meta=ProviderMeta(
            provider="whatsapp",
            raw_id=msg.get("id", ""),
            raw_payload=msg,
            fetched_at=datetime.now(UTC),
        ),
    )


def _echo_from_whatsapp(echo: dict) -> InboundMessage:
    """Parse a coexistence echo (a message the business sent from the phone app).

    `sender` is the business number; the customer it went to is in `extra['to']`.
    """
    message = inbound_message_from_whatsapp(echo)
    return message.model_copy(update={"extra": {**message.extra, "to": echo.get("to", "")}})


def _append_unique(items: list[str], item: str) -> None:
    if item and item not in items:
        items.append(item)


def webhook_event_from_whatsapp(data: dict) -> WebhookEvent:
    """Parse a Meta webhook payload into a normalized WebhookEvent.

    Meta wraps everything in: { object, entry: [{ id, changes: [{ value, field }] }] }
    and may batch several entries (WABAs) and changes in one delivery, so every
    change is read, by `field`:
      - `messages`: customer messages (`inbound_messages`) and delivery `statuses`
      - `smb_message_echoes`: messages the business sent from the phone app (`outbound_echoes`)
      - `account_update`: raw account notices (`account_updates`)
    `payload` stays the first change's value.
    """
    first_value: dict | None = None
    first_metadata: dict = {}
    inbound: list[InboundMessage] = []
    contacts: list[dict] = []
    statuses: list[dict] = []
    echoes: list[InboundMessage] = []
    account_updates: list[dict] = []
    phone_number_ids: list[str] = []
    waba_ids: list[str] = []

    for entry in data.get("entry") or []:
        _append_unique(waba_ids, str(entry.get("id") or ""))
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            metadata = value.get("metadata") or {}
            if first_value is None:
                first_value = value
                first_metadata = metadata
            _append_unique(phone_number_ids, str(metadata.get("phone_number_id") or ""))

            field = change.get("field") or "messages"
            if field == "messages":
                value_contacts = value.get("contacts", [])
                contacts.extend(value_contacts)
                inbound.extend(inbound_message_from_whatsapp(m, value_contacts) for m in value.get("messages", []))
                statuses.extend(value.get("statuses", []))
            elif field == "smb_message_echoes":
                echoes.extend(_echo_from_whatsapp(e) for e in value.get("message_echoes", []))
            elif field == "account_update":
                account_updates.append(value)

    # Determine event type: messages > statuses > echoes > account_update
    event_id = ""
    if inbound:
        event_type = WebhookEventType.MESSAGE_RECEIVED
        provider_event_type = "messages"
        event_id = inbound[0].message_id
    elif statuses:
        event_type = WHATSAPP_STATUS_MAP.get(statuses[0].get("status", ""), WebhookEventType.UNKNOWN)
        provider_event_type = "message_status"
        event_id = statuses[0].get("id", "")
    elif echoes:
        event_type = WebhookEventType.MESSAGE_SENT
        provider_event_type = "smb_message_echoes"
        event_id = echoes[0].message_id
    elif account_updates:
        event_type = WebhookEventType.UNKNOWN
        provider_event_type = "account_update"
    else:
        event_type = WebhookEventType.UNKNOWN
        provider_event_type = "unknown"

    return WebhookEvent(
        event_id=event_id,
        event_type=event_type,
        provider="whatsapp",
        provider_event_type=provider_event_type,
        payload=first_value or {},
        idempotency_key=event_id,
        received_at=datetime.now(UTC),
        extra={
            "metadata": first_metadata,
            "contacts": contacts,
            "inbound_messages": [m.model_dump() for m in inbound],
            "statuses": statuses,
            "outbound_echoes": [m.model_dump() for m in echoes],
            "account_updates": account_updates,
            "phone_number_ids": phone_number_ids,
            "waba_ids": waba_ids,
        },
        provider_meta=ProviderMeta(
            provider="whatsapp",
            raw_id=event_id,
            raw_payload=data,
            fetched_at=datetime.now(UTC),
        ),
    )
