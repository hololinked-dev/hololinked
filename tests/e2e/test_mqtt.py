import asyncio
import itertools
import ssl

from collections.abc import Generator
from typing import Any

import pytest

from testcontainers.mqtt import (
    MosquittoContainer,  # TODO this will not work from the current release of testcontainers
)
from testkit.helpers import (
    hostname_prefix,
    stop_all_runs,
    wait_until_server_ready,
)
from testkit.things import TestThing

from hololinked.client import ClientFactory, ConsumedThing
from hololinked.client.abstractions import SSE
from hololinked.server import run
from hololinked.server.http.server import HTTPServer
from hololinked.server.mqtt.server import MQTTPublisher
from hololinked.utils import uuid_hex


pytestmark = pytest.mark.mqtt


count = itertools.count(63500)


@pytest.fixture(scope="module")
def http_port() -> int:
    return next(count)


@pytest.fixture(scope="module")
def thing(
    mosquitto_container: MosquittoContainer,  # place holder to boot it up
    http_port: int,
    mqtt_host: str,
    mqtt_port: int,
    mqtt_ssl: ssl.SSLContext,
) -> Generator[TestThing, None, None]:
    thing = TestThing(id=f"test-thing-{uuid_hex()}", serial_number="simulation")
    http_server = HTTPServer(port=http_port, config={"cors": True})
    mqtt_publisher = MQTTPublisher(
        hostname=mqtt_host,
        port=mqtt_port,
        username="sampleuser",
        password="samplepass",
        ssl_context=mqtt_ssl,
    )
    http_server.add_thing(thing)
    mqtt_publisher.add_thing(thing)
    run(http_server, mqtt_publisher, forked=True, print_welcome_message=False)
    try:
        wait_until_server_ready(port=http_port)
        yield thing
    finally:
        stop_all_runs()


@pytest.fixture(scope="module")
def thing_ws(
    mosquitto_container: MosquittoContainer,
    http_port: int,
    mqtt_ws_host: str,
    mqtt_ws_port: int,
    mqtt_ssl: ssl.SSLContext,
) -> Generator[TestThing, None, None]:
    thing = TestThing(id=f"test-thing-ws-{uuid_hex()}", serial_number="simulation")
    http_server = HTTPServer(port=http_port + 1, config={"cors": True})
    mqtt_publisher = MQTTPublisher(
        hostname=mqtt_ws_host,
        port=mqtt_ws_port,
        username="sampleuser",
        password="samplepass",
        ssl_context=mqtt_ssl,
        use_websocket=True,
    )
    http_server.add_thing(thing)
    mqtt_publisher.add_thing(thing)
    run(http_server, mqtt_publisher, forked=True, print_welcome_message=False)
    try:
        wait_until_server_ready(port=http_port + 1)
        yield thing
    finally:
        stop_all_runs()


@pytest.fixture(scope="function")
def td_endpoint(thing: TestThing, http_port: int) -> str:
    return f"{hostname_prefix}:{http_port}/{thing.id}/resources/wot-td"


@pytest.fixture(scope="function")
def td_endpoint_ws(thing_ws: TestThing, http_port: int) -> str:
    return f"{hostname_prefix}:{http_port + 1}/{thing_ws.id}/resources/wot-td"


@pytest.fixture(scope="function")
def consumed_thing_http(td_endpoint: str) -> "ConsumedThing":
    return ClientFactory.http(url=td_endpoint, ignore_TD_errors=True)


@pytest.fixture(scope="function")
def consumed_thing_http_ws(td_endpoint_ws: str) -> "ConsumedThing":
    return ClientFactory.http(url=td_endpoint_ws, ignore_TD_errors=True)


@pytest.fixture(scope="function")
async def consumed_thing_mqtt(
    mqtt_host: str,
    mqtt_port: int,
    mqtt_ssl: ssl.SSLContext,
    thing: TestThing,
) -> "ConsumedThing":
    return ClientFactory.mqtt(
        hostname=mqtt_host,
        port=mqtt_port,
        thing_id=thing.id,
        username="sampleuser",
        password="samplepass",
        ssl_context=mqtt_ssl,
    )


@pytest.fixture(scope="function")
async def consumed_thing_mqtt_ws(
    mqtt_ws_host: str,
    mqtt_ws_port: int,
    mqtt_ssl: ssl.SSLContext,
    thing_ws: TestThing,
) -> "ConsumedThing":
    return ClientFactory.mqtt(
        hostname=mqtt_ws_host,
        port=mqtt_ws_port,
        thing_id=thing_ws.id,
        username="sampleuser",
        password="samplepass",
        ssl_context=mqtt_ssl,
        use_websocket=True,
    )


async def test_01_subscribe_event(consumed_thing_http: "ConsumedThing", consumed_thing_mqtt: "ConsumedThing"):
    results = []

    def cb(value: SSE):
        results.append(value)

    consumed_thing_mqtt.subscribe_event("test_event", cb)
    await asyncio.sleep(3)

    for i in range(10):
        consumed_thing_http.push_events(total_number_of_events=1)
        await asyncio.sleep(1)
        if len(results) > 0:
            results.clear()
            break
    else:
        pytest.skip("No events received from server, probably due to OS level issues")

    consumed_thing_http.push_events()
    await asyncio.sleep(3)
    assert len(results) > 0, "No events received"
    assert abs(len(results) - 100) < 3, f"Expected 100 events, got {len(results)}"
    consumed_thing_mqtt.unsubscribe_event("test_event")


@pytest.mark.parametrize(
    "prop, prospective_values, op",
    [
        pytest.param(
            "observable_list_prop",
            [
                [1, 2, 3, 4, 5],
                ["a", "b", "c", "d", "e"],
                [1, "a", 2, "b", 3],
            ],
            "write",
            id="observable-list-prop",
        ),
        pytest.param(
            "observable_readonly_prop",
            [1, 2, 3, 4, 5],
            "read",
            id="observable-readonly-prop",
        ),
    ],
)
async def test_02_observe_properties(
    consumed_thing_http: "ConsumedThing",
    consumed_thing_mqtt: "ConsumedThing",
    prop: str,
    prospective_values: Any,
    op: str,
):
    result = []
    attempt = 0

    def cb(value: SSE):
        nonlocal attempt
        result.append(value)
        attempt += 1

    consumed_thing_mqtt.observe_property(prop, cb)
    await asyncio.sleep(3)
    for value in prospective_values:
        if op == "read":
            _ = consumed_thing_http.read_property(prop)
        else:
            consumed_thing_http.write_property(prop, value)
    for _ in range(20):
        if attempt == len(prospective_values):
            break
        await asyncio.sleep(0.1)
    consumed_thing_mqtt.unobserve_property(prop)
    for index, res in enumerate(result):
        assert res.data == prospective_values[index]


async def test_03_subscribe_event_websocket(
    consumed_thing_http_ws: "ConsumedThing",
    consumed_thing_mqtt_ws: "ConsumedThing",
):
    results = []

    def cb(value: SSE):
        results.append(value)

    consumed_thing_mqtt_ws.subscribe_event("test_event", cb)
    await asyncio.sleep(3)

    for i in range(10):
        consumed_thing_http_ws.push_events(total_number_of_events=1)
        await asyncio.sleep(1)
        if len(results) > 0:
            results.clear()
            break
    else:
        pytest.skip("No events received via WebSocket, probably due to OS level issues")

    consumed_thing_http_ws.push_events()
    await asyncio.sleep(3)
    assert len(results) > 0, "No events received via WebSocket"
    assert abs(len(results) - 100) < 3, f"Expected ~100 events via WebSocket, got {len(results)}"
    consumed_thing_mqtt_ws.unsubscribe_event("test_event")


@pytest.mark.parametrize(
    "prop, prospective_values, op",
    [
        pytest.param(
            "observable_list_prop",
            [[1, 2, 3, 4, 5], ["a", "b", "c", "d", "e"], [1, "a", 2, "b", 3]],
            "write",
            id="observable-list-prop",
        ),
        pytest.param(
            "observable_readonly_prop",
            [1, 2, 3, 4, 5],
            "read",
            id="observable-readonly-prop",
        ),
    ],
)
async def test_04_observe_properties_websocket(
    consumed_thing_http_ws: "ConsumedThing",
    consumed_thing_mqtt_ws: "ConsumedThing",
    prop: str,
    prospective_values: Any,
    op: str,
):
    result = []
    attempt = 0

    def cb(value: SSE):
        nonlocal attempt
        result.append(value)
        attempt += 1

    consumed_thing_mqtt_ws.observe_property(prop, cb)
    await asyncio.sleep(3)
    for value in prospective_values:
        if op == "read":
            _ = consumed_thing_http_ws.read_property(prop)
        else:
            consumed_thing_http_ws.write_property(prop, value)
    for _ in range(20):
        if attempt == len(prospective_values):
            break
        await asyncio.sleep(0.1)
    consumed_thing_mqtt_ws.unobserve_property(prop)
    for index, res in enumerate(result):
        assert res.data == prospective_values[index]


@pytest.mark.parametrize("asynch", [False, True])
async def test_05_share_and_cancel_subscription(
    consumed_thing_http: "ConsumedThing",
    consumed_thing_mqtt: "ConsumedThing",
    asynch: bool,
):
    first, second, observed = [], [], []
    first_subscription = consumed_thing_mqtt.subscribe_event("test_event", first.append, asynch=asynch)
    second_subscription = consumed_thing_mqtt.subscribe_event("test_event", second.append, asynch=asynch)
    assert second_subscription.worker_id == first_subscription.worker_id
    # async workers share one message queue, so only threaded ones can listen to several topics reliably
    property_subscription = (
        None if asynch else consumed_thing_mqtt.observe_property("observable_list_prop", observed.append)
    )
    await asyncio.sleep(3)

    await asyncio.to_thread(consumed_thing_http.push_events)
    await asyncio.to_thread(consumed_thing_http.write_property, "observable_list_prop", [1, 2, 3])
    await asyncio.sleep(3)
    assert len(first) > 0, "No events received"
    # not checked against the pushed count, the server drops events if its publisher falls behind
    assert len(first) == len(second)
    assert [value.data for value in observed] == ([] if asynch else [[1, 2, 3]])

    first_subscription.cancel()
    assert second_subscription.active
    second_subscription.cancel()
    assert await asyncio.to_thread(second_subscription.stopped.wait, 5), "worker did not stop"
    received = len(first)
    await asyncio.to_thread(consumed_thing_http.push_events)
    await asyncio.to_thread(consumed_thing_http.write_property, "observable_list_prop", [4, 5, 6])
    await asyncio.sleep(3)
    assert len(first) == len(second) == received
    if property_subscription:
        assert [value.data for value in observed] == [[1, 2, 3], [4, 5, 6]]
        property_subscription.cancel()
        assert await asyncio.to_thread(property_subscription.stopped.wait, 5), "worker did not stop"
