"""Test-only LTI 1.3 platform that launches Engage with real signed id_tokens.

Enabled only with ENGAGE_TEST_FAKE_LMS=1 and DJANGO_DEBUG=1. It exists so the end-to-end suite can
drive the real OIDC login, signature check and Deep Linking response path without an Open edX.
"""
