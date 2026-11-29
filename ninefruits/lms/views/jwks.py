"""The public key a platform verifies our client assertions with (original
``PlatformJwksController``, ``/lms/{code}/jwks.json``): the D2L Brightspace JWKS URL. Public by
nature, rate limited like the original ``throttle:60,1``; only platforms whose driver signs
assertions have one."""

from __future__ import annotations

from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.views import View
from django_ratelimit.core import is_ratelimited

from ninefruits.lms.connectors.brightspace import jwks
from ninefruits.lms.enums import LmsDriver
from ninefruits.lms.models import LmsPlatform

RATE = "60/m"


class PlatformJwksView(View):
    def get(self, request: HttpRequest, code: str) -> HttpResponse:
        if is_ratelimited(request, group="lms.jwks", key="ip", rate=RATE, increment=True):
            return HttpResponse(status=429)
        platform = LmsPlatform.objects.filter(code=code, driver=LmsDriver.BRIGHTSPACE).first()
        keys = jwks(platform) if platform is not None else None
        if keys is None:
            raise Http404
        response = JsonResponse(keys)
        response["Cache-Control"] = "public, max-age=300"
        return response
