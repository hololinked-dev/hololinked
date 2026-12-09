"""Add logic here that would be invoked by the handlers that dont have to go through a Thing directly, or has MQTT specific business logic."""

from __future__ import annotations

import copy

from typing import TYPE_CHECKING, Any

import structlog

from hololinked import Serializers
from hololinked.constants import Operations
from hololinked.core.thing import Thing
from hololinked.metadata.wot.forms import Form
from hololinked.metadata.wot.interaction_affordance import EventAffordance, PropertyAffordance


if TYPE_CHECKING:
    from hololinked.server.mqtt.config import TopicPublisherMetadata


class ThingDescriptionService:
    """Generates MQTT Thing Descriptions for `Thing`s from Thing Models."""

    def __init__(
        self,
        hostname: str,
        port: int,
        logger: structlog.stdlib.BoundLogger,
        thing: Thing,
        ssl: bool = True,
        use_websocket: bool = False,
        publisher_overrides: dict[tuple[str, str], TopicPublisherMetadata] | None = None,
    ) -> None:
        """
        Initialize the Thing Description service.

        Parameters
        ----------
        hostname: str
            The MQTT broker hostname, to fill in the TD forms
        port: int
            The MQTT broker port, to fill in the TD forms
        logger: structlog.stdlib.BoundLogger
            The logger to use for logging messages
        thing: Thing
            The `Thing` whose description is generated
        ssl: bool
            Whether the broker is using SSL or not
        use_websocket: bool
            Whether the broker is using WebSocket transport
        publisher_overrides: dict[tuple[str, str], TopicPublisherMetadata], optional
            per event/observable property overrides keyed by (thing_id, name), used for the topics in the TD forms
        """
        self.hostname = hostname
        self.port = port
        self.logger = logger.bind(impl=self.__class__.__name__)
        self.thing = thing  # type: Thing
        self.ssl = ssl
        self.use_websocket = use_websocket
        self.publisher_overrides = publisher_overrides or {}  # type: dict[tuple[str, str], TopicPublisherMetadata]

    async def generate(
        self,
        ignore_errors: bool = False,
        skip_names: list[str] = [],
    ) -> dict[str, Any]:
        """
        Generates the Thing Description for the specified `Thing`, adds observable properties and events.

        Parameters
        ----------
        ignore_errors: bool
            Whether to ignore errors when generating the model and when adding properties/events to the TD
        skip_names: list[str]
            List of property/event names to skip when adding to the TD

        Returns
        -------
        dict[str, Any]
            The generated MQTT Thing Description
        """
        thing_model = self.thing.get_thing_model(ignore_errors=ignore_errors, skip_names=skip_names).json()
        TD = copy.deepcopy(thing_model)
        # remove actions as they dont push events
        TD.pop("actions", None)

        self.add_properties(TD, thing_model, ignore_errors, skip_names)
        self.add_events(TD, thing_model, ignore_errors, skip_names)

        return TD

    def add_properties(
        self,
        TD: dict[str, Any],
        thing_model: dict[str, Any],
        ignore_errors: bool = False,
        skip_names: list[str] = [],
    ) -> None:
        """
        Adds observable properties to the Thing Description with MQTT forms.

        Parameters
        ----------
        TD: dict[str, Any]
            The seed Thing Description to modify in place. This method does not have a return value, therefore
            just supply the TD dict and it will be modified. Non-observable properties will be removed.
        thing_model: dict[str, Any]
            The Thing Model the description is built from
        ignore_errors: bool
            Whether to ignore errors when adding properties to the TD
        skip_names: list[str]
            List of property names to skip when adding to the TD
        """
        for name in thing_model.get("properties", {}).keys():
            if name in skip_names:
                continue
            try:
                affordance = PropertyAffordance.from_TD(name, thing_model)
                if not affordance.observable:
                    TD["properties"].pop(name)
                    continue
                TD["properties"][name]["forms"] = []
                form = Form()
                form.op = Operations.observeproperty
                form.contentType = Serializers.for_object(TD["id"], self.thing.__class__.__name__, name).content_type
                if self.use_websocket:
                    scheme = "wss" if self.ssl else "ws"
                else:
                    scheme = "mqtts" if self.ssl else "mqtt"
                form.href = f"{scheme}://{self.hostname}:{self.port}"
                form.mqv_topic = (
                    getattr(self.publisher_overrides.get((TD["id"], name)), "topic", None) or f"{TD['id']}/{name}"
                )
                TD["properties"][name]["forms"].append(form.json())
            except Exception as ex:
                if ignore_errors:
                    self.logger.warning(f"Could not add property {name} to MQTT TD: {ex}")
                    continue
                raise ex from None

    def add_events(
        self,
        TD: dict[str, Any],
        thing_model: dict[str, Any],
        ignore_errors: bool = False,
        skip_names: list[str] = [],
    ) -> None:
        """
        Adds events to the Thing Description with MQTT forms.

        Parameters
        ----------
        TD: dict[str, Any]
            The seed Thing Description to modify in place. This method does not have a return value, therefore
            just supply the TD dict and it will be modified.
        thing_model: dict[str, Any]
            The Thing Model the description is built from
        ignore_errors: bool
            Whether to ignore errors when adding events to the TD
        skip_names: list[str]
            List of event names to skip when adding to the TD
        """
        # repurpose event
        for name in thing_model.get("events", {}).keys():
            if name in skip_names:
                continue
            try:
                EventAffordance.from_TD(name, thing_model)
                TD["events"][name]["forms"] = []
                form = Form()
                form.op = Operations.subscribeevent
                form.contentType = Serializers.for_object(TD["id"], self.thing.__class__.__name__, name).content_type
                if self.use_websocket:
                    scheme = "wss" if self.ssl else "ws"
                else:
                    scheme = "mqtts" if self.ssl else "mqtt"
                form.href = f"{scheme}://{self.hostname}:{self.port}"
                form.mqv_topic = (
                    getattr(self.publisher_overrides.get((TD["id"], name)), "topic", None) or f"{TD['id']}/{name}"
                )
                TD["events"][name]["forms"].append(form.json())
            except Exception as ex:
                if ignore_errors:
                    self.logger.warning(f"Could not add event {name} to MQTT TD: {ex}")
                    continue
                raise ex from None
