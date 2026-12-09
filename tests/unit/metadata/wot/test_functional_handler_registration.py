"""Handler registration for the API-first approach (issue #229)."""

import copy

from unittest.mock import Mock

import pytest

from testkit.things import OscilloscopeDriver, oscilloscope_TD

from hololinked.core import Thing
from hololinked.core.utils import InputSignatureError
from hololinked.metadata.wot import ThingModel
from hololinked.utils import uuid_hex


@pytest.fixture
def TD():
    return copy.deepcopy(oscilloscope_TD)


@pytest.fixture
def model(TD):
    return ThingModel.from_metadata(TD)


@pytest.fixture
def thing(model):
    # unique id per test, produced things must never share state
    return model.produce(None, id=f"scope-{uuid_hex()}")


# --------------------------------------------------------------------------- produce without impl


def test_01_produce_without_impl(thing):
    # interactions without handlers must not block production, failure is deferred to first use
    assert isinstance(thing, Thing)


def test_02_unhandled_property_raises_not_implemented(thing):
    with pytest.raises(NotImplementedError, match="time_resolution"):
        _ = thing.time_resolution


def test_03_unhandled_action_raises_not_implemented(thing):
    with pytest.raises(NotImplementedError, match="stop"):
        thing.stop()


def test_04_stored_property_works_without_handler(thing):
    # a property with a TD default keeps the plain stored-value behaviour
    assert thing.comment == "scope"
    thing.comment = "edited"
    assert thing.comment == "edited"


# --------------------------------------------------------------------------- property handlers


def test_05_property_handler_read_write(thing):
    fget, fset = Mock(return_value=1.5), Mock()
    thing.properties["time_resolution"].set_handler(fget=fget, fset=fset)

    assert thing.time_resolution == 1.5
    fget.assert_called_once_with()  # handlers are plain functions, no Thing instance passed

    thing.time_resolution = 2.0
    fset.assert_called_once_with(2.0)


def test_06_property_handler_receives_validated_value(thing):
    fset = Mock()
    thing.properties["time_resolution"].set_handler(fget=Mock(return_value=0.0), fset=fset)

    # TD declares minimum 0, validation must reject before the handler runs
    with pytest.raises(ValueError):
        thing.time_resolution = -1
    fset.assert_not_called()


def test_07_readonly_property_accepts_fget_only(thing):
    thing.properties["channel_count"].set_handler(fget=lambda: 4)
    assert thing.channel_count == 4


def test_08_readonly_property_rejects_fset(thing):
    with pytest.raises(TypeError, match="read-only"):
        thing.properties["channel_count"].set_handler(fget=lambda: 4, fset=lambda value: None)


def test_09_writable_property_requires_fget_and_fset(thing):
    # a half-registered writable property would fail on the missing side at runtime
    with pytest.raises(TypeError, match="fset"):
        thing.properties["time_resolution"].set_handler(fget=lambda: 1.0)


def test_10_property_already_implemented_requires_override(model):
    thing = model.produce(OscilloscopeDriver(), id=f"scope-{uuid_hex()}")
    descriptor = thing.properties["comment"]

    with pytest.raises(ValueError, match="override"):
        descriptor.set_handler(fget=lambda: "handler", fset=lambda value: None)

    descriptor.set_handler(fget=lambda: "handler", fset=lambda value: None, override=True)
    assert thing.comment == "handler"


# --------------------------------------------------------------------------- action handlers


def test_11_sync_action_handler(thing):
    def set_trigger_level(level: float) -> float:
        return level

    thing.actions["set_trigger_level"].set_handler(set_trigger_level)
    assert thing.set_trigger_level(2.5) == 2.5


async def test_12_async_action_handler(thing):
    calls = []

    async def stop() -> None:
        calls.append("stop")

    # the bound action type is chosen from the handler, sync placeholder must not stick
    thing.actions["stop"].set_handler(stop)
    await thing.stop()
    assert calls == ["stop"]


def test_13_action_handler_signature_checked_at_registration(thing):
    def wrong(channel: int, extra: int) -> int:
        return channel

    with pytest.raises(InputSignatureError):
        thing.actions["start_acquisition"].set_handler(wrong)


def test_14_set_handler_through_bound_action(thing):
    # thing.actions[...] returns a BoundAction on instances, registration must forward to the descriptor
    bound = thing.actions["start_acquisition"]
    bound.set_handler(lambda channel: channel)
    assert thing.start_acquisition(channel=2) == 2


def test_15_action_already_implemented_requires_override(model):
    thing = model.produce(OscilloscopeDriver(), id=f"scope-{uuid_hex()}")

    with pytest.raises(ValueError, match="override"):
        thing.actions["set_trigger_level"].set_handler(lambda level: level * 2)

    thing.actions["set_trigger_level"].set_handler(lambda level: level * 2, override=True)
    assert thing.set_trigger_level(1.0) == 2.0


# --------------------------------------------------------------------------- isolation and events


def test_16_handlers_do_not_leak_between_produced_things(model):
    first = model.produce(None, id=f"scope-{uuid_hex()}")
    second = model.produce(None, id=f"scope-{uuid_hex()}")

    first.properties["time_resolution"].set_handler(fget=lambda: 1.0, fset=lambda value: None)

    assert first.time_resolution == 1.0
    with pytest.raises(NotImplementedError):
        _ = second.time_resolution


def test_17_event_available_without_impl(thing):
    # events have no handler (option a), user code pushes through the dispatcher once the thing is served
    assert "data_ready" in thing.events.descriptors
    assert thing.events["data_ready"] is not None


def test_18_unhandled_action_metadata_matches_model(thing):
    # the placeholder signature must not leak into the generated metadata as a fake input
    assert thing.actions["stop"].to_metadata().json().get("input") is None
    assert thing.actions["start_acquisition"].to_metadata().json().get("input") is not None
