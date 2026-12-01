from drf_spectacular.generators import SchemaGenerator


def test_dataset_operations_list_bearer_security_before_cookie_security():
    schema = SchemaGenerator().get_schema(request=None, public=True)
    security_schemes = schema["components"]["securitySchemes"]
    dataset_operations = [
        operation
        for path, path_item in schema["paths"].items()
        if path.startswith("/api/v1/datasets/")
        for method, operation in path_item.items()
        if method in {"get", "post", "put", "patch", "delete"}
        and operation.get("security")
    ]

    assert dataset_operations
    for operation in dataset_operations:
        first_scheme = next(iter(operation["security"][0]))
        definition = security_schemes[first_scheme]
        assert definition.get("type") == "oauth2" or (
            definition.get("type") == "http"
            and definition.get("scheme", "").lower() == "bearer"
        )

    create_security = schema["paths"]["/api/v1/datasets/"]["post"]["security"]
    available_schemes = {
        name for requirement in create_security for name in requirement
    }
    assert {"cookieAuth", "jwtCookieAuth", "jwtHeaderAuth"} <= available_schemes
