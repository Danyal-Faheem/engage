"""URL patterns for student organization web views."""

from django.urls import path

from . import views

urlpatterns = [
    path("", views.organization_list, name="organization-list"),
    path("<slug:slug>/", views.organization_detail, name="organization-detail"),
    path("<slug:slug>/join/", views.organization_join, name="organization-join"),
    path("<slug:slug>/leave/", views.organization_leave, name="organization-leave"),
    path(
        "<slug:slug>/associate/",
        views.organization_associate,
        name="organization-associate",
    ),
    path("<slug:slug>/members/", views.organization_members, name="organization-members"),
    path(
        "<slug:slug>/members/<uuid:membership_id>/<str:action>/",
        views.organization_membership_action,
        name="organization-membership-action",
    ),
]
