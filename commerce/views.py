import html
import mimetypes
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import stripe
from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import BigIntegerField, CharField, Exists, F, OuterRef, Q, Subquery, Value
from django.db.models.functions import Cast, Coalesce
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from pages.models import ActionMapping, Domain, DomainRoute
from pages.services import render_builder, serve_file_path
from pages.tracking import purchase_tracking_markup
from users.auth import owner_required
from .forms import OfferForm
from .models import CheckoutAttempt, Journey, Offer, Payment, StripeCharge, StripeEvent, StripeHistorySync
from .payment_history import format_stripe_amount
from .tasks import process_stripe_event


def _registration_actions(journey):
    seats = list(journey.registration_seats.filter(link_status="ready").order_by("seat_number"))
    if seats:
        links = []
        multiple = len(seats) > 1
        for seat in seats:
            label = (
                f"參加者 {seat.seat_number} 登記 · Participant {seat.seat_number}"
                if multiple else "填寫入場券資料 · Complete registration"
            )
            links.append(
                f'<a class="btn btn-primary lpm-registration-action" href="{html.escape(seat.registration_url, quote=True)}" target="_blank" rel="noopener">'
                f"{html.escape(label)}</a>"
            )
        prompt = "請完成每位參加者的入場券登記。<br>Complete the entry-ticket registration for each participant."
        email_note = "付款確認及登記連結亦已寄送至您的電子郵件。<br>A confirmation email with the registration link(s) has also been sent to you."
        return (
            f'<p class="next lpm-registration-note" style="margin:0 0 8px">{prompt}</p>'
            + "".join(links)
            + f'<p class="next lpm-email-note" style="margin:8px 0 0">{email_note}</p>'
        )
    continue_url = reverse("continue_journey", kwargs={"token": journey.token})
    if journey.destination_url or journey.destination_id or journey.registration_link_status == "ready":
        return (
            '<p class="next lpm-registration-note" style="margin:0 0 8px">'
            "請完成您的入場券登記。<br>Complete your entry-ticket registration.</p>"
            f'<a class="btn btn-primary lpm-registration-action" href="{html.escape(continue_url, quote=True)}" target="_blank" rel="noopener">'
            "填寫入場券資料 · Complete registration</a>"
            '<p class="next lpm-email-note" style="margin:8px 0 0">'
            "付款確認及登記連結亦已寄送至您的電子郵件。<br>"
            "A confirmation email with the registration link has also been sent to you.</p>"
        )
    return (
        '<p class="next lpm-registration-note" style="margin:0 0 8px">'
        "正在準備您的專屬登記連結。<br>We are preparing your personal registration link.</p>"
        f'<a class="btn btn-primary lpm-registration-action" href="{html.escape(continue_url, quote=True)}">'
        "再次檢查 · Check again</a>"
    )


def _custom_success_response(request, attempt, journey, payment, page):
    version = page.published_version or page.current_version
    if not version:
        return None
    if version.blocks:
        source = render_builder(version.blocks, page)
    else:
        try:
            path = serve_file_path(version)
        except FileNotFoundError:
            return None
        if not path.is_file():
            return None
        source = path.read_text(encoding="utf-8")
        asset_url = reverse(
            "checkout_success_asset",
            kwargs={"session_id": attempt.stripe_session_id, "path": "__asset__"},
        ).replace("__asset__", "")
        source = re.sub(
            r"<head(\s[^>]*)?>",
            lambda match: match.group(0) + f'<base href="{asset_url}">',
            source,
            count=1,
            flags=re.I,
        )
    standalone = re.search(r'<body\b[^>]*\bdata-lpm-thank-you=["\']standalone["\']', source, re.I)
    actions = "" if standalone else _registration_actions(journey)
    slot = re.compile(
        r'(<(?:div|section|nav)\b[^>]*data-lpm-slot=["\']registration-actions["\'][^>]*>)',
        re.I,
    )
    if slot.search(source):
        source = slot.sub(lambda match: match.group(1) + actions, source, count=1)
    else:
        legacy_actions = re.compile(r'(<div\b[^>]*class=["\'][^"\']*\bactions\b[^"\']*["\'][^>]*>)', re.I)
        if legacy_actions.search(source):
            source = legacy_actions.sub(lambda match: match.group(1) + actions, source, count=1)
        else:
            source = re.sub(r"</main>", actions + "</main>", source, count=1, flags=re.I)
    tracking = purchase_tracking_markup(payment, request)
    if tracking:
        source = re.sub(r"</head>", tracking + "</head>", source, count=1, flags=re.I)
    return HttpResponse(
        source,
        content_type="text/html; charset=utf-8",
        headers={"Content-Security-Policy": "frame-ancestors 'self' https://manager.cosmic135.com"},
    )


@owner_required
def payment_history(request):
    if not request.is_manager_host:
        raise Http404
    mode = "test" if request.GET.get("mode") == "test" else "live"
    payments = Payment.objects.filter(
        attempt__stripe_mode=mode, source=Payment.SOURCE_STRIPE, amount_total__gt=0,
    )
    linked = payments.filter(
        stripe_payment_intent_id=OuterRef("payment_intent_id"),
    ).exclude(stripe_payment_intent_id="")
    charges = StripeCharge.objects.filter(stripe_mode=mode)
    stripe_rows = charges.annotate(
        reference=F("stripe_id"), occurred_at=F("charge_created_at"),
        charged=F("amount_captured"), refunded=F("amount_refunded"),
        payment_status=Value(""),
        campaign=Subquery(linked.values("attempt__page__name")[:1]),
        offer=Coalesce(Subquery(linked.values("attempt__offer__name")[:1]), "description", output_field=CharField()),
        checkout_email=Coalesce(Subquery(linked.values("attempt__customer__email")[:1]), "email"),
        checkout_name=Coalesce(Subquery(linked.values("attempt__customer__name")[:1]), "name"),
    )
    manager_rows = payments.filter(
        ~Exists(charges.filter(payment_intent_id=OuterRef("stripe_payment_intent_id")).exclude(payment_intent_id="")),
    ).annotate(
        reference=F("stripe_payment_intent_id"), occurred_at=F("paid_at"),
        charged=Cast("amount_total", BigIntegerField()), refunded=Value(None, output_field=BigIntegerField()),
        payment_status=F("status"), campaign=F("attempt__page__name"), offer=F("attempt__offer__name"),
        checkout_email=F("attempt__customer__email"), checkout_name=F("attempt__customer__name"),
    )
    search = request.GET.get("q", "").strip()[:254]
    if search:
        matching = Q(checkout_email__icontains=search) | Q(offer__icontains=search) | Q(reference=search)
        stripe_rows = stripe_rows.filter(matching | Q(payment_intent_id=search))
        manager_rows = manager_rows.filter(matching)
    fields = ("reference", "occurred_at", "checkout_email", "checkout_name", "campaign", "offer",
              "currency", "charged", "refunded", "payment_status")
    rows = stripe_rows.values(*fields).union(manager_rows.values(*fields), all=True).order_by("-occurred_at", "-reference")
    history = Paginator(rows, 40).get_page(request.GET.get("page"))
    for charge in history:
        charge["captured_display"] = format_stripe_amount(charge["charged"], charge["currency"])
        if charge["refunded"]:
            charge["refunded_display"] = format_stripe_amount(charge["refunded"], charge["currency"])
        if charge["payment_status"] == "refunded" or (charge["refunded"] and charge["refunded"] >= charge["charged"]):
            charge["status"] = _("Refunded")
        elif charge["refunded"]:
            charge["status"] = _("Partially refunded")
        else:
            charge["status"] = _("Paid")
    return render(request, "commerce/payment_history.html", {
        "history": history, "mode": mode, "search": search,
        "sync": StripeHistorySync.objects.filter(stripe_mode=mode).first(),
    })


@owner_required
def payment_settings(request):
    offers = Offer.objects.order_by("name")
    published_offer_ids = ActionMapping.objects.filter(
        enabled=True,
        action_type=ActionMapping.ACTION_CHECKOUT,
        page__is_published=True,
        target_id__isnull=False,
    ).values_list("target_id", flat=True)
    published_offers = offers.filter(active=True, pk__in=published_offer_ids)
    missing_live_prices = published_offers.filter(stripe_live_price_id="").count()
    published_offer_count = published_offers.count()
    return render(request, "commerce/payment_settings.html", {
        "offers": offers,
        "stripe_mode": settings.STRIPE_MODE,
        "secret_configured": bool(settings.STRIPE_SECRET_KEY),
        "webhook_configured": bool(settings.STRIPE_WEBHOOK_SECRET),
        "live_secret_configured": bool(settings.STRIPE_LIVE_SECRET_KEY),
        "live_webhook_configured": bool(settings.STRIPE_LIVE_WEBHOOK_SECRET),
        "missing_live_prices": missing_live_prices,
        "live_ready": bool(
            settings.STRIPE_LIVE_SECRET_KEY
            and settings.STRIPE_LIVE_WEBHOOK_SECRET
            and published_offer_count
            and not missing_live_prices
        ),
        "webhook_url": request.build_absolute_uri(reverse("stripe_webhook")),
    })


@owner_required
def offer_create(request):
    form = OfferForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        offer = form.save()
        messages.success(request, "Stripe offer created.")
        return redirect("offer_edit", pk=offer.pk)
    return render(request, "commerce/offer_form.html", {"form": form, "offer": None})


@owner_required
def offer_edit(request, pk):
    offer = get_object_or_404(Offer, pk=pk)
    form = OfferForm(request.POST or None, instance=offer)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Stripe offer saved.")
        return redirect("offer_edit", pk=offer.pk)
    return render(request, "commerce/offer_form.html", {"form": form, "offer": offer})


def _checkout_cancel_url(request, page):
    """Return customers to the branded page route that started checkout."""
    host = getattr(request, "site_host", "")
    if host:
        domain = Domain.objects.filter(
            hostname=host,
            status=Domain.STATUS_VERIFIED,
        ).first()
        if domain:
            route = DomainRoute.objects.filter(domain=domain, page=page).order_by("path").first()
            if route:
                return f"https://{host}/{route.path}/?checkout=cancelled"
            if domain.page_id == page.pk:
                return f"https://{host}/?checkout=cancelled"
    return f"https://{page.slug}.{settings.PUBLIC_ROOT_HOST}/?checkout=cancelled"


@owner_required
def tw_live_sold_out_preview(request):
    """Owner-only simulation of the exact state shown after five paid promo orders."""
    return render(request, "commerce/offer_unavailable.html", {
        "title": "優惠已售罄",
        "title_zh": "優惠已售罄",
        "title_en": "Sold out",
        "detail_zh": "首5組買一送一名額已全部售出。",
        "detail_en": "All five Buy 1 Free 1 packages have been sold.",
    })

def checkout_start(request, action_id):
    action = get_object_or_404(ActionMapping.objects.select_related("page"), pk=action_id, action_type=ActionMapping.ACTION_CHECKOUT, enabled=True)
    offer = get_object_or_404(Offer, pk=action.target_id, active=True, manual_only=False)
    now = timezone.now()
    if offer.sales_start_at and now < offer.sales_start_at:
        return render(request, "commerce/offer_unavailable.html", {
            "title": "優惠尚未開始",
            "title_zh": "優惠尚未開始",
            "title_en": "Offer not started",
            "detail_zh": "直播限定優惠將於 2026年11月26日晚上8時開放。",
            "detail_en": "This livestream offer opens at 8:00 PM on 26 November 2026.",
        }, status=409)
    if offer.sales_end_at and now >= offer.sales_end_at:
        return render(request, "commerce/offer_unavailable.html", {
            "title": "優惠已結束",
            "title_zh": "優惠已結束",
            "title_en": "Offer ended",
            "detail_zh": "此限定優惠目前已結束。",
            "detail_en": "This limited promotion is no longer available.",
        }, status=410)
    if not settings.STRIPE_SECRET_KEY:
        return render(request, "commerce/integration_required.html", {"service": "Stripe", "detail": f"Add the Stripe {settings.STRIPE_MODE} secret key and webhook secret to enable checkout."}, status=503)
    price_id = offer.stripe_price_for_mode(settings.STRIPE_MODE)
    if not price_id:
        return render(request, "commerce/integration_required.html", {"service": "Stripe", "detail": f"This offer has no Stripe {settings.STRIPE_MODE} Price ID."}, status=503)
    attribution_matches_page = request.session.get("openai_attribution_page_id") == action.page_id
    if offer.max_completed_orders and CheckoutAttempt.objects.filter(
        offer=offer, status=CheckoutAttempt.STATUS_PAID,
    ).count() >= offer.max_completed_orders:
        return render(request, "commerce/offer_unavailable.html", {
            "title": "優惠已售罄",
            "title_zh": "優惠已售罄",
            "title_en": "Sold out",
            "detail_zh": "首5組買一送一名額已全部售出。",
            "detail_en": "All five Buy 1 Free 1 packages have been sold.",
        }, status=410)
    attempt = CheckoutAttempt.objects.create(
        page=action.page, page_version=action.page.published_version, action=action, offer=offer,
        stripe_mode=settings.STRIPE_MODE,
        openai_oppref=request.session.get("openai_oppref", "")[:2048] if attribution_matches_page else "",
        openai_obref=request.session.get("openai_obref", "")[:2048] if attribution_matches_page else "",
    )
    payment_link_url = offer.stripe_payment_link_for_mode(settings.STRIPE_MODE)
    if payment_link_url:
        parts = urlsplit(payment_link_url)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query["client_reference_id"] = str(attempt.pk)
        destination = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
        return redirect(destination)
    stripe.api_key = settings.STRIPE_SECRET_KEY
    root = settings.STRIPE_PUBLIC_BASE_URL
    payment_intent_data = {"metadata": {"attempt_id": str(attempt.pk), "offer_id": str(offer.pk)}}
    if offer.stripe_payment_description:
        payment_intent_data["description"] = offer.stripe_payment_description
    line_item = {"price": price_id, "quantity": 1}
    if tax_rate_id := offer.stripe_tax_rate_for_mode(settings.STRIPE_MODE):
        line_item["tax_rates"] = [tax_rate_id]
    session = stripe.checkout.Session.create(
        mode="payment",
        line_items=[line_item],
        customer_creation="always",
        name_collection={"individual": {"enabled": True, "optional": False}},
        phone_number_collection={"enabled": True},
        consent_collection={"terms_of_service": "required"},
        locale="auto",
        client_reference_id=str(attempt.pk),
        metadata={
            "attempt_id": str(attempt.pk),
            "campaign": action.page.slug,
            "page_id": str(action.page_id),
            "page_version_id": str(attempt.page_version_id or ""),
            "offer_id": str(offer.pk),
            "stripe_mode": settings.STRIPE_MODE,
        },
        payment_intent_data=payment_intent_data,
        success_url=f"{root}{reverse('checkout_success')}?session_id={{CHECKOUT_SESSION_ID}}",
        cancel_url=_checkout_cancel_url(request, action.page),
    )
    attempt.stripe_session_id = session.id
    attempt.save(update_fields=["stripe_session_id", "updated_at"])
    return redirect(session.url)

def checkout_success(request):
    session_id = request.GET.get("session_id", "")
    attempt = CheckoutAttempt.objects.filter(stripe_session_id=session_id).select_related(
        "payment__journey", "offer__thank_you_page__published_version", "offer__thank_you_page__current_version",
    ).first()
    journey = getattr(getattr(attempt, "payment", None), "journey", None) if attempt else None
    payment = getattr(attempt, "payment", None) if attempt else None
    thank_you_page = attempt.offer.thank_you_page if attempt else None
    if journey and payment and thank_you_page:
        custom = _custom_success_response(request, attempt, journey, payment, thank_you_page)
        if custom is not None:
            return custom
    return render(request, "commerce/success.html", {
        "attempt": attempt, "journey": journey,
        "status_url": f"{reverse('checkout_status')}?session_id={session_id}",
        "purchase_tracking_markup": purchase_tracking_markup(payment, request) if payment else "",
    })


def checkout_success_asset(request, session_id, path):
    attempt = get_object_or_404(
        CheckoutAttempt.objects.select_related(
            "offer__thank_you_page__published_version", "offer__thank_you_page__current_version",
        ),
        stripe_session_id=session_id,
        status=CheckoutAttempt.STATUS_PAID,
    )
    page = attempt.offer.thank_you_page
    if not page:
        raise Http404
    version = page.published_version or page.current_version
    if not version or not version.artifact_path:
        raise Http404
    try:
        target = serve_file_path(version, path)
    except FileNotFoundError:
        raise Http404
    if not target.is_file():
        raise Http404
    return FileResponse(target.open("rb"), content_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream")


def checkout_status(request):
    session_id = request.GET.get("session_id", "")
    if not session_id:
        return JsonResponse({"status": "unknown"}, status=400)
    attempt = CheckoutAttempt.objects.filter(stripe_session_id=session_id).select_related("payment__journey").first()
    if not attempt:
        return JsonResponse({"status": "unknown"}, status=404)
    payment = getattr(attempt, "payment", None)
    journey = getattr(payment, "journey", None) if payment else None
    result = {"status": attempt.status}
    if journey:
        result["continue_url"] = reverse("continue_journey", kwargs={"token": journey.token})
        result["has_next_step"] = bool(
            journey.destination_id or journey.destination_url or journey.cosmic_tools_course_id
        )
    return JsonResponse(result)

def continue_journey(request, token):
    journey = get_object_or_404(Journey.objects.select_related("customer"), token=token)
    if journey.status == Journey.STATUS_COMPLETED:
        return render(request, "commerce/complete.html", {"journey": journey})
    if journey.destination_type == "booking" and journey.destination_id:
        if not settings.BOOKINGS_ENABLED:
            raise Http404
        return redirect("booking_with_journey", booking_type_id=journey.destination_id, journey_token=journey.token)
    registration_seats = list(journey.registration_seats.filter(link_status="ready").order_by("seat_number"))
    if len(registration_seats) > 1:
        return render(request, "commerce/registration_links.html", {
            "journey": journey,
            "registration_seats": registration_seats,
        })
    if registration_seats:
        return redirect(registration_seats[0].registration_url)
    if journey.destination_url:
        joiner = "&" if "?" in journey.destination_url else "?"
        return redirect(f"{journey.destination_url}{joiner}journey_token={journey.token}")
    if journey.cosmic_tools_course_id and journey.registration_link_status == "pending":
        return render(request, "commerce/integration_required.html", {
            "service": "Registration link",
            "detail": "Your payment is confirmed. We are preparing your personal registration link and will email it shortly.",
        }, status=202)
    return render(request, "commerce/integration_required.html", {"service": "Next step", "detail": "This offer does not yet have a registration form or booking type assigned."}, status=503)

@csrf_exempt
@require_POST
def stripe_webhook(request):
    event = None
    signature = request.META.get("HTTP_STRIPE_SIGNATURE", "")
    for secret in settings.STRIPE_WEBHOOK_SECRETS:
        try:
            event = stripe.Webhook.construct_event(request.body, signature, secret)
            break
        except (ValueError, stripe.SignatureVerificationError):
            continue
    if event is None:
        return HttpResponse(status=400)
    record, created = StripeEvent.objects.get_or_create(event_id=event["id"], defaults={
        "event_type": event["type"], "livemode": bool(event.get("livemode")), "payload": dict(event),
    })
    if created:
        process_stripe_event.delay(record.pk)
    return JsonResponse({"received": True, "duplicate": not created})

