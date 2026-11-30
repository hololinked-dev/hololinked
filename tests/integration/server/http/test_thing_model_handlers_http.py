"""API-first handlers served over HTTP (issue #229)."""

import itertools

from typing import Generator

import pytest
import requests

from testkit.helpers import hostname_prefix, stop_all_runs, wait_until_server_ready
from testkit.things import oscilloscope_TD

from hololinked.core import Thing
from hololinked.metadata.td import ThingModel
from hololinked.utils import uuid_hex


# separate range from test_thing_model_http.py so both modules can run in one session
ports = itertools.count(63500)


@pytest.fixture(scope="module")
def oscilloscope() -> Generator[tuple[Thing, int], None, None]:
    port = next(ports)
    thing = ThingModel.from_metadata(oscilloscope_TD).produce(None, id=f"oscilloscope-{uuid_hex()}")

    # state lives in the handlers' closure, the Thing only routes to them
    state = {"time_resolution": 1.0}

    def read_resolution() -> float:
        return state["time_resolution"]

    def write_resolution(value: float) -> None:
        state["time_resolution"] = value

    def set_trigger_level(level: float) -> float:
        return level

    thing.properties["time_resolution"].set_handler(fget=read_resolution, fset=write_resolution)
    thing.actions["set_trigger_level"].set_handler(set_trigger_level)
    # stop is left unhandled on purpose

    thing.run_with_http_server(address="127.0.0.1", port=port, forked=True, print_welcome_message=False)
    try:
        wait_until_server_ready(port=port)
        yield thing, port
    finally:
        stop_all_runs()


@pytest.fixture
def http_client() -> Generator[requests.Session, None, None]:
    with requests.Session() as session:
        yield session


def test_01_property_handler_over_http(oscilloscope, http_client):
    thing, port = oscilloscope
    url = f"{hostname_prefix}:{port}/{thing.id}/time-resolution"
    assert http_client.get(url).json() == 1.0
    assert http_client.put(url, json=2.5).status_code == 200
    assert http_client.get(url).json() == 2.5


def test_02_action_handler_over_http(oscilloscope, http_client):
    thing, port = oscilloscope
    response = http_client.post(f"{hostname_prefix}:{port}/{thing.id}/set-trigger-level", json=0.5)
    assert response.status_code == 200
    assert response.json() == 0.5


def test_03_unhandled_action_over_http(oscilloscope, http_client):
    thing, port = oscilloscope
    response = http_client.post(f"{hostname_prefix}:{port}/{thing.id}/stop")
    # errors are reported in the body, like the ValidationError case in test_thing_model_http.py
    assert response.json()["exception"]["type"] == "NotImplementedError"
