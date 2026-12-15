import asyncio

import pytest
import structlog

from testkit.things import OceanOpticsSpectrometer

from hololinked.server.http import HTTPServer
from hololinked.server.http.services import ThingDescriptionService
from hololinked.server.security import Argon2BasicSecurity
from hololinked.utils import uuid_hex


def basic(name: str, description: str = "HTTP Basic Authentication") -> Argon2BasicSecurity:
    return Argon2BasicSecurity(username="user", password="password", name=name, description=description)


def make_server(*schemes: Argon2BasicSecurity) -> tuple[HTTPServer, OceanOpticsSpectrometer]:
    thing = OceanOpticsSpectrometer(id=f"td-{uuid_hex()}", serial_number="simulation")
    server = HTTPServer(address="127.0.0.1", port=65000, things=[thing], security_schemes=list(schemes) or None)
    return server, thing


def resource_at(server: HTTPServer, path: str):
    rules = server.router.app.wildcard_router.rules
    rule = next(r for r in rules if r.matcher.regex.pattern.rstrip("$") == path)
    return rule.target_kwargs["resource"]


def generate_td(server: HTTPServer, thing: OceanOpticsSpectrometer) -> dict:
    service = ThingDescriptionService(
        resource=resource_at(server, f"/{thing.id}/max-intensity"),
        logger=structlog.get_logger(),
        config=server.config,
        server=server,
        thing=thing,
    )
    return asyncio.run(service.generate(ignore_errors=True))


def test_overriding_property_security_is_set_on_all_its_forms():
    server, thing = make_server(basic("server-basic"))
    path = f"/{thing.id}/integration-time"
    with pytest.warns(UserWarning):
        server.add_property(
            URL_path=path,
            property=resource_at(server, path),
            security_schemes=[basic("admin-basic")],
            override_default_security=True,
            thing=thing,
        )

    td = generate_td(server, thing)

    forms = td["properties"]["integration_time"]["forms"]
    assert forms
    assert all(form["security"] == ["admin-basic"] for form in forms)
    assert td["security"] == ["server-basic"]
    assert set(td["securityDefinitions"]) == {"server-basic", "admin-basic"}
    neighbour_forms = td["properties"]["max_intensity"]["forms"]
    assert neighbour_forms
    assert all("security" not in form for form in neighbour_forms)


def test_endpoint_security_without_override_lists_the_server_schemes_too():
    server, thing = make_server(basic("server-basic"))
    path = f"/{thing.id}/test-echo"
    with pytest.warns(UserWarning):
        server.add_action(
            URL_path=path,
            action=resource_at(server, path),
            security_schemes=[basic("admin-basic")],
            thing=thing,
        )

    td = generate_td(server, thing)

    forms = td["actions"]["test_echo"]["forms"]
    assert forms
    assert all(form["security"] == ["server-basic", "admin-basic"] for form in forms)


def test_endpoint_scheme_is_defined_when_the_server_has_no_security():
    server, thing = make_server()
    path = f"/{thing.id}/test-echo"
    with pytest.warns(UserWarning):
        server.add_action(
            URL_path=path,
            action=resource_at(server, path),
            security_schemes=[basic("admin-basic")],
            override_default_security=True,
            thing=thing,
        )

    td = generate_td(server, thing)

    assert td["security"] == ["nosec"]
    assert set(td["securityDefinitions"]) == {"nosec", "admin-basic"}
    assert all(form["security"] == ["admin-basic"] for form in td["actions"]["test_echo"]["forms"])


def test_different_schemes_under_one_name_are_rejected_at_registration():
    server, thing = make_server(basic("shared", "first"))
    path = f"/{thing.id}/test-echo"

    with pytest.raises(ValueError):
        server.add_action(
            URL_path=path,
            action=resource_at(server, path),
            security_schemes=[basic("shared", "second")],
            override_default_security=True,
            thing=thing,
        )


def test_endpoint_schemes_sharing_a_name_are_rejected_across_endpoints():
    server, thing = make_server()
    action_path = f"/{thing.id}/test-echo"
    property_path = f"/{thing.id}/max-intensity"
    with pytest.warns(UserWarning):
        server.add_action(
            URL_path=action_path,
            action=resource_at(server, action_path),
            security_schemes=[basic("shared", "one")],
            override_default_security=True,
            thing=thing,
        )

    with pytest.raises(ValueError):
        server.add_property(
            URL_path=property_path,
            property=resource_at(server, property_path),
            security_schemes=[basic("shared", "two")],
            override_default_security=True,
            thing=thing,
        )


def test_identical_definitions_under_one_name_are_accepted():
    server, thing = make_server(basic("shared"))
    path = f"/{thing.id}/test-echo"
    with pytest.warns(UserWarning):
        server.add_action(
            URL_path=path,
            action=resource_at(server, path),
            security_schemes=[basic("shared")],
            thing=thing,
        )

    td = generate_td(server, thing)

    assert set(td["securityDefinitions"]) == {"shared"}
