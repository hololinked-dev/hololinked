"""Concrete implementation of ZMQ based consumed property, action or event."""

import asyncio
import traceback
import uuid
import warnings

from copy import copy
from typing import Any

import structlog

from hololinked.client.abstractions import (
    SSE,
    ConsumedThingAction,
    ConsumedThingEvent,
    ConsumedThingProperty,
)
from hololinked.client.exceptions import ReplyNotArrivedError, raise_local_exception
from hololinked.constants import Operations
from hololinked.core import Action, Thing  # noqa: F401
from hololinked.core.eventloop.payloads import SerializableData
from hololinked.metadata.wot import ActionAffordance, EventAffordance, PropertyAffordance
from hololinked.metadata.wot.forms import Form
from hololinked.server.zmq.brokers import (
    AsyncEventConsumer,
    AsyncZMQClient,
    BreakLoop,
    EventConsumer,
    SyncZMQClient,
)
from hololinked.server.zmq.message import (
    EMPTY_BYTE,
    ERROR,
    INVALID_MESSAGE,
    TIMEOUT,
    UNAUTHENTICATED,
    ResponseMessage,
)


__error_message_types__ = [TIMEOUT, ERROR, INVALID_MESSAGE, UNAUTHENTICATED]


class ZMQConsumedAffordanceMixin:
    # A utility mixin class for ZMQ based affordances
    # Dont add doc otherwise __doc__ in slots will conflict with class variable

    __slots__ = [
        "__doc__",
        "__name__",
        "__qualname__",
        "_async_zmq_client",
        "_execution_timeout",
        "_invokation_timeout",
        "_last_zmq_response",
        "_sync_zmq_client",
        "_thing_execution_context",
        "logger",
        "owner_inst",
        "resource",
        "schema_validator",
    ]  # __slots__ dont support multiple inheritance

    def __init__(
        self,
        sync_client: SyncZMQClient,
        async_client: AsyncZMQClient,
        **kwargs,
    ) -> None:
        """
        Initialize this mixin, which offers common functionalities for ZMQ based affordances.

        Parameters
        ----------
        sync_client: SyncZMQClient | None
            synchronous ZMQ client
        async_client: AsyncZMQClient | None
            asynchronous ZMQ client for async calls
        kwargs:
            additional keyword arguments:

            - `invokation_timeout`: float, default 5.0
                timeout for invokation of action or property read/write
            - `execution_timeout`: float, default 5.0
                timeout for execution of action or property read/write
        """
        self._sync_zmq_client = sync_client
        self._async_zmq_client = async_client
        self._invokation_timeout = kwargs.get("invokation_timeout", 5.0)
        self._execution_timeout = kwargs.get("execution_timeout", 5.0)
        self._thing_execution_context = {"fetch_execution_logs": False}
        self._last_zmq_response = None  # type: ResponseMessage | None

        from hololinked.client import ConsumedThing

        self.owner_inst: ConsumedThing

    def get_last_return_value(self, response: ResponseMessage, raise_exception: bool = False) -> Any:
        """
        Get cached return value of the last operation performed.

        Parameters
        ----------
        response: ResponseMessage
            last response message received from the server
        raise_exception: bool
            whether to raise exception if the last response was an error message

        Returns
        -------
        Any
            As the title says

        Raises
        ------
        RuntimeError
            if response is None, meaning no operation was performed yet
        """
        if response is None:
            raise RuntimeError("No last response available. Did you make an operation?")
        payload = response.payload.deserialize()
        preserialized_payload = response.preserialized_payload.value
        if response.type in __error_message_types__ and raise_exception:
            raise_local_exception(payload)
        if preserialized_payload != EMPTY_BYTE:
            if payload is None:
                return preserialized_payload
            return payload, preserialized_payload
        return payload

    @property
    def last_zmq_response(self) -> ResponseMessage | None:
        """Cache of last ZMQ message received."""
        return self._last_zmq_response

    def read_reply(self, message_id: str, timeout: float | None = None) -> Any:
        """
        Read the reply of the action call which was scheduled with `noblock`.

        Parameters
        ----------
        message_id: str
            id of the request or message (UUID4 as string)
        timeout: float | int | None
            timeout in seconds to wait for the reply, None means wait indefinitely

        Returns
        -------
        Any
            reply of the action call

        Raises
        ------
        RuntimeError
            if the message_id does not belong to this property or action
        ReplyNotArrivedError
            if the reply did not arrive within the timeout

        """
        if self.owner_inst._noblock_messages.get(message_id) != self:
            raise RuntimeError(f"Message ID {message_id} does not belong to this property.")
        response = self._sync_zmq_client.recv_response(message_id=message_id)
        if not response:
            raise ReplyNotArrivedError(f"could not fetch reply within timeout for message id '{message_id}'")
        self._last_zmq_response = response
        return ZMQConsumedAffordanceMixin.get_last_return_value(self, response, True)


class ZMQAction(ZMQConsumedAffordanceMixin, ConsumedThingAction):
    # ZMQ method call abstraction
    # Dont add doc otherwise __doc__ in slots will conflict with class variable

    def __init__(
        self,
        resource: ActionAffordance,
        sync_client: SyncZMQClient,
        async_client: AsyncZMQClient,
        owner_inst: Any,
        logger: structlog.stdlib.BoundLogger,
        **kwargs,
    ) -> None:
        """
        Initialize a ZMQAction instance.

        Parameters
        ----------
        resource: ActionAffordance
            dataclass object representing the action
        sync_client: SyncZMQClient
            synchronous ZMQ client
        async_client: AsyncZMQClient
            asynchronous ZMQ client for async calls
        owner_inst: Any
            the parent object that owns this action
        logger: structlog.stdlib.BoundLogger
            logger instance
        kwargs:
            additional keyword arguments:

            - `invokation_timeout`: float, default 5.0
                timeout for invokation of action or property read/write
            - `execution_timeout`: float, default 5.0
                timeout for execution of action or property read/write
        """
        ConsumedThingAction.__init__(self, resource=resource, owner_inst=owner_inst, logger=logger)
        ZMQConsumedAffordanceMixin.__init__(self, sync_client=sync_client, async_client=async_client, **kwargs)
        self.resource = resource

    last_return_value = property(
        fget=lambda self: ZMQConsumedAffordanceMixin.get_last_return_value(self, self._last_zmq_response, True),
        doc="cached return value of the last call to the method",
    )

    def __call__(self, *args, **kwargs) -> Any:
        if len(args) > 0:
            kwargs["__args__"] = args
        form = self.resource.retrieve_form(Operations.invokeaction, Form())  # works over ThingModel,
        # so there can be a default empty form
        response = self._sync_zmq_client.execute(
            thing_id=self.resource.thing_id,
            objekt=self.resource.name,
            operation=Operations.invokeaction,
            payload=SerializableData(value=kwargs, content_type=form.contentType or "application/json"),
            server_execution_context={
                "invokation_timeout": self._invokation_timeout,
                "execution_timeout": self._execution_timeout,
            },
            thing_execution_context=self._thing_execution_context,
        )
        self._last_zmq_response = response
        return ZMQConsumedAffordanceMixin.get_last_return_value(self, response, raise_exception=True)

    async def async_call(self, *args, **kwargs) -> Any:
        if len(args) > 0:
            kwargs["__args__"] = args
        response = await self._async_zmq_client.async_execute(
            thing_id=self.resource.thing_id,
            objekt=self.resource.name,
            operation=Operations.invokeaction,
            payload=SerializableData(
                value=kwargs,
                content_type=self.resource.retrieve_form(Operations.invokeaction, Form()).contentType
                or "application/json",
            ),
            server_execution_context={
                "invokation_timeout": self._invokation_timeout,
                "execution_timeout": self._execution_timeout,
            },
            thing_execution_context=self._thing_execution_context,
        )
        self._last_zmq_response = response
        return ZMQConsumedAffordanceMixin.get_last_return_value(self, response, raise_exception=True)

    def oneway(self, *args, **kwargs) -> None:
        if len(args) > 0:
            kwargs["__args__"] = args
        self._sync_zmq_client.send_request(
            thing_id=self.resource.thing_id,
            objekt=self.resource.name,
            operation=Operations.invokeaction,
            payload=SerializableData(
                value=kwargs,
                content_type=self.resource.retrieve_form(Operations.invokeaction, Form()).contentType
                or "application/json",
            ),
            server_execution_context={
                "invokation_timeout": self._invokation_timeout,
                "execution_timeout": self._execution_timeout,
                "oneway": True,
            },
            thing_execution_context=self._thing_execution_context,
        )

    def noblock(self, *args, **kwargs) -> str:
        if len(args) > 0:
            kwargs["__args__"] = args
        msg_id = self._sync_zmq_client.send_request(
            thing_id=self.resource.thing_id,
            objekt=self.resource.name,
            operation=Operations.invokeaction,
            payload=SerializableData(
                value=kwargs,
                content_type=self.resource.retrieve_form(Operations.invokeaction, Form()).contentType
                or "application/json",
            ),
            server_execution_context={
                "invokation_timeout": self._invokation_timeout,
                "execution_timeout": self._execution_timeout,
            },
            thing_execution_context=self._thing_execution_context,
        )
        self.owner_inst._noblock_messages[msg_id] = self
        return msg_id


class ZMQProperty(ZMQConsumedAffordanceMixin, ConsumedThingProperty):
    # property get set abstraction
    # Dont add doc otherwise __doc__ in slots will conflict with class variable

    def __init__(
        self,
        resource: PropertyAffordance,
        sync_client: SyncZMQClient,
        async_client: AsyncZMQClient,
        owner_inst: Any,
        logger: structlog.stdlib.BoundLogger,
        **kwargs,
    ) -> None:
        """
        Initialize a ZMQProperty instance.

        Parameters
        ----------
        resource: PropertyAffordance
            dataclass object representing the property
        sync_client: SyncZMQClient
            synchronous ZMQ client
        async_client: AsyncZMQClient
            asynchronous ZMQ client for async calls
        owner_inst: Any
            the parent object that owns this property
        logger: structlog.stdlib.BoundLogger
            logger instance for logging

        kwargs:
            additional keyword arguments:

            - `invokation_timeout`: float, default 5.0
                timeout for invokation of action or property read/write
            - `execution_timeout`: float, default 5.0
                timeout for execution of action or property read/write
        """
        ConsumedThingProperty.__init__(self, resource=resource, owner_inst=owner_inst, logger=logger)
        ZMQConsumedAffordanceMixin.__init__(self, sync_client=sync_client, async_client=async_client, **kwargs)
        self.resource = resource

    last_read_value = property(
        fget=lambda self: ZMQConsumedAffordanceMixin.get_last_return_value(self, self._last_zmq_response, True),
        doc="cached return value of the last call to the method",
    )

    def set(self, value: Any) -> None:
        response = self._sync_zmq_client.execute(
            thing_id=self.resource.thing_id,
            objekt=self.resource.name,
            operation=Operations.writeproperty,
            payload=SerializableData(
                value=value,
                content_type=self.resource.retrieve_form(Operations.writeproperty, Form()).contentType
                or "application/json",
            ),
            server_execution_context={
                "invokation_timeout": self._invokation_timeout,
                "execution_timeout": self._execution_timeout,
            },
            thing_execution_context=self._thing_execution_context,
        )
        self._last_zmq_response = response
        ZMQConsumedAffordanceMixin.get_last_return_value(self, response, True)

    def get(self) -> Any:
        response = self._sync_zmq_client.execute(
            thing_id=self.resource.thing_id,
            objekt=self.resource.name,
            operation=Operations.readproperty,
            server_execution_context={
                "invokation_timeout": self._invokation_timeout,
                "execution_timeout": self._execution_timeout,
            },
            thing_execution_context=self._thing_execution_context,
        )
        self._last_zmq_response = response
        return ZMQConsumedAffordanceMixin.get_last_return_value(self, response, True)

    async def async_set(self, value: Any) -> None:
        response = await self._async_zmq_client.async_execute(
            thing_id=self.resource.thing_id,
            objekt=self.resource.name,
            operation=Operations.writeproperty,
            payload=SerializableData(
                value=value,
                content_type=self.resource.retrieve_form(Operations.writeproperty, Form()).contentType
                or "application/json",
            ),
            server_execution_context={
                "invokation_timeout": self._invokation_timeout,
                "execution_timeout": self._execution_timeout,
            },
            thing_execution_context=self._thing_execution_context,
        )
        self._last_zmq_response = response
        ZMQConsumedAffordanceMixin.get_last_return_value(self, response, True)

    async def async_get(self) -> Any:
        response = await self._async_zmq_client.async_execute(
            thing_id=self.resource.thing_id,
            objekt=self.resource.name,
            operation=Operations.readproperty,
            server_execution_context={
                "invokation_timeout": self._invokation_timeout,
                "execution_timeout": self._execution_timeout,
            },
            thing_execution_context=self._thing_execution_context,
        )
        self._last_zmq_response = response
        return ZMQConsumedAffordanceMixin.get_last_return_value(self, response, True)

    def oneway_set(self, value: Any) -> None:
        self._sync_zmq_client.send_request(
            thing_id=self.resource.thing_id,
            objekt=self.resource.name,
            operation=Operations.writeproperty,
            payload=SerializableData(
                value=value,
                content_type=self.resource.retrieve_form(Operations.writeproperty, Form()).contentType
                or "application/json",
            ),
            server_execution_context={
                "invokation_timeout": self._invokation_timeout,
                "execution_timeout": self._execution_timeout,
                "oneway": True,
            },
        )

    def noblock_get(self) -> str:
        msg_id = self._sync_zmq_client.send_request(
            thing_id=self.resource.thing_id,
            objekt=self.resource.name,
            operation=Operations.readproperty,
            server_execution_context={
                "invokation_timeout": self._invokation_timeout,
                "execution_timeout": self._execution_timeout,
            },
            thing_execution_context=self._thing_execution_context,
        )
        self.owner_inst._noblock_messages[msg_id] = self
        return msg_id

    def noblock_set(self, value: Any) -> str:
        msg_id = self._sync_zmq_client.send_request(
            thing_id=self.resource.thing_id,
            objekt=self.resource.name,
            operation=Operations.writeproperty,
            payload=SerializableData(
                value=value,
                content_type=self.resource.retrieve_form(Operations.writeproperty, Form()).contentType
                or "application/json",
            ),
            server_execution_context={
                "invokation_timeout": self._invokation_timeout,
                "execution_timeout": self._execution_timeout,
            },
            thing_execution_context=self._thing_execution_context,
        )
        self.owner_inst._noblock_messages[msg_id] = self
        return msg_id


class ZMQEvent(ConsumedThingEvent, ZMQConsumedAffordanceMixin):
    # Dont add class doc otherwise __doc__ in slots will conflict with class variable

    __slots__ = ["subscriptions"]

    def __init__(
        self,
        resource: EventAffordance | PropertyAffordance,
        logger: structlog.stdlib.BoundLogger,
        owner_inst: Any,
        **kwargs,
    ) -> None:
        """
        Initialize a ZMQEvent instance.

        Parameters
        ----------
        resource: EventAffordance | PropertyAffordance
            dataclass object representing the event or property to subscribe to
        logger: structlog.stdlib.BoundLogger
            logger instance for logging
        owner_inst: Any
            the parent object that owns this event
        """
        ConsumedThingEvent.__init__(self, resource=resource, logger=logger, owner_inst=owner_inst)
        ZMQConsumedAffordanceMixin.__init__(self, sync_client=None, async_client=None, **kwargs)  # type: ignore

    def listen(self, form: Form, worker_id: str) -> None:
        sync_event_client = EventConsumer(
            id=f"{self.resource.thing_id}|{self.resource.name}|sync|{uuid.uuid4().hex[:8]}",
            event_unique_identifier=f"{self.resource.thing_id}/{self.resource.name}",
            access_point=form.href,
            logger=self.logger,
        )
        sync_event_client.subscribe()
        self.set_cancel_worker(worker_id, sync_event_client.stop_polling)
        try:
            while self.is_worker_active(worker_id):
                try:
                    event_message = sync_event_client.receive(raise_interrupt_as_exception=True)
                    if not event_message:
                        continue
                    self._last_zmq_response = event_message
                    subscriptions = self.get_subscriptions(worker_id)
                    if event_message.type in __error_message_types__:
                        self.get_last_return_value(event_message, raise_exception=True)
                    event_data = SSE()
                    event_data.id = event_message.id
                    event_data.raw = event_message.preserialized_payload.value or event_message.payload.serialize()
                    event_data.content_type = (
                        event_message.oneof_valid_payload.content_type or form.contentType or event_data.content_type
                    )
                    event_data.data = event_data.raw
                    deserialized = copy(event_data)
                    if any(s.deserialize for s in subscriptions):
                        try:
                            deserialized.data = self.get_last_return_value(event_message, raise_exception=True)
                        except Exception as ex:  # noqa: BLE001
                            deserialized.error = ex
                    for s in subscriptions:
                        s.schedule_callbacks(copy(deserialized if s.deserialize else event_data))
                except BreakLoop:
                    break
                except Exception as ex:  # noqa: BLE001
                    warnings.warn(
                        f"Uncaught exception from {self.resource.name} event - {ex!s}\n{traceback.format_exc()}",
                        category=RuntimeWarning,
                    )
        finally:
            sync_event_client.exit()

    async def async_listen(self, form: Form, worker_id: str) -> None:
        async_event_client = AsyncEventConsumer(
            id=f"{self.resource.thing_id}|{self.resource.name}|async|{uuid.uuid4().hex[:8]}",
            event_unique_identifier=f"{self.resource.thing_id}/{self.resource.name}",
            access_point=form.href,
            logger=self.logger,
        )
        async_event_client.subscribe()
        try:
            while self.is_worker_active(worker_id):
                try:
                    event_message = await async_event_client.receive(raise_interrupt_as_exception=True)
                    if not event_message:
                        continue
                    self._last_zmq_response = event_message
                    subscriptions = self.get_subscriptions(worker_id)
                    if event_message.type in __error_message_types__:
                        self.get_last_return_value(event_message, raise_exception=True)
                    event_data = SSE()
                    event_data.id = event_message.id
                    event_data.raw = event_message.preserialized_payload.value or event_message.payload.serialize()
                    event_data.content_type = (
                        event_message.oneof_valid_payload.content_type or form.contentType or event_data.content_type
                    )
                    event_data.data = event_data.raw
                    deserialized = copy(event_data)
                    if any(s.deserialize for s in subscriptions):
                        try:
                            deserialized.data = self.get_last_return_value(event_message, raise_exception=True)
                        except Exception as ex:  # noqa: BLE001
                            deserialized.error = ex
                    await asyncio.gather(
                        *(
                            s.async_schedule_callbacks(copy(deserialized if s.deserialize else event_data))
                            for s in subscriptions
                        )
                    )
                except BreakLoop:
                    break
                except Exception as ex:  # noqa: BLE001
                    warnings.warn(
                        f"Uncaught exception from {self.resource.name} event - {ex!s}\n{traceback.format_exc()}",
                        category=RuntimeWarning,
                    )
        finally:
            # see the note in listen() - the loop that polls the sockets is the one that closes them
            async_event_client.exit()


class WriteMultipleProperties(ZMQAction):
    """Read and write multiple properties at once."""

    def __init__(
        self,
        sync_client: SyncZMQClient,
        async_client: AsyncZMQClient,
        owner_inst: Any = None,
        **kwargs,
    ) -> None:
        """
        Initialize a WriteMultipleProperties instance.

        Parameters
        ----------
        sync_client: SyncZMQClient
            synchronous ZMQ client
        async_client: AsyncZMQClient
            asynchronous ZMQ client for async calls
        owner_inst: Any
            the parent object that owns this action
        kwargs:
            additional keyword arguments:

            - `invokation_timeout`: float, default 5.0
                timeout for invokation of action or property read/write
            - `execution_timeout`: float, default 5.0
                timeout for execution of action or property read/write
        """
        action = Thing._set_properties  # type: Action
        resource = action.to_metadata(Thing)
        resource._thing_id = owner_inst.thing_id
        super().__init__(
            resource=resource,
            sync_client=sync_client,
            async_client=async_client,
            owner_inst=owner_inst,
            **kwargs,
        )


class ReadMultipleProperties(ZMQAction):
    """Read multiple properties at once."""

    def __init__(
        self,
        sync_client: SyncZMQClient,
        async_client: AsyncZMQClient,
        owner_inst: Any = None,
        **kwargs,
    ) -> None:
        """
        Initialize a ReadMultipleProperties instance.

        Parameters
        ----------
        sync_client: SyncZMQClient
            synchronous ZMQ client
        async_client: AsyncZMQClient
            asynchronous ZMQ client for async calls
        owner_inst: Any
            the parent object that owns this action
        kwargs:
            additional keyword arguments:

            - `invokation_timeout`: float, default 5.0
                timeout for invokation of action or property read/write
            - `execution_timeout`: float, default 5.0
                timeout for execution of action or property read/write
        """
        action = Thing._get_properties  # type: Action
        resource = action.to_metadata(Thing)
        resource._thing_id = owner_inst.thing_id
        super().__init__(
            resource=resource,
            sync_client=sync_client,
            async_client=async_client,
            owner_inst=owner_inst,
            **kwargs,
        )


__all__ = [
    "ZMQAction",
    "ZMQEvent",
    "ZMQProperty",
]
