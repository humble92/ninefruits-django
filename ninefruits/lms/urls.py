"""LMS routes outside the admin: the platform JWKS (original ``lms.jwks``)."""

from __future__ import annotations

from django.urls import path

from .views.jwks import PlatformJwksView

app_name = "lms"

urlpatterns = [path("lms/<str:code>/jwks.json", PlatformJwksView.as_view(), name="jwks")]
