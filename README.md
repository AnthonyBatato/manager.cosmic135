# Cosmic135 Landing Page Manager

A private Django application for building and publishing landing pages, accepting Stripe payments, tracking external checkout clicks, following up with customers, and coordinating Google Calendar bookings.

## What is included

- English/Chinese manager UI with Django authentication, Google OAuth and an owner-managed email allowlist.
- Section-based page builder and validated static ZIP imports with immutable versions, preview, publish and rollback.
- Wildcard campaign hosts, verified custom domains and Caddy-managed HTTPS.
- Stripe-hosted Checkout with signed, idempotent webhook processing.
- Per-page Meta Pixel, Google Ads and OpenAI/ChatGPT Ads tracking with consent controls.
- Tracked SiteGiant/external checkout redirects without falsely treating clicks as payments.
- Opaque continuation links and Celery-powered bilingual email sequences.
- HMAC-signed Cosmic Tools registration completion callbacks.
- Optional multi-host Google Calendar booking. Set `BOOKINGS_ENABLED=1` only for deployments that use it.
- PostgreSQL, Redis, Celery, Celery Beat, Gunicorn, WhiteNoise and Docker Compose.

## First deployment

For the existing Cosmic135 VPS that already runs Nginx and Certbot, follow
[`deploy/VPS_DEPLOYMENT.md`](deploy/VPS_DEPLOYMENT.md). It uses
`docker-compose.server.yml`, joins the shared `inside-network`, and disables the
bundled Caddy service so ports 80/443 remain owned by the central Nginx.

1. Copy `.env.example` to `.env`. Set `DEBUG=0`, generate unique secrets and use a strong PostgreSQL password.
2. Generate the Fernet key used for Google refresh-token encryption:

   ```powershell
   .\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

3. Point `manager.cosmic135.com`, `go.cosmic135.com`, and `*.go.cosmic135.com` at the VPS. Open ports 80 and 443.
4. Start the stack:

   ```bash
   docker compose up -d --build
   docker compose exec web python manage.py bootstrap_app --email owner@example.com
   ```

   The command prompts for the initial password unless `--password` is supplied. Change the example email to the actual owner email.

5. In Google Cloud, add this OAuth redirect URI:

   `https://manager.cosmic135.com/accounts/google/login/callback/`

   Put the client ID and secret in `.env`. Calendar connections use a separate authorization flow at `https://manager.cosmic135.com/bookings/google/callback/` and that URI must also be allowed.

6. In Stripe, create a webhook to:

   `https://manager.cosmic135.com/payments/webhook/stripe/`

   Subscribe to Checkout completion/expiration, asynchronous payment success/failure, charge refund and payment-intent events. Set `STRIPE_MODE=test`, put the sandbox credentials in `STRIPE_TEST_SECRET_KEY` and `STRIPE_TEST_WEBHOOK_SECRET`, then add the sandbox Price ID on the offer in **Payments**. Live credentials and Price IDs are stored separately, so switching modes does not overwrite the test setup.

7. Configure SMTP variables. Google Workspace relay is supported, but any standard SMTP provider works without code changes.

The owner can use Django admin at `/admin/` to manage approved emails, roles, offers, templates, reminder steps, hosts, calendars and booking types. Team-member access is permission-based and can be refined using Django groups.

## Page upload formats

For a self-contained AI-generated page, upload `.html`, `.htm`, or `.txt` directly. The file must contain a complete UTF-8 HTML document. Inline CSS and JavaScript, base64 images, and HTTPS-hosted assets are supported. This is suitable for single-file exports such as `Latest 413.txt`.

For a page with separate image, CSS, JavaScript, or font files, use the ZIP format below.

The archive must have exactly one root `index.html`. All assets must use relative paths. Server-side code, executables, symlinks, nested archives, absolute paths and traversal paths are rejected.

Add action markers to buttons or links:

```html
<a data-lpm-action="checkout">Buy now</a>
<a data-lpm-action="form">Register</a>
<a data-lpm-action="external-checkout">SiteGiant checkout</a>
```

Use a suffix for more than one action of a type, for example `data-lpm-action="checkout:premium"`. Each detected key must be mapped before publication.

## Stripe payment history

Open **Payments** to search captured payments. Manager checkout records appear immediately. With **Charges and Refunds** and **Events** set to **Read** on the live Stripe restricted key, the worker imports the configured live account's captured charges and checks for changes every 15 minutes. Test and live records are kept separate. The account import does not send emails, create registrations, or grant marketing consent.

To run a full import on demand, run `python manage.py sync_stripe_payments --mode live` in the web container. Use `--mode test` to import the configured test account.

## Advertising tracking

Open a landing page and choose **Ads tracking** to configure that page's Meta Pixel ID, Google Ads ID and conversion label, or OpenAI/ChatGPT Ads Pixel ID. Tracking code is injected only into published pages; previews never send advertising events. When consent is required, the public page asks the visitor before loading any advertising SDK.

Meta and Google use browser events for page views, checkout starts and confirmed purchases. OpenAI uses browser events plus a retryable server-side `order_created` event after the Stripe webhook confirms payment. Put the OpenAI Conversions API key in `OPENAI_CONVERSIONS_API_KEY`; it is never stored in the database or exposed to the browser. OpenAI browser and server purchase events share an event ID for deduplication.

## Custom domains and page routes

Connect a hostname such as `x.cosmic135.com`, then add the displayed CNAME at the DNS provider with `go.cosmic135.com` as its value. Once the manager verifies the record, Caddy provisions HTTPS automatically.

One verified hostname can publish multiple pages using routes. For example, assign the landing page to `/landing/` and the post-purchase page to `/thankyou/`. Requests without the final slash are redirected to the canonical trailing-slash URL so relative CSS, JavaScript, fonts, and images resolve under the correct page route. The hostname root continues to display the page that originally connected the domain.

## Cosmic Tools callback

For automatic course/event registration, configure the same random secret in both deployments:

```env
COSMIC_TOOLS_INTEGRATION_SECRET=replace-with-one-long-random-secret
COSMIC_TOOLS_REGISTRATION_API_URL=https://tools.cosmic135.com/integrations/registration-links/
```

In an offer, choose `Form` and enter the numeric **Cosmic Tools course / form ID**. After Stripe confirms payment, the worker asks Cosmic Tools to create one customer-specific registration link. Registration emails are queued only after that link is ready. Stripe and Celery retries are idempotent and cannot create duplicate links for the same journey.

Cosmic Tools retains the `journey_token` with that link, then POSTs JSON to `/api/integrations/forms/completed/` after a successful form submission, with headers:

- `X-Cosmic-Timestamp`: current Unix timestamp
- `X-Cosmic-Signature`: `sha256=` followed by the hex HMAC-SHA256 of `timestamp + "." + raw_request_body`

The body is:

```json
{
  "journey_token": "opaque-token",
  "submission_id": "external-id",
  "event_id": "globally-unique-event-id",
  "completed_at": "2026-09-29T12:00:00Z"
}
```

Both applications must share `COSMIC_TOOLS_INTEGRATION_SECRET`. The callback rejects stale signatures and processes every event ID once. A Python signing example is in `integrations/example_cosmic_tools.py`.

## Operations

- Run tests: `.\.venv\Scripts\python.exe manage.py test`
- Production checks: set production environment values, then run `python manage.py check --deploy`.
- Logs: `docker compose logs -f web worker beat caddy`
- Create migrations: `python manage.py makemigrations`
- Apply migrations: `docker compose exec web python manage.py migrate`

Back up both PostgreSQL and the `published` volume every day to storage outside the VPS. Keep at least 30 daily restore points and test restoration regularly. A database backup without the matching published volume is incomplete. Stripe webhooks and Cosmic Tools callbacks are idempotent, so retrying delivery after recovery is safe.

## SiteGiant limitation

SiteGiant URLs are recorded as outbound clicks only. They do not create payment records or start post-payment reminders. Enable payment automation only after the actual account's webhook/API behavior or underlying Stripe event data has been verified and a dedicated adapter has been added.

## InfiniteSales migration checklist

For each priority page, export the copy, images, downloads, destination URLs and domain mapping before expiry. Rebuild or import it, map all actions, test on a temporary `*.go.cosmic135.com` hostname, and complete a Stripe test purchase through the email and registration/booking flow. Keep the previous page available until one successful production transaction is confirmed.
