import pytest

from bapp_connectors.providers.payment.stripe.manifest import manifest
from bapp_connectors.providers.payment.stripe.mappers import webhook_event_from_stripe


@pytest.mark.parametrize(("raw", "kind"), [
    ("invoice.paid", "subscription.payment_succeeded"),
    ("invoice.payment_succeeded", "subscription.payment_succeeded"),
    ("invoice.payment_failed", "subscription.payment_failed"),
    ("invoice.payment_action_required", "subscription.payment_action_required"),
    ("checkout.session.expired", "checkout.expired"),
    ("customer.subscription.pending_update_applied", "subscription.updated"),
    ("customer.subscription.pending_update_expired", "subscription.updated"),
])
def test_subscription_notifications_keep_the_event_and_resource_separate(raw, kind):
    obj = {"id": "in_123", "parent": {"subscription_details": {"metadata": {"app": "sample"}}}}
    event = webhook_event_from_stripe({"id": "evt_1", "type": raw, "data": {"object": obj}})
    assert raw in manifest.webhooks.events
    assert event.event_type.value == kind
    assert event.provider_event_type == raw
    assert event.payload == obj
    assert event.idempotency_key == "evt_1"
    assert event.payment is None
