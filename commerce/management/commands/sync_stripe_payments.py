from django.core.management.base import BaseCommand, CommandError

from commerce.payment_history import stripe_key, sync_payment_history


class Command(BaseCommand):
    help = "Import all captured Stripe charges without sending emails or creating registration journeys."

    def add_arguments(self, parser):
        parser.add_argument("--mode", choices=("live", "test"), default="live")

    def handle(self, *args, **options):
        mode = options["mode"]
        if not stripe_key(mode):
            raise CommandError(f"No Stripe API key is configured for {mode} mode.")
        count = sync_payment_history(mode, full=True)
        self.stdout.write(self.style.SUCCESS(f"Processed {count} captured {mode} Stripe charges."))
