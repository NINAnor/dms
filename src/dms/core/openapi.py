def prioritize_bearer_security(result, **kwargs):
    """List bearer and OAuth security choices before cookie-based choices."""
    security_schemes = result.get("components", {}).get("securitySchemes", {})

    def is_bearer(requirement):
        return any(
            security_schemes.get(name, {}).get("type") == "oauth2"
            or (
                security_schemes.get(name, {}).get("type") == "http"
                and security_schemes.get(name, {}).get("scheme", "").lower() == "bearer"
            )
            for name in requirement
        )

    for path_item in result.get("paths", {}).values():
        for operation in path_item.values():
            if isinstance(operation, dict) and isinstance(
                operation.get("security"), list
            ):
                operation["security"].sort(
                    key=lambda requirement: not is_bearer(requirement)
                )

    return result
