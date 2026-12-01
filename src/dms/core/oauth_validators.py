from oauth2_provider.oauth2_validators import OAuth2Validator


class NINADMSOAuth2Validator(OAuth2Validator):
    oidc_claim_scope = {
        "sub": "openid",
        "name": "profile",
        "preferred_username": "profile",
        "email": "email",
    }

    def get_additional_claims(self):
        return {
            "name": lambda request: self._get_name(request.user),
            "preferred_username": lambda request: request.user.username or None,
            "email": lambda request: request.user.email or None,
        }

    def get_oidc_claims(self, token, token_handler, request):
        claims = super().get_oidc_claims(token, token_handler, request)
        return {claim: value for claim, value in claims.items() if value is not None}

    def get_discovery_claims(self, request):
        return ["sub", "name", "preferred_username", "email"]

    @staticmethod
    def _get_name(user):
        name = " ".join(part for part in (user.first_name, user.last_name) if part)
        return name or None
