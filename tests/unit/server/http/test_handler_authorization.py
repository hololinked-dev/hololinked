import asyncio

from unittest.mock import MagicMock

import pytest

from pydantic import PrivateAttr
from testkit.things import OceanOpticsSpectrometer
from tornado.httputil import HTTPHeaders, HTTPServerRequest

from hololinked.server.http import HTTPServer
from hololinked.server.http.handlers import PropertyHandler
from hololinked.server.security import OIDCSecurity, Security
from hololinked.utils import uuid_hex


class FakeOIDC(OIDCSecurity):
    _claims: dict = PrivateAttr(default_factory=dict)

    def __init__(self, name: str, allowed_roles: list[str], claims: dict[str, dict]) -> None:
        Security.__init__(
            self,
            issuer="https://issuer.test",
            audience="test",
            algorithms=["RS256"],
            verify_ssl=True,
            allowed_roles=allowed_roles,
            role_claim_paths=["roles"],
            name=name,
            description="fake OIDC scheme",
        )
        self._claims = claims

    def userinfo(self, jwt_token: str) -> dict:
        return self._claims[jwt_token]


def make_server(schemes: list[Security]) -> tuple[HTTPServer, OceanOpticsSpectrometer]:
    thing = OceanOpticsSpectrometer(id=f"authz-{uuid_hex()}", serial_number="simulation")
    server = HTTPServer(address="127.0.0.1", port=65000, things=[thing], security_schemes=schemes or None)
    return server, thing


def rule_at(server: HTTPServer, path: str):
    rules = server.router.app.wildcard_router.rules
    return next(rule for rule in rules if rule.matcher.regex.pattern.rstrip("$") == path)


def resource_at(server: HTTPServer, path: str):
    return rule_at(server, path).target_kwargs["resource"]


def handler_at(server: HTTPServer, path: str, token: str):
    rule = rule_at(server, path)
    request = HTTPServerRequest(
        method="GET",
        uri=path,
        headers=HTTPHeaders({"Authorization": f"Bearer {token}"}),
        connection=MagicMock(),
    )
    return rule.target(server.app, request, **rule.target_kwargs)


def test_second_oidc_scheme_authorizes_when_first_denies():
    claims = {"user-token": {"roles": ["user"]}}
    server, thing = make_server([FakeOIDC("oidc-admin", ["admin"], claims), FakeOIDC("oidc-user", ["user"], claims)])
    handler = handler_at(server, f"/{thing.id}/max-intensity", "user-token")

    assert asyncio.run(handler.has_access_control()) is True
    assert handler.get_status() == 200
    assert handler.authenticated_scheme.name == "oidc-user"


def test_first_oidc_scheme_authorizes_when_it_matches():
    claims = {"admin-token": {"roles": ["admin"]}}
    server, thing = make_server([FakeOIDC("oidc-admin", ["admin"], claims), FakeOIDC("oidc-user", ["user"], claims)])
    handler = handler_at(server, f"/{thing.id}/max-intensity", "admin-token")

    assert asyncio.run(handler.has_access_control()) is True
    assert handler.authenticated_scheme.name == "oidc-admin"


def test_valid_token_without_a_granted_role_is_forbidden():
    claims = {"guest-token": {"roles": ["guest"]}}
    server, thing = make_server([FakeOIDC("oidc-admin", ["admin"], claims), FakeOIDC("oidc-user", ["user"], claims)])
    handler = handler_at(server, f"/{thing.id}/max-intensity", "guest-token")

    assert asyncio.run(handler.has_access_control()) is False
    assert handler.get_status() == 403


def test_token_no_scheme_accepts_is_unauthorized():
    claims = {"user-token": {"roles": ["user"]}}
    server, thing = make_server([FakeOIDC("oidc-user", ["user"], claims)])
    handler = handler_at(server, f"/{thing.id}/max-intensity", "unknown-token")

    assert asyncio.run(handler.has_access_control()) is False
    assert handler.get_status() == 401


def test_override_without_schemes_raises():
    server, thing = make_server([])
    prop = resource_at(server, f"/{thing.id}/max-intensity")
    action = resource_at(server, f"/{thing.id}/test-echo")
    event = resource_at(server, f"/{thing.id}/intensity-measurement-event")

    with pytest.raises(ValueError):
        server.add_property(
            URL_path=f"/{thing.id}/max-intensity",
            property=prop,
            override_default_security=True,
            thing=thing,
        )
    with pytest.raises(ValueError):
        server.add_action(
            URL_path=f"/{thing.id}/test-echo",
            action=action,
            override_default_security=True,
            thing=thing,
        )
    with pytest.raises(ValueError):
        server.add_event(
            URL_path=f"/{thing.id}/intensity-measurement-event",
            event=event,
            override_default_security=True,
            thing=thing,
        )


def test_endpoint_schemes_are_merged_or_overriding():
    claims = {"user-token": {"roles": ["user"]}}
    server, thing = make_server([FakeOIDC("oidc-server", ["user"], claims)])
    merged_path = f"/{thing.id}/max-intensity"
    overriding_path = f"/{thing.id}/test-echo"
    untouched_path = f"/{thing.id}/pixel-count"

    with pytest.warns(UserWarning):
        server.add_property(
            URL_path=merged_path,
            property=resource_at(server, merged_path),
            security_schemes=[FakeOIDC("oidc-admin", ["admin"], claims)],
            thing=thing,
        )
    with pytest.warns(UserWarning):
        server.add_action(
            URL_path=overriding_path,
            action=resource_at(server, overriding_path),
            security_schemes=[FakeOIDC("oidc-admin", ["admin"], claims)],
            override_default_security=True,
            thing=thing,
        )

    merged = rule_at(server, merged_path).target_kwargs["security_schemes"]
    assert [scheme.name for scheme in merged] == ["oidc-server", "oidc-admin"]
    overriding = rule_at(server, overriding_path).target_kwargs["security_schemes"]
    assert [scheme.name for scheme in overriding] == ["oidc-admin"]
    assert "security_schemes" not in rule_at(server, untouched_path).target_kwargs


def test_overridden_endpoint_rejects_what_the_server_scheme_accepts():
    claims = {"user-token": {"roles": ["user"]}, "admin-token": {"roles": ["admin"]}}
    server, thing = make_server([FakeOIDC("oidc-user", ["user"], claims)])
    protected = f"/{thing.id}/max-intensity"
    neighbour = f"/{thing.id}/pixel-count"

    with pytest.warns(UserWarning):
        server.add_property(
            URL_path=protected,
            property=resource_at(server, protected),
            security_schemes=[FakeOIDC("oidc-admin", ["admin"], claims)],
            override_default_security=True,
            thing=thing,
        )

    denied = handler_at(server, protected, "user-token")
    assert asyncio.run(denied.has_access_control()) is False
    assert denied.get_status() == 403
    allowed = handler_at(server, protected, "admin-token")
    assert asyncio.run(allowed.has_access_control()) is True
    open_to_users = handler_at(server, neighbour, "user-token")
    assert asyncio.run(open_to_users.has_access_control()) is True


def test_endpoint_scheme_without_override_keeps_server_access():
    claims = {"user-token": {"roles": ["user"]}}
    server, thing = make_server([FakeOIDC("oidc-user", ["user"], claims)])
    path = f"/{thing.id}/max-intensity"

    with pytest.warns(UserWarning):
        server.add_property(
            URL_path=path,
            property=resource_at(server, path),
            security_schemes=[FakeOIDC("oidc-admin", ["admin"], claims)],
            thing=thing,
        )

    handler = handler_at(server, path, "user-token")
    assert asyncio.run(handler.has_access_control()) is True
    assert handler.authenticated_scheme.name == "oidc-user"


class LegacyPropertyHandler(PropertyHandler):
    def initialize(self, resource, config, logger, thing, metadata=None):  # ty: ignore[invalid-method-override]
        super().initialize(resource, config, logger, thing, metadata)


def test_property_security_applies_to_its_change_event_route():
    claims = {"user-token": {"roles": ["user"]}}
    server, thing = make_server([FakeOIDC("oidc-user", ["user"], claims)])
    property_path = f"/{thing.id}/integration-time"
    event_path = f"{property_path}/change-event"
    neighbour_event_path = f"/{thing.id}/trigger-mode/change-event"

    with pytest.warns(UserWarning):
        server.add_property(
            URL_path=property_path,
            property=resource_at(server, property_path),
            security_schemes=[FakeOIDC("oidc-admin", ["admin"], claims)],
            override_default_security=True,
            thing=thing,
        )

    schemes = rule_at(server, event_path).target_kwargs["security_schemes"]
    assert [scheme.name for scheme in schemes] == ["oidc-admin"]
    assert "security_schemes" not in rule_at(server, neighbour_event_path).target_kwargs


def test_handler_without_security_support_is_rejected():
    server, thing = make_server([])
    path = f"/{thing.id}/max-intensity"

    with pytest.raises(TypeError):
        server.add_property(
            URL_path=path,
            property=resource_at(server, path),
            handler=LegacyPropertyHandler,
            security_schemes=[FakeOIDC("oidc-admin", ["admin"], {})],
            thing=thing,
        )


def test_handler_without_security_support_still_works_without_endpoint_schemes():
    server, thing = make_server([])
    path = f"/{thing.id}/max-intensity"

    with pytest.warns(UserWarning):
        server.add_property(
            URL_path=path,
            property=resource_at(server, path),
            handler=LegacyPropertyHandler,
            thing=thing,
        )

    assert rule_at(server, path).target is LegacyPropertyHandler


def make_protected_server():
    claims = {
        "user-token": {"roles": ["user"]},
        "admin-token": {"roles": ["user", "admin"]},
    }
    server, thing = make_server([FakeOIDC("oidc-user", ["user"], claims)])
    path = f"/{thing.id}/max-intensity"
    with pytest.warns(UserWarning):
        server.add_property(
            URL_path=path,
            property=resource_at(server, path),
            security_schemes=[FakeOIDC("oidc-admin", ["admin"], claims)],
            override_default_security=True,
            thing=thing,
        )
    return server, thing


def properties_handler(server, thing, query: str, token: str, method: str = "GET", body: bytes = b""):
    path = f"/{thing.id}/properties"
    rule = rule_at(server, path)
    headers = {"Authorization": f"Bearer {token}"}
    if body:
        headers["Content-Type"] = "application/json"
    request = HTTPServerRequest(
        method=method,
        uri=f"{path}{query}",
        headers=HTTPHeaders(headers),
        body=body,
        connection=MagicMock(),
    )
    return rule.target(server.app, request, **rule.target_kwargs)


def test_multiple_properties_read_is_forbidden_when_one_property_needs_more():
    server, thing = make_protected_server()
    handler = properties_handler(server, thing, "?names=max_intensity,integration_time", "user-token")

    assert asyncio.run(handler.is_property_access_allowed(write=False)) is False
    assert handler.get_status() == 403


def test_multiple_properties_read_of_open_properties_is_allowed():
    server, thing = make_protected_server()
    handler = properties_handler(server, thing, "?names=integration_time", "user-token")

    assert asyncio.run(handler.is_property_access_allowed(write=False)) is True


def test_reading_all_properties_is_forbidden_when_one_property_needs_more():
    server, thing = make_protected_server()
    handler = properties_handler(server, thing, "", "user-token")

    assert asyncio.run(handler.is_property_access_allowed(write=False)) is False
    assert handler.get_status() == 403


def test_multiple_properties_read_is_allowed_with_the_required_scheme():
    server, thing = make_protected_server()
    handler = properties_handler(server, thing, "?names=max_intensity,integration_time", "admin-token")

    assert asyncio.run(handler.is_property_access_allowed(write=False)) is True


def test_multiple_properties_write_is_forbidden_when_one_property_needs_more():
    server, thing = make_protected_server()
    handler = properties_handler(
        server,
        thing,
        "",
        "user-token",
        method="PUT",
        body=b'{"max_intensity": 1, "integration_time": 2}',
    )

    assert asyncio.run(handler.is_property_access_allowed(write=True)) is False
    assert handler.get_status() == 403


def test_no_block_reply_fetch_skips_the_property_check():
    server, thing = make_protected_server()
    handler = properties_handler(server, thing, "?messageID=abc123", "user-token")

    assert asyncio.run(handler.is_property_access_allowed(write=False)) is True
