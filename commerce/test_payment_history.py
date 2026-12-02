from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from pages.models import ActionMapping, LandingPage

from .models import CheckoutAttempt, Customer, Journey, Offer, Payment, StripeCharge
from .payment_history import record_charge


class StripePaymentHistoryTests(TestCase):
    def charge(self, **changes):
        return {
            "id": "ch_live", "status": "succeeded", "captured": True, "livemode": True,
            "currency": "twd", "amount_captured": 398000, "amount_refunded": 0,
            "payment_intent": "pi_live", "created": int(timezone.now().timestamp()),
            "billing_details": {"email": "EXAMPLE@example.com", "name": "Buyer"},
            **changes,
        }

    def test_sync_preserves_refunds_and_does_not_create_a_journey(self):
        now = timezone.now()
        self.assertFalse(record_charge(self.charge(captured=False), now))
        record_charge(self.charge(amount_refunded=100000), now)
        record_charge(self.charge(), now - timedelta(seconds=1))
        row = StripeCharge.objects.get()
        self.assertEqual(row.email, "example@example.com")
        self.assertEqual(row.amount_refunded, 100000)
        self.assertFalse(Journey.objects.exists())
        self.assertFalse(Customer.objects.exists())

    def test_history_shows_existing_payments_and_merges_imported_rows(self):
        page = LandingPage.objects.create(name="Taipei campaign", slug="taipei")
        offer = Offer.objects.create(name="Single ticket")
        action = ActionMapping.objects.create(page=page, key="single", action_type="checkout")
        customer = Customer.objects.create(email="buyer@example.com")
        attempt = CheckoutAttempt.objects.create(
            page=page, action=action, offer=offer, stripe_mode="live", customer=customer,
        )
        Payment.objects.create(attempt=attempt, stripe_payment_intent_id="pi_live", amount_total=398000, currency="twd")
        owner = get_user_model().objects.create_superuser(username="owner", email="owner@example.com")
        url = reverse("payment_history")
        self.assertEqual(self.client.get(url, secure=True).status_code, 302)
        self.client.force_login(owner)
        self.assertContains(self.client.get(url, secure=True), "Single ticket")
        record_charge(self.charge(), timezone.now())
        record_charge(self.charge(id="ch_test", livemode=False), timezone.now())
        response = self.client.get(url, {"q": "buyer@example.com"}, secure=True)
        self.assertContains(response, "Single ticket")
        self.assertContains(response, "3980.00")
        self.assertEqual(response.context["history"].paginator.count, 1)
        self.assertNotContains(response, "ch_test")
