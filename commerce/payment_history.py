from datetime import datetime, timedelta, timezone as utc
from decimal import Decimal

import stripe
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import StripeCharge, StripeHistorySync

ZERO_DECIMAL = {"bif", "clp", "djf", "gnf", "jpy", "kmf", "krw", "mga", "pyg", "rwf", "vnd", "vuv", "xaf", "xof", "xpf"}
THREE_DECIMAL = {"bhd", "jod", "kwd", "omr", "tnd"}


def format_stripe_amount(amount, currency):
    currency = currency.lower()
    precision = 0 if currency in ZERO_DECIMAL else 3 if currency in THREE_DECIMAL else 2
    return format(Decimal(amount).scaleb(-precision), f".{precision}f")


def stripe_key(mode):
    return getattr(settings, f"STRIPE_{mode.upper()}_SECRET_KEY") or (
        settings.STRIPE_SECRET_KEY if mode == settings.STRIPE_MODE else ""
    )


@transaction.atomic
def record_charge(charge, observed_at):
    if charge.get("status") != "succeeded" or not charge.get("captured"):
        return False
    billing = charge.get("billing_details") or {}
    customer = charge.get("customer") or {}
    if isinstance(customer, str):
        customer = {"id": customer}
    values = {
        "stripe_mode": "live" if charge["livemode"] else "test",
        "payment_intent_id": charge.get("payment_intent") or "",
        "stripe_customer_id": customer.get("id") or "",
        "email": (billing.get("email") or charge.get("receipt_email") or customer.get("email") or "").strip().lower()[:254],
        "name": (billing.get("name") or customer.get("name") or "")[:160],
        "description": (charge.get("description") or "")[:250],
        "currency": charge["currency"],
        "amount_captured": charge["amount_captured"],
        "amount_refunded": charge["amount_refunded"],
        "charge_created_at": datetime.fromtimestamp(charge["created"], tz=utc.utc),
        "observed_at": observed_at,
    }
    row, created = StripeCharge.objects.select_for_update().get_or_create(
        stripe_id=charge["id"], defaults=values,
    )
    if not created and row.observed_at <= observed_at:
        # Older Stripe events may omit customer fields available in the API.
        for key in ("email", "name", "stripe_customer_id"):
            values[key] = values[key] or getattr(row, key)
        StripeCharge.objects.filter(pk=row.pk).update(**values)
    return True


def sync_charges(mode, since=None):
    key = stripe_key(mode)
    if not key:
        return 0
    params = {"api_key": key, "limit": 100}
    if since:
        params["created"] = {"gte": since}
    observed_at = timezone.now()
    count = 0
    recent = set()
    for charge in stripe.Charge.list(**params).auto_paging_iter():
        if bool(charge["livemode"]) != (mode == "live"):
            raise ValueError("Stripe charge mode does not match the configured key.")
        count += record_charge(charge, observed_at)
        if since:
            recent.add(charge["id"])
    if since:
        # Old charges can be captured or refunded after the charge-list window.
        changes = stripe.Event.list(
            api_key=key, limit=100, created={"gte": since},
            types=["charge.captured", "charge.refunded", "charge.refund.updated", "refund.updated", "refund.failed"],
        )
        for event in changes.auto_paging_iter():
            changed = event["data"]["object"]
            charge_id = changed.get("charge") if changed["object"] == "refund" else changed["id"]
            if not charge_id or charge_id in recent:
                continue
            recent.add(charge_id)
            observed_at = timezone.now()
            charge = stripe.Charge.retrieve(charge_id, api_key=key)
            count += record_charge(charge, observed_at)
    return count


def sync_payment_history(mode, *, full=False):
    started = timezone.now()
    sync = StripeHistorySync.objects.filter(stripe_mode=mode).first()
    since = None
    if not full and sync and started - sync.synced_through < timedelta(days=28):
        since = int((sync.synced_through - timedelta(days=1)).timestamp())
    count = sync_charges(mode, since)
    StripeHistorySync.objects.update_or_create(stripe_mode=mode, defaults={"synced_through": started})
    return count
