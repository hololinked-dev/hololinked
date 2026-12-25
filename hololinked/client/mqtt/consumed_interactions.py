"""Concrete implementation of MQTT based consumed property or event."""

import asyncio
import contextlib
import warnings

from collections.abc import Callable
from copy import copy
from typing import Any

import aiomqtt
import structlog

from paho.mqtt.client import Client as PahoMQTTClient
from paho.mqtt.client import MQTTMessage

from hololinked import Serializers
from hololinked.client.abstractions import SSE, ConsumedThingEvent, EventSubscription
from hololinked.constants import Operations
from hololinked.core.interfaces import BaseSerializer  # noqa: F401
from hololinked.metadata.wot.forms import Form
from hololinked.metadata.wot.interaction_affordance import (
    EventAffordance,
    PropertyAffordance,
)


class MQTTConsumer(ConsumedThingEvent):
    # An MQTT event consumer, both sync and async,
    # please dont add classdoc

    __slots__ = [
        "__doc__",
        "__name__",
        "__qualname__",
        "async_client",
        "logger",
        "owner_inst",
        "qos",
        "resource",
        "schema_validator",
        "sync_client",
        "topic",
    ]
    # __slots__ dont support multiple inheritance. Here there is no multiple inheritance but just to be consistent
    # with other protocols which use multiple inheritance, we will keep the slots in the lowest child

    def __init__(
        self,
        sync_client: PahoMQTTClient,
        async_client: aiomqtt.Client,
        resource: EventAffordance | PropertyAffordance,
        qos: int,
        logger: structlog.stdlib.BoundLogger,
        owner_inst: Any,
    ) -> None:
        """
        Initialize the MQTT consumer.

        Parameters
        ----------
        sync_client: PahoMQTTClient
            synchronous MQTT client
        async_client: aiomqtt.Client
            asynchronous MQTT client
        resource: EventAffordance | PropertyAffordance
            the event affordance to consume
        qos: int
            The MQTT QoS level to use
        logger: structlog.stdlib.BoundLogger
            Logger instance
        owner_inst: Any
            The parent object that owns this consumer
        """
        super().__init__(resource=resource, logger=logger, owner_inst=owner_inst)
        self.qos = qos
        self.sync_client = sync_client
        self.async_client = async_client
        op = Operations.observeproperty if isinstance(resource, PropertyAffordance) else Operations.subscribeevent
        form = resource.retrieve_form(op, None)
        self.topic = (form.mqv_topic if form else None) or f"{resource.thing_id}/{resource.name}"

    def subscribe(
        self,
        callbacks: list[Callable] | Callable,
        asynch: bool = False,
        concurrent: bool = False,
        deserialize: bool = True,
        create_new_connection: bool = False,
    ) -> EventSubscription:  # noqa: D102
        if create_new_connection:
            warnings.warn(
                "create_new_connection is not supported for MQTT, sharing the existing connection.",
                category=UserWarning,
                stacklevel=2,
            )
        return super().subscribe(callbacks, asynch=asynch, concurrent=concurrent, deserialize=deserialize)

    def start_worker(self, form: Form, subscription: EventSubscription) -> None:  # noqa: D102
        if subscription.asynch:
            super().start_worker(form, subscription)
        else:
            self.listen(form, subscription.worker_id)  # paho delivers the messages in its own thread

    def listen(self, form: Form, worker_id: str) -> None:
        def on_topic_message(client: PahoMQTTClient, userdata, message: MQTTMessage):
            if not self.is_worker_active(worker_id):
                return
            try:
                subscriptions = self.get_subscriptions(worker_id)
                event_data = SSE()
                event_data.id = message.mid
                event_data.raw = event_data.data = message.payload
                event_data.content_type = (
                    getattr(message.properties, "ContentType", None) or form.contentType or event_data.content_type
                )
                deserialized = copy(event_data)
                if any(s.deserialize for s in subscriptions):
                    try:
                        deserialized.data = self.deserialize_message(message, event_data.content_type)
                    except Exception as ex:  # noqa: BLE001
                        deserialized.error = ex
                for s in subscriptions:
                    s.schedule_callbacks(copy(deserialized if s.deserialize else event_data))
            except Exception as ex:
                self.logger.error(f"Error handling MQTT message for topic {self.topic} - {ex}", exc_info=True)

        def remove_callback() -> None:
            self.sync_client.message_callback_remove(self.topic)
            self.finish_worker(worker_id)

        self.set_cancel_worker(worker_id, remove_callback)
        self.sync_client.message_callback_add(self.topic, on_topic_message)

    async def async_listen(self, form: Form, worker_id: str) -> None:
        # the client is shared by all consumers and stays connected
        with contextlib.suppress(aiomqtt.MqttReentrantError):
            await self.async_client.__aenter__()
        await self.async_client.subscribe(self.topic, qos=self.qos)
        try:
            async for message in self.async_client.messages:
                if not message.topic.matches(self.topic):
                    continue
                try:
                    subscriptions = self.get_subscriptions(worker_id)
                    event_data = SSE()
                    event_data.id = message.mid
                    event_data.raw = event_data.data = message.payload  # ty: ignore[invalid-assignment]
                    event_data.content_type = (
                        getattr(message.properties, "ContentType", None) or form.contentType or event_data.content_type
                    )
                    deserialized = copy(event_data)
                    if any(s.deserialize for s in subscriptions):
                        try:
                            deserialized.data = self.deserialize_message(message, event_data.content_type)
                        except Exception as ex:  # noqa: BLE001
                            deserialized.error = ex
                    await asyncio.gather(
                        *(
                            s.async_schedule_callbacks(copy(deserialized if s.deserialize else event_data))
                            for s in subscriptions
                        )
                    )
                except Exception as ex:
                    self.logger.error(f"Error handling MQTT message for topic {self.topic} - {ex}", exc_info=True)
                if not self.is_worker_active(worker_id):  # the callback may have swallowed the cancellation
                    break
        finally:
            with contextlib.suppress(aiomqtt.MqttError):
                await self.async_client.unsubscribe(self.topic)

    def deserialize_message(self, message: MQTTMessage | aiomqtt.Message, content_type: str) -> Any:
        """
        Deserialize the payload of a MQTT message.

        Parameters
        ----------
        message: MQTTMessage | aiomqtt.Message
            the received message
        content_type: str
            content type of the payload, taken from the message, else the form, else JSON

        Returns
        -------
        Any
            the deserialized payload, or the payload as it is if there is no serializer for the content type
        """
        serializer = Serializers.content_types.get(content_type, None)  # type: BaseSerializer | None
        if serializer:
            return serializer.loads(message.payload)
        return message.payload
