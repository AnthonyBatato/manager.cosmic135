import secrets
from decimal import Decimal

from django.db import models
from django.utils import timezone

def journey_token():
    return secrets.token_urlsafe(40)

class Offer(models.Model):
    EMAIL_CONFIRMATION = "confirmation"
    EMAIL_REGISTRATION = "registration"
    EMAIL_BOTH = "both"
    EMAIL_CHOICES = [
        (EMAIL_CONFIRMATION, "Confirmation email"),
        (EMAIL_REGISTRATION, "Registration / next-step email"),
        (EMAIL_BOTH, "Payment confirmation + registration (one email)"),
    ]
    name = models.CharField(max_length=160)
    manual_only = models.BooleanField(
        default=False,
        help_text="Use for orders verified by staff outside Manager checkout. No Stripe Price is required.",
    )
    stripe_price_id = models.CharField(max_length=120, blank=True)
    stripe_test_price_id = models.CharField(max_length=120, blank=True)
    stripe_live_price_id = models.CharField(max_length=120, blank=True)
    stripe_test_tax_rate_id = models.CharField(max_length=120, blank=True)
    stripe_live_tax_rate_id = models.CharField(max_length=120, blank=True)
    stripe_payment_description = models.CharField(
        max_length=250,
        blank=True,
        help_text="Optional description for payments created by Manager. Stripe Payment Links use their own settings.",
    )
    stripe_test_payment_link_id = models.CharField(max_length=120, blank=True)
    stripe_test_payment_link_url = models.URLField(blank=True)
    stripe_live_payment_link_id = models.CharField(max_length=120, blank=True)
    stripe_live_payment_link_url = models.URLField(blank=True)
    external_checkout_url = models.URLField(blank=True)
    thank_you_page = models.ForeignKey(
        "pages.LandingPage",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="thank_you_offers",
        help_text="Optional uploaded landing page used as this offer's post-payment design.",
    )
    currency = models.CharField(max_length=3, default="MYR")
    destination_type = models.CharField(max_length=16, choices=[("form", "Form"), ("booking", "Booking")], default="form")
    destination_id = models.PositiveBigIntegerField(null=True, blank=True)
    destination_url = models.URLField(blank=True)
    cosmic_tools_course_id = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        help_text="Course / form ID in Cosmic Tools. A customer-specific registration link is created after payment.",
    )
    registration_quantity = models.PositiveSmallIntegerField(
        default=1,
        help_text="Number of separate participant registration links created after payment.",
    )
    sales_start_at = models.DateTimeField(null=True, blank=True)
    sales_end_at = models.DateTimeField(null=True, blank=True)
    max_completed_orders = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Hard completed-payment limit. Limited offers use a Stripe Payment Link with the same limit.",
    )
    post_payment_email = models.CharField(max_length=20, choices=EMAIL_CHOICES, default=EMAIL_REGISTRATION)
    email_subject_zh = models.CharField(max_length=250, blank=True)
    email_subject_en = models.CharField(max_length=250, blank=True)
    email_body_zh = models.TextField(blank=True)
    email_body_en = models.TextField(blank=True)
    reminder_subject_zh = models.CharField(max_length=250, blank=True)
    reminder_subject_en = models.CharField(max_length=250, blank=True)
    reminder_body_zh = models.TextField(blank=True)
    reminder_body_en = models.TextField(blank=True)
    active = models.BooleanField(default=True)
    def stripe_price_for_mode(self, mode):
        if mode == "live":
            return self.stripe_live_price_id or self.stripe_price_id
        return self.stripe_test_price_id or self.stripe_price_id
    def stripe_payment_link_for_mode(self, mode):
        if mode == "live":
            return self.stripe_live_payment_link_url
        return self.stripe_test_payment_link_url
    def stripe_tax_rate_for_mode(self, mode):
        if mode == "live":
            return self.stripe_live_tax_rate_id
        return self.stripe_test_tax_rate_id
    def __str__(self): return self.name

class Customer(models.Model):
    email = models.EmailField(unique=True)
    name = models.CharField(max_length=160, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    preferred_language = models.CharField(max_length=8, choices=[("en", "English"), ("zh", "中文")], default="en")
    unsubscribed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    def __str__(self): return self.email

class CheckoutAttempt(models.Model):
    STATUS_CREATED = "created"
    STATUS_PAID = "paid"
    STATUS_FAILED = "failed"
    STATUS_EXPIRED = "expired"
    page = models.ForeignKey("pages.LandingPage", on_delete=models.CASCADE, null=True, blank=True)
    action = models.ForeignKey("pages.ActionMapping", on_delete=models.CASCADE, null=True, blank=True)
    offer = models.ForeignKey(Offer, on_delete=models.PROTECT)
    page_version = models.ForeignKey("pages.PageVersion", null=True, blank=True, on_delete=models.SET_NULL)
    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.SET_NULL)
    stripe_session_id = models.CharField(max_length=255, unique=True, null=True, blank=True)
    stripe_mode = models.CharField(max_length=8, default="test")
    openai_oppref = models.CharField(max_length=2048, blank=True)
    openai_obref = models.CharField(max_length=2048, blank=True)
    status = models.CharField(max_length=16, default=STATUS_CREATED)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

class Payment(models.Model):
    SOURCE_STRIPE = "stripe"
    SOURCE_MANUAL = "manual"
    SOURCE_CHOICES = [(SOURCE_STRIPE, "Stripe"), (SOURCE_MANUAL, "Manual payment")]
    attempt = models.OneToOneField(CheckoutAttempt, on_delete=models.CASCADE)
    stripe_payment_intent_id = models.CharField(max_length=255, blank=True)
    amount_total = models.PositiveIntegerField(default=0)
    currency = models.CharField(max_length=3, default="myr")
    source = models.CharField(max_length=16, choices=SOURCE_CHOICES, default=SOURCE_STRIPE)
    manual_note = models.CharField(max_length=250, blank=True)
    status = models.CharField(max_length=32, default="paid")
    paid_at = models.DateTimeField(default=timezone.now)

    @property
    def amount_major(self):
        return Decimal(self.amount_total) / Decimal("100")

class StripeEvent(models.Model):
    event_id = models.CharField(max_length=255, unique=True)
    event_type = models.CharField(max_length=120)
    livemode = models.BooleanField(default=False)
    payload = models.JSONField(default=dict)
    processed_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

class StripeCharge(models.Model):
    """Account-wide payment history, independent of registration fulfilment."""
    stripe_id = models.CharField(max_length=255, primary_key=True)
    stripe_mode = models.CharField(max_length=8, db_index=True)
    payment_intent_id = models.CharField(max_length=255, blank=True, db_index=True)
    stripe_customer_id = models.CharField(max_length=255, blank=True)
    email = models.EmailField(blank=True, db_index=True)
    name = models.CharField(max_length=160, blank=True)
    description = models.CharField(max_length=250, blank=True)
    currency = models.CharField(max_length=3)
    amount_captured = models.PositiveBigIntegerField()
    amount_refunded = models.PositiveBigIntegerField()
    charge_created_at = models.DateTimeField(db_index=True)
    observed_at = models.DateTimeField()

class StripeHistorySync(models.Model):
    stripe_mode = models.CharField(max_length=8, primary_key=True)
    synced_through = models.DateTimeField()

class Journey(models.Model):
    STATUS_PENDING = "pending"
    STATUS_COMPLETED = "completed"
    STATUS_CANCELLED = "cancelled"
    payment = models.OneToOneField(Payment, on_delete=models.CASCADE, related_name="journey")
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name="journeys")
    token = models.CharField(max_length=80, unique=True, default=journey_token)
    destination_type = models.CharField(max_length=16, choices=[("booking", "Booking"), ("form", "Form")], default="form")
    destination_id = models.PositiveBigIntegerField(null=True, blank=True)
    destination_url = models.URLField(blank=True)
    cosmic_tools_course_id = models.PositiveBigIntegerField(null=True, blank=True)
    registration_quantity = models.PositiveSmallIntegerField(default=1)
    registration_link_status = models.CharField(
        max_length=16,
        choices=[("not_required", "Not required"), ("pending", "Pending"), ("ready", "Ready"), ("failed", "Failed")],
        default="not_required",
    )
    registration_link_error = models.TextField(blank=True)
    status = models.CharField(max_length=16, default=STATUS_PENDING)
    completed_at = models.DateTimeField(null=True, blank=True)
    completion_source = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

class AdConversionDelivery(models.Model):
    STATUS_QUEUED = "queued"
    STATUS_SENT = "sent"
    STATUS_FAILED = "failed"
    provider = models.CharField(max_length=24, default="openai")
    payment = models.ForeignKey(Payment, on_delete=models.CASCADE, related_name="ad_conversion_deliveries")
    pixel_id = models.CharField(max_length=120)
    event_id = models.CharField(max_length=120)
    event_type = models.CharField(max_length=80)
    payload = models.JSONField(default=dict)
    status = models.CharField(max_length=16, default=STATUS_QUEUED)
    attempts = models.PositiveIntegerField(default=0)
    response_code = models.PositiveIntegerField(null=True, blank=True)
    error = models.TextField(blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["provider", "pixel_id", "event_id"], name="unique_ad_conversion_event")]

