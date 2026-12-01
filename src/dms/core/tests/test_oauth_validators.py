from types import SimpleNamespace

import pytest

from dms.core.oauth_validators import NINADMSOAuth2Validator


def _oidc_request(user, scopes):
    return SimpleNamespace(user=user, scopes=scopes, claims={})


@pytest.mark.parametrize(
    ("scopes", "expected"),
    [
        (
            ["openid", "profile", "email"],
            {
                "sub": "42",
                "name": "Ada Lovelace",
                "preferred_username": "ada",
                "email": "ada@example.org",
            },
        ),
        (
            ["openid", "profile"],
            {"sub": "42", "name": "Ada Lovelace", "preferred_username": "ada"},
        ),
        (
            ["openid", "email"],
            {"sub": "42", "email": "ada@example.org"},
        ),
        (["openid"], {"sub": "42"}),
    ],
)
def test_oidc_claims_are_gated_by_scope(scopes, expected):
    user = SimpleNamespace(
        pk=42,
        first_name="Ada",
        last_name="Lovelace",
        username="ada",
        email="ada@example.org",
    )

    claims = NINADMSOAuth2Validator().get_oidc_claims(
        token=None,
        token_handler=None,
        request=_oidc_request(user, scopes),
    )

    assert claims == expected


def test_empty_profile_fields_and_email_are_not_issued():
    user = SimpleNamespace(pk=42, first_name="", last_name="", username="", email=None)

    claims = NINADMSOAuth2Validator().get_oidc_claims(
        token=None,
        token_handler=None,
        request=_oidc_request(user, ["openid", "profile", "email"]),
    )

    assert claims == {"sub": "42"}


def test_profile_claims_are_advertised_in_discovery():
    claims = NINADMSOAuth2Validator().get_discovery_claims(request=None)

    assert claims == ["sub", "name", "preferred_username", "email"]
