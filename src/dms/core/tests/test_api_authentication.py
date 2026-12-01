from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from oauth2_provider.models import AccessToken, Application
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import AccessToken as JWTAccessToken

User = get_user_model()


class AuthenticatedTestView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({"user_id": request.user.pk})


@pytest.mark.django_db
def test_opaque_oauth2_access_token_authenticates_rest_api_request():
    user = User.objects.create_user(
        username="oauth-user", email="oauth-user@example.org"
    )
    application = Application.objects.create(
        name="OAuth test application",
        user=user,
        client_type=Application.CLIENT_CONFIDENTIAL,
        authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
    )
    raw_token = "opaque-oauth-access-token"  # noqa: S105
    AccessToken.objects.create(
        user=user,
        application=application,
        token=raw_token,
        expires=timezone.now() + timedelta(minutes=5),
        scope="openid profile email",
    )

    request = APIRequestFactory().get(
        "/api/auth-test/", HTTP_AUTHORIZATION=f"Bearer {raw_token}"
    )
    response = AuthenticatedTestView.as_view()(request)

    assert response.status_code == 200
    assert response.data == {"user_id": user.pk}


@pytest.mark.django_db
def test_jwt_access_token_still_authenticates_rest_api_request():
    user = User.objects.create_user(username="jwt-user", email="jwt-user@example.org")
    raw_token = str(JWTAccessToken.for_user(user))

    request = APIRequestFactory().get(
        "/api/auth-test/", HTTP_AUTHORIZATION=f"Bearer {raw_token}"
    )
    response = AuthenticatedTestView.as_view()(request)

    assert response.status_code == 200
    assert response.data == {"user_id": user.pk}
