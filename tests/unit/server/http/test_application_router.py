import pytest

from testkit.things import OceanOpticsSpectrometer

from hololinked.server.http import HTTPServer
from hololinked.server.http.handlers import ActionHandler, EventHandler, PropertyHandler
from hololinked.utils import uuid_hex


class OverridingPropertyHandler(PropertyHandler):
    pass


class OverridingActionHandler(ActionHandler):
    pass


class OverridingEventHandler(EventHandler):
    pass


@pytest.fixture
def served() -> tuple[HTTPServer, OceanOpticsSpectrometer]:
    thing = OceanOpticsSpectrometer(id=f"router-{uuid_hex()}", serial_number="simulation")
    server = HTTPServer(address="127.0.0.1", port=65000, things=[thing])
    return server, thing


def all_rules(server: HTTPServer) -> list:
    return server.router.app.wildcard_router.rules


def rules_at(server: HTTPServer, path: str) -> list:
    return [rule for rule in all_rules(server) if rule.matcher.regex.pattern.rstrip("$") == path]


def resource_at(server: HTTPServer, path: str):
    return rules_at(server, path)[0].target_kwargs["resource"]


def test_property_route_is_replaced(served):
    server, thing = served
    path = f"/{thing.id}/max-intensity"
    resource = resource_at(server, path)

    with pytest.warns(UserWarning):
        server.add_property(URL_path=path, property=resource, handler=OverridingPropertyHandler, thing=thing)

    rules = rules_at(server, path)
    assert len(rules) == 1
    assert rules[0].target is OverridingPropertyHandler


def test_action_route_is_replaced(served):
    server, thing = served
    path = f"/{thing.id}/test-echo"
    resource = resource_at(server, path)

    with pytest.warns(UserWarning):
        server.add_action(URL_path=path, action=resource, handler=OverridingActionHandler, thing=thing)

    rules = rules_at(server, path)
    assert len(rules) == 1
    assert rules[0].target is OverridingActionHandler


def test_replacing_change_event_keeps_property_route(served):
    server, thing = served
    property_path = f"/{thing.id}/integration-time"
    event_path = f"{property_path}/change-event"
    resource = resource_at(server, event_path)
    rule_count = len(all_rules(server))

    with pytest.warns(UserWarning):
        server.add_event(URL_path=event_path, event=resource, handler=OverridingEventHandler, thing=thing)

    event_rules = rules_at(server, event_path)
    assert len(event_rules) == 1
    assert event_rules[0].target is OverridingEventHandler
    property_rules = rules_at(server, property_path)
    assert len(property_rules) == 1
    assert property_rules[0].target is PropertyHandler
    assert len(all_rules(server)) == rule_count


def test_pending_rule_is_replaced():
    server = HTTPServer(address="127.0.0.1", port=65001)
    server.add_property("/max-intensity", OceanOpticsSpectrometer.max_intensity)

    with pytest.warns(UserWarning):
        server.add_property(
            "/max-intensity",
            OceanOpticsSpectrometer.last_intensity,
            handler=OverridingPropertyHandler,
        )

    pending = [rule for rule in server.router._pending_rules if rule[0] == "/max-intensity"]
    assert len(pending) == 1
    assert pending[0][1] is OverridingPropertyHandler


def test_replacing_an_observable_property_route_keeps_its_href(served):
    server, thing = served
    path = f"/{thing.id}/integration-time"
    resource = resource_at(server, path)

    with pytest.warns(UserWarning):
        server.add_property(URL_path=path, property=resource, handler=OverridingPropertyHandler, thing=thing)

    href = server.router.get_href_for_affordance(resource, use_localhost=True)
    assert href.endswith(path)
    assert rules_at(server, path)[0].target is OverridingPropertyHandler
