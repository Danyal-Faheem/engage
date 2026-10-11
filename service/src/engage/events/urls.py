"""URL patterns for campus event web views and calendar feeds."""

from django.urls import path

from . import views

urlpatterns = [
    path("", views.event_list, name="event-list"),
    path("<uuid:event_id>/", views.event_detail, name="event-detail"),
    path("<uuid:event_id>/register/", views.event_register, name="event-register"),
    path("<uuid:event_id>/unregister/", views.event_unregister, name="event-unregister"),
    path("<uuid:event_id>/associate/", views.event_associate, name="event-associate"),
    path("<uuid:event_id>/calendar.ics", views.event_ical, name="event-ical"),
]
