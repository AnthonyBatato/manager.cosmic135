from django.contrib import admin
from django.conf import settings
from .models import CalendarConnection, Host, WorkingHours, TimeOff, BookingType, SlotHold, Booking
if settings.BOOKINGS_ENABLED:
    admin.site.register([CalendarConnection, Host, WorkingHours, TimeOff, BookingType, SlotHold, Booking])

