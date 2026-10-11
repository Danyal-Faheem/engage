"""AppConfig for the engage.accounts app."""

from django.apps import AppConfig


class AccountsConfig(AppConfig):
    """Configuration for the Accounts application."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.accounts"
    label = "accounts"
