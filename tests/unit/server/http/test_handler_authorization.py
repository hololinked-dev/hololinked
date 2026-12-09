import asyncio

from unittest.mock import MagicMock

from pydantic import PrivateAttr
from testkit.things import OceanOpticsSpectrometer
from tornado.httputil import HTTPHeaders, HTTPServerRequest

from hololinked.server.http import HTTPServer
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


def make_handler(schemes: list[Security], token: str):
    thing = OceanOpticsSpectrometer(id=f"authz-{uuid_hex()}", serial_number="simulation")
    server = HTTPServer(address="127.0.0.1", port=65000, things=[thing], security_schemes=schemes)
    path = f"/{thing.id}/max-intensity"
    rule = next(r for r in server.router.app.wildcard_router.rules if r.matcher.regex.pattern.rstrip("$") == path)
    request = HTTPServerRequest(
        method="GET",
        uri=path,
        headers=HTTPHeaders({"Authorization": f"Bearer {token}"}),
        connection=MagicMock(),
    )
    return rule.target(server.app, request, **rule.target_kwargs)


def test_second_oidc_scheme_authorizes_when_first_denies():
    claims = {"user-token": {"roles": ["user"]}}
    handler = make_handler(
        [FakeOIDC("oidc-admin", ["admin"], claims), FakeOIDC("oidc-user", ["user"], claims)],
        "user-token",
    )

    assert asyncio.run(handler.has_access_control()) is True
    assert handler.get_status() == 200
    assert handler.authenticated_scheme.name == "oidc-user"


def test_first_oidc_scheme_authorizes_when_it_matches():
    claims = {"admin-token": {"roles": ["admin"]}}
    handler = make_handler(
        [FakeOIDC("oidc-admin", ["admin"], claims), FakeOIDC("oidc-user", ["user"], claims)],
        "admin-token",
    )

    assert asyncio.run(handler.has_access_control()) is True
    assert handler.authenticated_scheme.name == "oidc-admin"


def test_valid_token_without_a_granted_role_is_forbidden():
    claims = {"guest-token": {"roles": ["guest"]}}
    handler = make_handler(
        [FakeOIDC("oidc-admin", ["admin"], claims), FakeOIDC("oidc-user", ["user"], claims)],
        "guest-token",
    )

    assert asyncio.run(handler.has_access_control()) is False
    assert handler.get_status() == 403


def test_token_no_scheme_accepts_is_unauthorized():
    claims = {"user-token": {"roles": ["user"]}}
    handler = make_handler([FakeOIDC("oidc-user", ["user"], claims)], "unknown-token")

    assert asyncio.run(handler.has_access_control()) is False
    assert handler.get_status() == 401