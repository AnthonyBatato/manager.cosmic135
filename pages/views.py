import json
import mimetypes
import re
import dns.resolver
from pathlib import Path
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.core import signing
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from .forms import ActionMappingForm, AdTrackingSettingsForm, BuilderForm, DomainForm, DomainRouteForm, PageForm, UploadForm
from .models import ActionClick, ActionMapping, AdTrackingSettings, Domain, DomainRoute, LandingPage, Visit
from .services import render_builder, save_uploaded_version, save_builder_version, serve_file_path
from .tracking import inject_tracking
from users.auth import owner_required

def _public_page_for_host(host):
    if host.endswith("." + settings.PUBLIC_ROOT_HOST):
        slug = host[: -(len(settings.PUBLIC_ROOT_HOST) + 1)]
        return LandingPage.objects.filter(slug=slug, is_published=True).select_related("published_version").first()
    domain = Domain.objects.filter(hostname=host, status=Domain.STATUS_VERIFIED).select_related("page__published_version").first()
    return domain.page if domain and domain.page.is_published else None

def home(request):
    if not request.is_manager_host:
        page = _public_page_for_host(request.site_host)
        if not page:
            raise Http404
        return render_public_page(request, page)
    if not request.user.is_authenticated:
        return redirect("account_login")
    stats = {
        "pages": LandingPage.objects.count(),
        "published": LandingPage.objects.filter(is_published=True).count(),
        "visits": Visit.objects.count(),
        "payments": __import__("commerce.models", fromlist=["Payment"]).Payment.objects.filter(
            source="stripe", status="paid", attempt__stripe_mode=settings.STRIPE_MODE,
        ).count(),
        "pending": __import__("commerce.models", fromlist=["Journey"]).Journey.objects.filter(status="pending").count(),
    }
    pages = LandingPage.objects.annotate(visit_count=Count("visits"), click_count=Count("clicks", distinct=True)).order_by("-updated_at")[:6]
    return render(request, "dashboard.html", {"stats": stats, "pages": pages})

@owner_required
def tracking_settings(request, pk):
    page = get_object_or_404(LandingPage, pk=pk)
    tracking = AdTrackingSettings.objects.filter(page=page).first() or AdTrackingSettings(page=page)
    form = AdTrackingSettingsForm(request.POST or None, instance=tracking)
    if request.method == "POST" and form.is_valid():
        tracking = form.save(commit=False)
        tracking.updated_by = request.user
        tracking.save()
        messages.success(request, "Ads tracking settings were saved.")
        return redirect("tracking_settings", pk=page.pk)
    server_integrations = {
        "openai": bool(settings.OPENAI_CONVERSIONS_API_KEY),
    }
    return render(request, "pages/tracking_settings.html", {
        "page": page, "form": form, "tracking": tracking, "server_integrations": server_integrations,
    })

@login_required
def page_list(request):
    return render(request, "pages/page_list.html", {"pages": LandingPage.objects.order_by("-updated_at")})

@login_required
def page_create(request):
    form = PageForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        page = form.save(commit=False)
        page.created_by = request.user
        page.save()
        messages.success(request, "Page created. Add the first version now.")
        if page.source_type == LandingPage.SOURCE_UPLOAD:
            return redirect("page_upload", pk=page.pk)
        return redirect("page_edit", pk=page.pk)
    return render(request, "pages/page_form.html", {"form": form})

@login_required
def page_edit(request, pk):
    page = get_object_or_404(LandingPage, pk=pk)
    initial_blocks = page.current_version.blocks if page.current_version and page.current_version.blocks else [{"type":"hero","eyebrow":"NEW OFFER","title":page.name,"body":"Add your sales message here.","button":"Continue","action":"checkout"}]
    form = BuilderForm(request.POST or None, initial={"blocks_json": json.dumps(initial_blocks)})
    if request.method == "POST" and form.is_valid():
        save_builder_version(page, form.cleaned_data["blocks_json"], request.user)
        messages.success(request, "A new immutable page version was saved.")
        return redirect("page_edit", pk=page.pk)
    uploaded_source = ""
    source_truncated = False
    source_size = 0
    if page.current_version and page.current_version.artifact_path:
        try:
            source_path = serve_file_path(page.current_version)
            source_size = source_path.stat().st_size
            preview_limit = 2 * 1024 * 1024
            raw = source_path.read_bytes()[: preview_limit + 1]
            source_truncated = len(raw) > preview_limit
            uploaded_source = raw[:preview_limit].decode("utf-8", errors="replace")
        except (FileNotFoundError, OSError):
            messages.error(request, "The stored source file could not be read.")
    return render(request, "pages/page_edit.html", {
        "page": page, "form": form, "blocks_json": json.dumps(initial_blocks),
        "actions": page.actions.all(), "uploaded_source": uploaded_source,
        "source_truncated": source_truncated, "source_size": source_size,
    })

@login_required
def page_source_download(request, pk):
    page = get_object_or_404(LandingPage, pk=pk)
    version = page.current_version
    if not version or not version.artifact_path:
        raise Http404
    try:
        target = serve_file_path(version)
    except FileNotFoundError:
        raise Http404
    if not target.is_file():
        raise Http404
    return FileResponse(
        target.open("rb"), content_type="text/html; charset=utf-8", as_attachment=True,
        filename=f"{page.slug}-v{version.number}.html",
    )

@login_required
def page_upload(request, pk):
    page = get_object_or_404(LandingPage, pk=pk)
    form = UploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            version = save_uploaded_version(page, form.cleaned_data["archive"], request.user)
        except Exception as exc:
            form.add_error("archive", str(exc))
        else:
            messages.success(request, f"Version {version.number} uploaded and validated.")
            if not version.detected_actions:
                messages.warning(request, "No data-lpm-action markers were found. The page will work, but its existing links will not use tracked checkout, booking, or form actions.")
            return redirect("page_edit", pk=page.pk)
    return render(request, "pages/page_upload.html", {"page": page, "form": form})

@login_required
@require_POST
def page_publish(request, pk):
    page = get_object_or_404(LandingPage, pk=pk)
    if not page.current_version:
        messages.error(request, "Save or upload a version before publishing.")
    else:
        required = {item.get("key") for item in page.current_version.detected_actions}
        required |= {block.get("action") for block in page.current_version.blocks if block.get("action")}
        mapped = set(page.actions.filter(enabled=True).values_list("key", flat=True))
        missing = sorted(required - mapped)
        if missing:
            messages.error(request, "Map these page actions before publishing: " + ", ".join(missing))
            return redirect("page_edit", pk=pk)
        page.published_version = page.current_version
        page.is_published = True
        page.save(update_fields=["published_version", "is_published", "updated_at"])
        messages.success(request, f"Published version {page.current_version.number}.")
    return redirect("page_edit", pk=pk)

@login_required
@require_POST
def page_rollback(request, pk, version):
    page = get_object_or_404(LandingPage, pk=pk)
    selected = get_object_or_404(page.versions, number=version)
    page.current_version = selected
    page.published_version = selected
    page.is_published = True
    page.save(update_fields=["current_version", "published_version", "is_published", "updated_at"])
    messages.success(request, f"Rolled back to version {version}.")
    return redirect("page_edit", pk=pk)

def render_public_page(request, page, preview=False, local=False, preview_token=None, asset_base_url=None):
    version = page.current_version if preview else page.published_version
    if not version:
        raise Http404
    if not preview:
        if not request.session.session_key:
            request.session.create()
        Visit.objects.create(page=page, version=version, session_key=request.session.session_key or "", referrer=request.META.get("HTTP_REFERER", "")[:1000], user_agent=request.META.get("HTTP_USER_AGENT", "")[:500])
    if version.blocks:
        source = render_builder(version.blocks, page)
    else:
        path = serve_file_path(version)
        if not path.exists(): raise Http404
        source = path.read_text(encoding="utf-8")
        if asset_base_url:
            base_url = asset_base_url
        elif preview_token:
            base_url = reverse("public_preview_asset", kwargs={"pk": page.pk, "token": preview_token, "path": "__asset__"}).replace("__asset__", "")
        elif preview:
            base_url = reverse("preview_asset", kwargs={"pk": page.pk, "path": "__asset__"}).replace("__asset__", "")
        elif local:
            base_url = reverse("public_asset", kwargs={"page_slug": page.slug, "path": "__asset__"}).replace("__asset__", "")
        else:
            base_url = "/"
        base_tag = f'<base href="{base_url}">'
        source = re.sub(r"<head(\s[^>]*)?>", lambda match: match.group(0) + base_tag, source, count=1, flags=re.I)
    def rewrite(match):
        kind = match.group(1).lower()
        key = (match.group(2) or kind).lower()
        href = reverse("action_redirect", kwargs={"page_slug": page.slug, "action_key": key})
        return f'data-lpm-action="{kind}:{key}" href="{href}"'
    source = re.sub(r'data-lpm-action=["\'](checkout|booking|form|external-checkout)(?::([a-z0-9-]+))?["\'](?:\s+href=["\'][^"\']*["\'])?', rewrite, source, flags=re.I)
    if not preview:
        source = inject_tracking(source, page, request)
    return HttpResponse(source, content_type="text/html; charset=utf-8", headers={"Content-Security-Policy": "frame-ancestors 'self' https://manager.cosmic135.com"})

@login_required
def page_preview(request, pk):
    page = get_object_or_404(LandingPage, pk=pk)
    if settings.DEBUG:
        return render_public_page(request, page, preview=True)
    token = signing.TimestampSigner(salt="page-preview").sign(str(page.pk))
    path = reverse("public_preview", kwargs={"pk": page.pk, "token": token})
    return redirect(f"https://{settings.PREVIEW_HOST}{path}")

def public_preview(request, pk, token):
    if request.site_host != settings.PREVIEW_HOST:
        raise Http404
    try:
        value = signing.TimestampSigner(salt="page-preview").unsign(token, max_age=600)
    except signing.BadSignature:
        raise Http404
    if value != str(pk):
        raise Http404
    return render_public_page(request, get_object_or_404(LandingPage, pk=pk), preview=True, preview_token=token)

def public_preview_asset(request, pk, token, path):
    if request.site_host != settings.PREVIEW_HOST:
        raise Http404
    try:
        value = signing.TimestampSigner(salt="page-preview").unsign(token, max_age=600)
    except signing.BadSignature:
        raise Http404
    if value != str(pk):
        raise Http404
    page = get_object_or_404(LandingPage, pk=pk)
    version = page.current_version
    if not version or not version.artifact_path:
        raise Http404
    try: target = serve_file_path(version, path)
    except FileNotFoundError: raise Http404
    if not target.is_file(): raise Http404
    return FileResponse(target.open("rb"), content_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream")

@login_required
def preview_asset(request, pk, path):
    page = get_object_or_404(LandingPage, pk=pk)
    version = page.current_version
    if not version or not version.artifact_path:
        raise Http404
    try: target = serve_file_path(version, path)
    except FileNotFoundError: raise Http404
    if not target.is_file(): raise Http404
    return FileResponse(target.open("rb"), content_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream")

@login_required
def action_create(request, pk):
    page = get_object_or_404(LandingPage, pk=pk)
    form = ActionMappingForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        action = form.save(commit=False)
        action.page = page
        action.save()
        messages.success(request, "Action mapping saved.")
        return redirect("page_edit", pk=page.pk)
    return render(request, "pages/action_form.html", {"page": page, "form": form})

@owner_required
def domain_create(request, pk):
    page = get_object_or_404(LandingPage, pk=pk)
    form = DomainForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        domain = form.save(commit=False)
        domain.page = page
        domain.hostname = domain.hostname.lower().rstrip(".")
        domain.save()
        messages.success(request, "Domain added. Add the CNAME record shown below, then verify it.")
        return redirect("domain_setup", pk=page.pk, domain_pk=domain.pk)
    return render(request, "pages/domain_form.html", {"page": page, "form": form})

@owner_required
def domain_setup(request, pk, domain_pk):
    page = get_object_or_404(LandingPage, pk=pk)
    domain = get_object_or_404(Domain, pk=domain_pk, page=page)
    return render(request, "pages/domain_setup.html", {
        "page": page,
        "domain": domain,
        "cname_target": settings.CUSTOM_DOMAIN_CNAME_TARGET,
        "dns_record_name": domain.hostname,
        "route_form": DomainRouteForm(),
    })

@owner_required
@require_POST
def domain_route_create(request, pk, domain_pk):
    page = get_object_or_404(LandingPage, pk=pk)
    domain = get_object_or_404(Domain, pk=domain_pk, page=page)
    form = DomainRouteForm(request.POST)
    if form.is_valid():
        route = form.save(commit=False)
        route.domain = domain
        try:
            with transaction.atomic():
                route.save()
        except IntegrityError:
            form.add_error("path", "This path is already assigned on this domain.")
        else:
            messages.success(request, f"Route /{route.path}/ now points to {route.page.name}.")
            return redirect("domain_setup", pk=pk, domain_pk=domain.pk)
    return render(request, "pages/domain_setup.html", {
        "page": page,
        "domain": domain,
        "cname_target": settings.CUSTOM_DOMAIN_CNAME_TARGET,
        "dns_record_name": domain.hostname,
        "route_form": form,
    })

@owner_required
@require_POST
def domain_route_delete(request, pk, domain_pk, route_pk):
    page = get_object_or_404(LandingPage, pk=pk)
    domain = get_object_or_404(Domain, pk=domain_pk, page=page)
    route = get_object_or_404(DomainRoute, pk=route_pk, domain=domain)
    route.delete()
    messages.success(request, "Published route removed.")
    return redirect("domain_setup", pk=pk, domain_pk=domain.pk)

@owner_required
@require_POST
def domain_verify(request, pk, domain_pk):
    page = get_object_or_404(LandingPage, pk=pk)
    domain = get_object_or_404(Domain, pk=domain_pk, page=page)
    cname_targets = set()
    try:
        answers = dns.resolver.resolve(domain.hostname, "CNAME")
        cname_targets = {str(answer.target).lower().rstrip(".") for answer in answers}
    except Exception:
        pass
    txt_values = set()
    try:
        answers = dns.resolver.resolve(f"_cosmic-verify.{domain.hostname}", "TXT")
        txt_values = {part.decode() for answer in answers for part in answer.strings}
    except Exception:
        pass
    cname_verified = settings.CUSTOM_DOMAIN_CNAME_TARGET in cname_targets
    txt_verified = domain.verification_token in txt_values
    if cname_verified or txt_verified:
        domain.status = Domain.STATUS_PROVISIONING
        domain.provisioning_attempts = 0
        domain.provisioning_error = ""
        domain.next_provision_at = timezone.now()
        domain.provisioned_at = None
        domain.save(update_fields=[
            "status", "provisioning_attempts", "provisioning_error",
            "next_provision_at", "provisioned_at",
        ])
        messages.success(request, "DNS verified. Automatic HTTPS provisioning has been queued.")
    else:
        messages.error(request, f"CNAME was not found yet. It must point to {settings.CUSTOM_DOMAIN_CNAME_TARGET}.")
    return redirect("domain_setup", pk=pk, domain_pk=domain.pk)

def public_asset(request, page_slug, path):
    page = get_object_or_404(LandingPage, slug=page_slug, is_published=True)
    if not page.published_version or not page.published_version.artifact_path: raise Http404
    try: target = serve_file_path(page.published_version, path)
    except FileNotFoundError: raise Http404
    if not target.is_file(): raise Http404
    return FileResponse(target.open("rb"), content_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream")

def public_host_asset(request, path):
    if request.is_manager_host:
        raise Http404
    domain = Domain.objects.filter(
        hostname=request.site_host, status=Domain.STATUS_VERIFIED,
    ).first()
    if domain:
        clean_path = path.strip("/")
        route_path, separator, asset_path = clean_path.partition("/")
        route = DomainRoute.objects.filter(domain=domain, path=route_path).select_related(
            "page__published_version",
        ).first()
        if route:
            if not separator:
                if not path.endswith("/"):
                    return redirect(f"/{route.path}/", permanent=True)
                if not route.page.is_published:
                    raise Http404
                return render_public_page(request, route.page, asset_base_url=f"/{route.path}/")
            if not route.page.is_published or not route.page.published_version or not route.page.published_version.artifact_path:
                raise Http404
            try:
                target = serve_file_path(route.page.published_version, asset_path)
            except FileNotFoundError:
                raise Http404
            if not target.is_file():
                raise Http404
            return FileResponse(target.open("rb"), content_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream")
    page = _public_page_for_host(request.site_host)
    if not page or not page.published_version or not page.published_version.artifact_path:
        raise Http404
    try: target = serve_file_path(page.published_version, path)
    except FileNotFoundError: raise Http404
    if not target.is_file(): raise Http404
    return FileResponse(target.open("rb"), content_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream")

def local_public_page(request, slug):
    return render_public_page(request, get_object_or_404(LandingPage, slug=slug, is_published=True), local=True)

def action_redirect(request, page_slug, action_key):
    page = get_object_or_404(LandingPage, slug=page_slug, is_published=True)
    action = get_object_or_404(ActionMapping, page=page, key=action_key, enabled=True)
    if not request.session.session_key: request.session.create()
    consent_cookie = request.COOKIES.get(f"cosmic_ads_consent_{page.pk}")
    if consent_cookie == "granted":
        oppref = request.GET.get("oppref", "")[:2048]
        obref = request.COOKIES.get("__obref", "")[:2048]
        if oppref:
            request.session["openai_oppref"] = oppref
        if obref:
            request.session["openai_obref"] = obref
        request.session["openai_attribution_page_id"] = page.pk
    ActionClick.objects.create(page=page, action=action, session_key=request.session.session_key or "")
    if action.action_type == ActionMapping.ACTION_CHECKOUT:
        return redirect("checkout_start", action_id=action.pk)
    if action.action_type == ActionMapping.ACTION_BOOKING:
        if not settings.BOOKINGS_ENABLED:
            raise Http404
        if action.target_id:
            return redirect("booking_start_id", booking_type_id=action.target_id)
        return redirect("booking_start", slug=action.target_url or action.key)
    if action.action_type in {ActionMapping.ACTION_FORM, ActionMapping.ACTION_EXTERNAL}:
        return redirect(action.target_url)
    raise Http404

def allow_certificate(request):
    domain = request.GET.get("domain", "").lower().rstrip(".")
    allowed_statuses = [Domain.STATUS_PROVISIONING, Domain.STATUS_FAILED, Domain.STATUS_VERIFIED]
    allowed = domain in {settings.MANAGER_HOST, settings.PUBLIC_ROOT_HOST, settings.PREVIEW_HOST} or domain.endswith("." + settings.PUBLIC_ROOT_HOST) or Domain.objects.filter(hostname=domain, status__in=allowed_statuses).exists()
    return HttpResponse("allowed" if allowed else "denied", status=200 if allowed else 403)

