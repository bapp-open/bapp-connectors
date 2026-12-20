"""
Normalized DTO for webhook events.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from .base import BaseDTO
from .payment import PaymentResult


class WebhookEventType(StrEnum):
    """Normalized webhook event types across all provider families."""

    # Orders
    ORDER_CREATED = "order.created"
    ORDER_UPDATED = "order.updated"
    ORDER_CANCELLED = "order.cancelled"
    ORDER_SHIPPED = "order.shipped"
    ORDER_DELIVERED = "order.delivered"

    # Shipments
    SHIPMENT_CREATED = "shipment.created"
    SHIPMENT_IN_TRANSIT = "shipment.in_transit"
    SHIPMENT_DELIVERED = "shipment.delivered"
    SHIPMENT_FAILED = "shipment.failed"

    # Payments
    PAYMENT_PENDING = "payment.pending"
    PAYMENT_AUTHORIZED = "payment.authorized"  # payer approved; the merchant must capture it
    PAYMENT_COMPLETED = "payment.completed"
    PAYMENT_FAILED = "payment.failed"
    PAYMENT_REFUNDED = "payment.refunded"

    # Subscriptions
    SUBSCRIPTION_CREATED = "subscription.created"
    SUBSCRIPTION_UPDATED = "subscription.updated"
    SUBSCRIPTION_CANCELLED = "subscription.cancelled"
    SUBSCRIPTION_PAYMENT_SUCCEEDED = "subscription.payment_succeeded"
    SUBSCRIPTION_PAYMENT_FAILED = "subscription.payment_failed"
    SUBSCRIPTION_PAYMENT_ACTION_REQUIRED = "subscription.payment_action_required"
    CHECKOUT_EXPIRED = "checkout.expired"
    SUBSCRIPTION_RENEWED = "subscription.renewed"
    SUBSCRIPTION_EXPIRED = "subscription.expired"

    # In-app purchases (app stores)
    PURCHASE_REFUNDED = "purchase.refunded"

    # Products
    PRODUCT_CREATED = "product.created"
    PRODUCT_UPDATED = "product.updated"
    PRODUCT_DELETED = "product.deleted"

    # Messages
    MESSAGE_RECEIVED = "message.received"
    MESSAGE_DELIVERED = "message.delivered"
    MESSAGE_FAILED = "message.failed"
    MESSAGE_SENT = "message.sent"  # sent outside the API (e.g. from the phone app), echoed back

    # Storage
    FILE_CREATED = "file.created"
    FILE_UPDATED = "file.updated"
    FILE_DELETED = "file.deleted"

    # DevOps
    ISSUE_OPENED = "issue.opened"
    ISSUE_UPDATED = "issue.updated"
    ISSUE_CLOSED = "issue.closed"
    ISSUE_REOPENED = "issue.reopened"
    ISSUE_COMMENTED = "issue.commented"
    MERGE_REQUEST_OPENED = "merge_request.opened"
    MERGE_REQUEST_MERGED = "merge_request.merged"
    MERGE_REQUEST_CLOSED = "merge_request.closed"
    REPOSITORY_PUSH = "repository.push"
    PIPELINE_SUCCEEDED = "pipeline.succeeded"
    PIPELINE_FAILED = "pipeline.failed"

    # Monitoring
    ERROR_ISSUE_CREATED = "error_issue.created"
    ERROR_ISSUE_RESOLVED = "error_issue.resolved"
    ERROR_ISSUE_UNRESOLVED = "error_issue.unresolved"
    ERROR_ISSUE_IGNORED = "error_issue.ignored"
    ERROR_ISSUE_ASSIGNED = "error_issue.assigned"

    # Generic
    UNKNOWN = "unknown"


class WebhookEvent(BaseDTO):
    """Normalized webhook event after parsing and verification."""

    event_id: str = ""
    event_type: WebhookEventType = WebhookEventType.UNKNOWN
    provider: str = ""
    provider_event_type: str = ""  # original event type from provider
    payload: dict = {}
    idempotency_key: str = ""
    signature_valid: bool | None = None
    received_at: datetime | None = None
    # Set only when this message confirms the money was taken (a completed sale): amount,
    # currency and the merchant `reference`. None for pending, failed, refunded, approve-only
    # or suspect messages, so a consumer never has to read the provider's raw payload.
    payment: PaymentResult | None = None
    # Set when the payer approved but nothing is taken until the merchant captures it:
    # pass `authorization.payment_id` to the adapter's capture_payment().
    authorization: PaymentResult | None = None
    extra: dict = {}
