import itertools
import ssl
import time

from collections.abc import Generator

import pytest

from testcontainers.mqtt import (
    MosquittoContainer,  # TODO this will not work from the current release of testcontainers
)
from testkit.helpers import stop_all_runs, wait_until_server_ready
from testkit.things import TestThing

from hololinked.client import ClientFactory, ConsumedThing
from hololinked.server import run
from hololinked.server.http.server import HTTPServer
from hololinked.server.mqtt.server import MQTTPublisher
from hololinked.server.zmq.server import ZMQServer
from hololinked.utils import uuid_hex


pytestmark = pytest.mark.mqtt


count = itertools.count(64000)


@pytest.fixture(scope="module")
def http_port() -> int:
    global count
    return next(count)


@pytest.fixture(scope="module")
def zmq_tcp_port() -> int:
    global count
    return next(count)


@pytest.fixture(scope="module")
def thing1() -> TestThing:
    return TestThing(id=f"test-thing-{uuid_hex()}")


@pytest.fixture(scope="module")
def thing2() -> TestThing:
    return TestThing(id=f"test-thing-{uuid_hex()}", serial_number="simulation")


@pytest.fixture(scope="module")
def things(
    mosquitto_container: MosquittoContainer,  # place holder to boot it up
    thing1: TestThing,
    thing2: TestThing,
    http_port: int,
    zmq_tcp_port: int,
    mqtt_host: str,
    mqtt_port: int,
    mqtt_ssl: ssl.SSLContext,
) -> Generator[TestThing, None, None]:
    http_server = HTTPServer(port=http_port, config=dict(cors=True))
    zmq_server = ZMQServer(id="test-zmq-server", access_points=["IPC", f"tcp://*:{zmq_tcp_port}"])

    mqtt_publisher = MQTTPublisher(
        hostname=mqtt_host,
        port=mqtt_port,
        username="sampleuser",
        password="samplepass",
        ssl_context=mqtt_ssl,
    )
    http_server.add_thing(thing1)
    http_server.add_thing(thing2)
    mqtt_publisher.add_thing(thing1)
    mqtt_publisher.add_thing(thing2)
    zmq_server.add_thing(thing1)
    zmq_server.add_thing(thing2)

    run(http_server, mqtt_publisher, zmq_server, forked=True, print_welcome_message=False)
    try:
        wait_until_server_ready(port=http_port)
        yield thing1, thing2
    finally:
        stop_all_runs()


hostname_prefix = "http://127.0.0.1"


@pytest.fixture(scope="module")
def td1_endpoint(things: tuple[TestThing, TestThing], http_port: int) -> str:
    thing1, _ = things
    return f"{hostname_prefix}:{http_port}/{thing1.id}/resources/wot-td"


@pytest.fixture(scope="module")
def td2_endpoint(things: tuple[TestThing, TestThing], http_port: int) -> str:
    _, thing2 = things
    return f"{hostname_prefix}:{http_port}/{thing2.id}/resources/wot-td"


@pytest.fixture(scope="module")
def consumed_thing_thing1_http(td1_endpoint: str) -> "ConsumedThing":
    return ClientFactory.http(url=td1_endpoint, ignore_TD_errors=True)


@pytest.fixture(scope="module")
def consumed_thing_thing2_http(td2_endpoint: str) -> "ConsumedThing":
    return ClientFactory.http(url=td2_endpoint, ignore_TD_errors=True)


@pytest.fixture(scope="module")
async def consumed_thing_thing1_mqtt(
    mqtt_host: str,
    mqtt_port: int,
    mqtt_ssl: ssl.SSLContext,
    things: tuple[TestThing, TestThing],
) -> "ConsumedThing":
    thing1, _ = things
    return ClientFactory.mqtt(
        hostname=mqtt_host,
        port=mqtt_port,
        thing_id=thing1.id,
        username="sampleuser",
        password="samplepass",
        ssl_context=mqtt_ssl,
    )


@pytest.fixture(scope="module")
async def consumed_thing_thing2_mqtt(
    mqtt_host: str,
    mqtt_port: int,
    mqtt_ssl: ssl.SSLContext,
    things: tuple[TestThing, TestThing],
) -> "ConsumedThing":
    _, thing2 = things
    return ClientFactory.mqtt(
        hostname=mqtt_host,
        port=mqtt_port,
        thing_id=thing2.id,
        username="sampleuser",
        password="samplepass",
        ssl_context=mqtt_ssl,
    )


@pytest.fixture(scope="module")
def consumed_thing_thing1_zmq(things: tuple[TestThing, TestThing]) -> "ConsumedThing":
    thing1, _ = things
    return ClientFactory.zmq(
        access_point="IPC",
        thing_id=thing1.id,
        server_id="test-zmq-server",
        ignore_TD_errors=True,
    )


@pytest.fixture(scope="module")
def consumed_thing_thing2_zmq(things: tuple[TestThing, TestThing]) -> "ConsumedThing":
    _, thing2 = things
    return ClientFactory.zmq(
        access_point="IPC",
        thing_id=thing2.id,
        server_id="test-zmq-server",
        ignore_TD_errors=True,
    )


async def test_01_rw_properties(
    consumed_thing_thing1_http: "ConsumedThing",
    consumed_thing_thing1_zmq: "ConsumedThing",
    consumed_thing_thing2_http: "ConsumedThing",
    consumed_thing_thing2_zmq: "ConsumedThing",
):
    assert consumed_thing_thing1_http.read_property("string_prop") == consumed_thing_thing1_zmq.read_property(
        "string_prop"
    )
    assert consumed_thing_thing2_http.read_property("string_prop") == consumed_thing_thing2_zmq.read_property(
        "string_prop"
    )

    consumed_thing_thing1_http.write_property("string_prop", "newvalueone")
    consumed_thing_thing2_http.write_property("string_prop", "newvaluetwo")
    assert consumed_thing_thing1_zmq.read_property("string_prop") == "newvalueone"
    assert consumed_thing_thing2_zmq.read_property("string_prop") == "newvaluetwo"
    assert consumed_thing_thing1_http.read_property("string_prop") == consumed_thing_thing1_zmq.read_property(
        "string_prop"
    )
    assert consumed_thing_thing2_http.read_property("string_prop") == consumed_thing_thing2_zmq.read_property(
        "string_prop"
    )


async def test_02_observe_properties(
    consumed_thing_thing1_http: "ConsumedThing",
    consumed_thing_thing1_mqtt: "ConsumedThing",
    consumed_thing_thing1_zmq: "ConsumedThing",
):
    observed_values_http = []
    observed_values_mqtt = []
    observed_values_zmq = []

    def callback_http(value):
        observed_values_http.append(value)

    def callback_zmq(value):
        observed_values_zmq.append(value)

    def callback_mqtt(value):
        observed_values_mqtt.append(value)

    consumed_thing_thing1_http.observe_property("observable_readonly_prop", callbacks=callback_http)
    consumed_thing_thing1_zmq.observe_property("observable_readonly_prop", callbacks=callback_zmq)
    consumed_thing_thing1_mqtt.observe_property("observable_readonly_prop", callbacks=callback_mqtt)

    total_events = 100
    for i in range(total_events):
        consumed_thing_thing1_zmq.read_property("observable_readonly_prop")
        time.sleep(0.02)  # cannot say how good the CI CD machiens are,
        # so let's give it some time to process events and not miss any of them

    time.sleep(3)  # wait for all events to be processed

    assert len(observed_values_zmq) > 0, "No values observed through ZMQ client"
    assert len(observed_values_mqtt) > 0, "No values observed through MQTT client"

    if len(observed_values_http) > 0:
        assert abs(len(observed_values_http) - total_events) < 3, (
            f"Expected around {total_events} events, got {len(observed_values_http)} through HTTP client"
        )
    assert abs(len(observed_values_zmq) - total_events) < 3, (
        f"Expected around {total_events} events, got {len(observed_values_zmq)} through ZMQ client"
    )
    assert abs(len(observed_values_mqtt) - total_events) < 3, (
        f"Expected around {total_events} events, got {len(observed_values_mqtt)} through MQTT client"
    )

    consumed_thing_thing1_http.unobserve_property("observable_readonly_prop")
    consumed_thing_thing1_zmq.unobserve_property("observable_readonly_prop")
    consumed_thing_thing1_mqtt.unobserve_property("observable_readonly_prop")


async def test_03_invoke_action(
    consumed_thing_thing1_http: "ConsumedThing",
    consumed_thing_thing1_zmq: "ConsumedThing",
    consumed_thing_thing2_http: "ConsumedThing",
    consumed_thing_thing2_zmq: "ConsumedThing",
):
    consumed_thing_thing1_http.invoke_action("set_non_remote_number_prop", 10)
    assert consumed_thing_thing1_zmq.invoke_action("get_non_remote_number_prop") == 10

    consumed_thing_thing2_http.invoke_action("set_non_remote_number_prop", 20)
    assert consumed_thing_thing2_zmq.invoke_action("get_non_remote_number_prop") == 20


async def test_04_subscribe_event(
    consumed_thing_thing2_http: "ConsumedThing",
    consumed_thing_thing2_mqtt: "ConsumedThing",
    consumed_thing_thing2_zmq: "ConsumedThing",
):
    observed_values_http = []
    observed_values_mqtt = []
    observed_values_zmq = []

    def callback_http(value):
        observed_values_http.append(value)

    def callback_zmq(value):
        observed_values_zmq.append(value)

    def callback_mqtt(value):
        observed_values_mqtt.append(value)

    consumed_thing_thing2_mqtt.subscribe_event("test_event", callback_mqtt)
    consumed_thing_thing2_zmq.subscribe_event("test_event", callback_zmq)
    consumed_thing_thing2_http.subscribe_event("test_event", callback_http)

    time.sleep(3)

    total_events = 10

    for i in range(total_events):
        consumed_thing_thing2_http.push_events(total_number_of_events=1)
        time.sleep(0.02)  # cannot say how good the CI CD machiens are,
        # so let's give it some time to process events and not miss any of them

    time.sleep(3)

    assert len(observed_values_mqtt) > 0, "No events received through MQTT client"
    assert len(observed_values_zmq) > 0, "No events received through ZMQ client"

    if len(observed_values_http) > 0:
        assert abs(len(observed_values_http) - total_events) < 3, (
            f"Expected {total_events} events, got {len(observed_values_http)} through HTTP client"
        )
    assert abs(len(observed_values_mqtt) - total_events) < 3, (
        f"Expected {total_events} events, got {len(observed_values_mqtt)} through MQTT client"
    )
    assert abs(len(observed_values_zmq) - total_events) < 3, (
        f"Expected {total_events} events, got {len(observed_values_zmq)} through ZMQ client"
    )

    consumed_thing_thing2_mqtt.unsubscribe_event("test_event")
    consumed_thing_thing2_zmq.unsubscribe_event("test_event")
    consumed_thing_thing2_http.unsubscribe_event("test_event")
