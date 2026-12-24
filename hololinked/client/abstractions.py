"""
Abstractions of property, action and events for a client.

Inspired by wotpy repository, needs to be wrapped with descriptors.

MIT License

Copyright (c) 2018 CTIC Centro Tecnologico

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

import asyncio
import contextlib
import threading
import time

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import structlog

from hololinked.constants import Operations
from hololinked.core.utils import CrossLoopEvent
from hololinked.metadata.wot import ActionAffordance, EventAffordance, PropertyAffordance
from hololinked.metadata.wot.forms import Form
from hololinked.utils import get_current_async_loop


class ConsumedThingAction:  # noqa: D101  # Dont add class doc otherwise it will conflict with __doc__ in slots
    # Client side action call abstraction. Subclasss from here to implement protocol specific action call.

    if TYPE_CHECKING:
        # These are declared as __slots__ in the protocol-specific mixin subclasses.
        # Annotated here only so type checkers resolve them on the base type.
        __name__: str
        __qualname__: str
        __doc__: str | None

    def __init__(
        self,
        resource: ActionAffordance,
        owner_inst: Any,
        logger: structlog.stdlib.BoundLogger,
    ) -> None:
        """
        Initialize a consumed thing action.

        Parameters
        ----------
        resource: ActionAffordance
            dataclass TD fragment representing the action (must have forms).
        owner_inst: ConsumedThing
            instance of the owning consumed Thing or `ConsumedThing`
        logger: structlog.stdlib.BoundLogger
            logger instance
        """
        from . import ConsumedThing  # noqa: F401

        self.resource = resource
        self.owner_inst = owner_inst  # type: ConsumedThing
        self.logger = logger
        self.schema_validator = None  # schema_validator

    def get_last_return_value(self, raise_exception: bool = False) -> Any:
        """Retrieve return value of the last call to the action."""
        raise NotImplementedError("implement get_last_return_value per protocol")

    last_return_value = property(
        fget=get_last_return_value,
        doc="cached return value of the last call to the method",
    )
    """cached return value of the last call to the method."""

    def __call__(self, *args, **kwargs) -> Any:
        """
        Invoke action/method on server.

        Parameters
        ----------
        *args: Any
            arguments to the action
        **kwargs: Any
            keyword arguments to the action

        Returns
        -------
        Any
            reply of the action call
        """
        raise NotImplementedError("implement action __call__ per protocol")

    async def async_call(self, *args, **kwargs) -> Any:
        """
        Async invoke action/method on server.

        Asynchronous at the network level, may not necessarily be at the server level.

        Parameters
        ----------
        *args: Any
            arguments to the action
        **kwargs: Any
            keyword arguments to the action

        Returns
        -------
        Any
            reply of the action call
        """
        raise NotImplementedError("implement action async_call per protocol")

    def oneway(self, *args, **kwargs) -> None:
        """
        Only invokes the action on the server and does not wait for reply.

        Neither does the server (need to) reply to this invokation as any responses are not processed.

        Parameters
        ----------
        *args: Any
            arguments to the action
        **kwargs: Any
            keyword arguments to the action
        """
        raise NotImplementedError("implement action oneway call per protocol")

    def noblock(self, *args, **kwargs) -> str:
        """
        Invoke the action and collect the reply later.

        A message ID must be returned by the server to identify the invokation.

        Parameters
        ----------
        *args: Any
            arguments to the action
        **kwargs: Any
            keyword arguments to the action

        Returns
        -------
        str
            id of the request or message (UUID4 as string)
        """
        raise NotImplementedError("implement action noblock call per protocol")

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
        """
        raise NotImplementedError("implement action read_reply per protocol")

    def __hash__(self):
        return hash(self.resource.name)

    def __eq__(self, other):
        if not isinstance(other, ConsumedThingAction):
            return False
        return self.resource.name == other.resource.name


class ConsumedThingProperty:  # noqa: D101 # Dont add class doc otherwise it will conflict with __doc__ in slots
    # property get set abstraction

    if TYPE_CHECKING:
        # These are declared as __slots__ in the protocol-specific mixin subclasses.
        # Annotated here only so type checkers resolve them on the base type.
        __name__: str
        __qualname__: str
        __doc__: str | None

    def __init__(self, resource: PropertyAffordance, owner_inst: Any, logger: structlog.stdlib.BoundLogger) -> None:
        """
        Initialize a consumed thing property.

        Parameters
        ----------
        resource: PropertyAffordance
            dataclass object TD fragment representing the property (must have forms).
        owner_inst: Any
            instance of the owning consumed Thing or `ConsumedThing`
        logger: structlog.stdlib.BoundLogger
            logger instance
        """
        from . import ConsumedThing  # noqa: F401

        self.resource = resource
        self.owner_inst = owner_inst  # type: ConsumedThing
        self.logger = logger

    @property  # i.e. cannot have setter
    def last_read_value(self) -> Any:
        """
        Cache of last read value, updated on each get/read call.

        Does not necessarily reflect the current value on the server.
        """
        raise NotImplementedError("implement last_read_value per protocol")

    def set(self, value: Any) -> None:
        """
        Set or write property value.

        Parameters
        ----------
        value: Any
            value to set
        """
        raise NotImplementedError("implement property set per protocol")

    def get(self) -> Any:
        """
        Get or read property value.

        Returns
        -------
        Any
            property value
        """
        raise NotImplementedError("implement property get per protocol")

    async def async_set(self, value: Any) -> None:
        """
        Async set or write property value.

        Asynchronous at the network level, may not necessarily be at the server level.

        Parameters
        ----------
        value: Any
            value to set
        """
        raise NotImplementedError("implement async property set per protocol")

    async def async_get(self) -> Any:
        """
        Async get or read property value.

        Asynchronous at the network level, may not necessarily be at the server level.

        Returns
        -------
        Any
            property value
        """
        raise NotImplementedError("implement async property get per protocol")

    def noblock_get(self) -> str:
        """
        Get or read property value without blocking.

        Make a request and collect it later and the method returns immediately. Server must return a message ID to
        identify the request.

        Returns
        -------
        str
            id of the request or message (UUID4 as string)
        """
        raise NotImplementedError("implement property noblock get per protocol")

    def noblock_set(self, value: Any) -> str:
        """
        Set or write property value without blocking.

        Make a request and collect it later and the method returns immediately. Server must return a message ID to
        identify the request.

        Parameters
        ----------
        value: Any
            value to set

        Returns
        -------
        str
            id of the request or message (UUID4 as string)
        """
        raise NotImplementedError("implement property noblock set per protocol")

    def oneway_set(self, value: Any) -> None:
        """
        Set property value without waiting for acknowledgement.

        The server also does not (need to) send any reply. There is no guarantee that the property value was set.

        Parameters
        ----------
        value: Any
            value to set
        """
        raise NotImplementedError("implement property oneway set per protocol")

    def observe(self, *callbacks: Callable) -> None:
        """
        Observe property value changes.

        Parameters
        ----------
        *callbacks: Callable
            callback to call when property value changes
        """
        # looks like this will be unused. observe property is done via ConsumedThingEvent
        raise NotImplementedError("implement property observe per protocol")

    def unobserve(self) -> None:
        """Stop observing property value changes."""
        # looks like this will be unused, observe property is done via ConsumedThingEvent
        raise NotImplementedError("implement property unobserve per protocol")

    def read_reply(self, message_id: str, timeout: float | None = None) -> Any:
        """
        Read the reply of the property get or set which was scheduled with `noblock`.

        Parameters
        ----------
        message_id: str
            id of the request or message (UUID4 as string)
        timeout: float | int | None
            timeout in seconds to wait for the reply, None means wait indefinitely

        Returns
        -------
        Any
            reply of the property get or set
        """
        raise NotImplementedError("implement property read_reply per protocol")


@dataclass(eq=False)
class EventSubscription:
    """One open event stream and the callbacks it feeds."""

    event: str
    """event name"""
    callbacks: list[Callable] = field(default_factory=list)
    """callbacks invoked for each event"""
    asynch: bool = False
    """whether the listener is an asyncio task instead of a thread"""
    concurrent: bool = False
    """whether the callbacks run concurrently instead of one after the other"""
    deserialize: bool = True
    """whether the event payload is deserialized before it reaches the callbacks"""
    worker: threading.Thread | asyncio.Task | None = None
    """worker thread or asyncio task handling the event, None if the protocol client delivers events by itself"""
    canceller: Callable[[], None] | None = None
    """unblocks the worker, supplied by the listener or by `ConsumedThingEvent.subscribe()`"""
    created_at: float = field(default_factory=time.time)
    """timestamp when the subscription was created"""
    interrupt: CrossLoopEvent = field(default_factory=CrossLoopEvent)
    """set to ask the listener to stop"""
    stopped: threading.Event = field(default_factory=threading.Event)
    """set once the listener has finished"""

    def __post_init__(self) -> None:
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        """Whether the stream is neither cancelled nor finished, waits for a cancellation in progress."""
        with self._lock:
            return not self.interrupt.is_set() and not self.stopped.is_set()

    def add_callbacks(self, callbacks: list[Callable] | tuple[Callable, ...] | Callable) -> None:
        """
        Add callbacks to this stream.

        Parameters
        ----------
        callbacks: list[Callable] | tuple[Callable, ...] | Callable
            callback or callbacks to add

        Raises
        ------
        TypeError
            if a callback is a coroutine function but the listener is a thread, which cannot await it
        """
        new = list(callbacks) if isinstance(callbacks, (list, tuple)) else [callbacks]
        if not self.asynch:
            for callback in new:
                if asyncio.iscoroutinefunction(callback):
                    raise TypeError(
                        f"{callback} is a coroutine function, but {self.event} is subscribed in threaded mode. "
                        + "Use a normal function or subscribe with asynch=True."
                    )
        self.callbacks.extend(new)  # ty: ignore[invalid-argument-type]

    def cancel(self) -> None:
        """
        Stop this stream, and thereby all callbacks sharing it.

        Returns without waiting for the listener to finish, use `stopped` for that. Safe to call from any thread
        and from within a callback.
        """
        # interrupt goes first, a listener woken up by the canceller must be able to tell it from a connection failure
        with self._lock:
            self.interrupt.set()
            if self.canceller:
                self.canceller()


class ConsumedThingEvent:  # noqa: D101 # Dont add class doc otherwise it will conflict with __doc__ in slots
    # event subscription

    if TYPE_CHECKING:
        # These are declared as __slots__ in the protocol-specific mixin subclasses.
        # Annotated here only so type checkers resolve them on the base type.
        __name__: str
        __qualname__: str
        __doc__: str | None

    def __init__(
        self,
        resource: EventAffordance | PropertyAffordance,
        logger: structlog.stdlib.BoundLogger,
        owner_inst: Any,
    ) -> None:
        """
        Initialize a consumed thing event.

        Parameters
        ----------
        resource: EventAffordance | PropertyAffordance
            dataclass object representing the event or an observable property
        logger: structlog.stdlib.BoundLogger
            logger instance
        owner_inst: Any
            the parent object that owns this event
        """
        from . import ConsumedThing  # noqa: F401

        self.resource = resource
        self.logger = logger
        self.owner_inst = owner_inst  # type: ConsumedThing
        self.subscriptions = []  # type: list[EventSubscription]
        self._subscribe_lock = threading.Lock()  # only for subscribe() and unsubscribe(), so that they never overlap

    def subscribe(
        self,
        callbacks: list[Callable] | Callable,
        asynch: bool = False,
        concurrent: bool = False,
        deserialize: bool = True,
        create_new_connection: bool = False,
    ) -> EventSubscription:
        """
        Subscribe to the event.

        The oldest open event stream is shared, subscribing again adds the callbacks to it unless a new connection
        is requested.

        Parameters
        ----------
        callbacks: list[Callable] | Callable
            callback or list of callbacks to add
        asynch: bool
            whether to start an async(-io task) event listener instead of a threaded listener
        concurrent: bool
            - asyncio - if `True`, each callback is scheduled as a separate task, if `False` they are awaited sequentially.
            - threading - if `True`, each callback is called in a separate thread, if `False` they are called sequentially.
        deserialize: bool
            if `False`, event payload is passed to the callbacks as raw bytes, if `True` it is deserialized
        create_new_connection: bool
            if `True`, open another event stream even if there is one already

        Returns
        -------
        EventSubscription
            the event stream feeding the callbacks. The same object is returned for each call that shares the stream.

        Raises
        ------
        ValueError
            if no form is found for the event subscription, or if the shared event stream is already open with
            different options
        TypeError
            if a callback is a coroutine function and `asynch` is `False`
        """
        op = Operations.observeproperty if isinstance(self.resource, PropertyAffordance) else Operations.subscribeevent
        form = self.resource.retrieve_form(op, None)
        if form is None:
            raise ValueError(f"No form found for {op} operation for {self.resource.name}")
        # raises already here if there is no running loop, before anything is registered
        loop = asyncio.get_running_loop() if asynch else None
        with self._subscribe_lock:
            subscription = next((s for s in list(self.subscriptions) if s.active), None)
            if subscription and not create_new_connection:
                if (subscription.asynch, subscription.concurrent, subscription.deserialize) != (
                    asynch,
                    concurrent,
                    deserialize,
                ):
                    raise ValueError(
                        f"{self.resource.name} is already subscribed with asynch={subscription.asynch}, "
                        + f"concurrent={subscription.concurrent}, deserialize={subscription.deserialize}. "
                        + "Use the same options, unsubscribe first or set create_new_connection=True."
                    )
                if isinstance(subscription.worker, asyncio.Task) and subscription.worker.get_loop() is not loop:
                    raise ValueError(
                        f"{self.resource.name} is already subscribed in another event loop. "
                        + "Unsubscribe first or set create_new_connection=True."
                    )
                subscription.add_callbacks(callbacks)
                return subscription
            subscription = EventSubscription(
                event=self.resource.name,
                asynch=asynch,
                concurrent=concurrent,
                deserialize=deserialize,
            )
            subscription.add_callbacks(callbacks)
            self.subscriptions.append(subscription)
            try:
                self.start_worker(form, subscription)
            except BaseException:
                self.finish_worker(subscription)
                raise
            return subscription

    def unsubscribe(self) -> None:
        """Unsubscribe from the event, cancelling all of its subscriptions."""
        with self._subscribe_lock:
            for subscription in list(self.subscriptions):
                try:
                    subscription.cancel()
                except Exception as ex:
                    self.logger.error(f"Error cancelling subscription to {subscription.event} - {ex}", exc_info=True)

    def start_worker(self, form: Form, subscription: EventSubscription) -> None:
        """
        Start listening to events in a thread or an asyncio task, as requested by the subscription.

        Parameters
        ----------
        form: Form
            form to use for event subscription
        subscription: EventSubscription
            the subscription to serve
        """
        if subscription.asynch:
            loop = asyncio.get_running_loop()
            task = loop.create_task(self.async_listen(form, subscription))

            def cancel_task() -> None:
                if loop.is_closed():  # the task will never run again
                    self.finish_worker(subscription)
                else:
                    loop.call_soon_threadsafe(task.cancel)

            # not a finally within the coroutine, which never runs if the task is cancelled before its first step
            task.add_done_callback(
                lambda task: self.finish_worker(subscription, None if task.cancelled() else task.exception())
            )
            subscription.worker = task
            subscription.canceller = cancel_task
        else:

            def listen_in_thread() -> None:
                try:
                    self.listen(form, subscription)
                except Exception as ex:  # noqa: BLE001
                    self.finish_worker(subscription, ex)
                else:
                    self.finish_worker(subscription)

            subscription.worker = threading.Thread(target=listen_in_thread, daemon=True)
            subscription.worker.start()

    def finish_worker(self, subscription: EventSubscription, ex: BaseException | None = None) -> None:
        """
        Remove a subscription whose listener has ended and mark it as stopped.

        Does not interrupt a running listener, use `EventSubscription.cancel()` for that.

        Parameters
        ----------
        subscription: EventSubscription
            the subscription which was served
        ex: BaseException | None
            the exception that ended the listener, if any
        """
        # closing a connection under a blocked read can fail that read in many ways, only unexpected ones are logged
        if ex and not subscription.interrupt.is_set():
            self.logger.error(f"Event listener for {subscription.event} failed - {ex}", exc_info=ex)
        with contextlib.suppress(ValueError):  # already finished
            self.subscriptions.remove(subscription)
        subscription.stopped.set()

    def listen(self, form: Form, subscription: EventSubscription) -> None:
        """
        Listen to events and call the callbacks in threaded mode.

        This method needs to be invoked by the `subscribe()` method. Use `async_listen()` for asyncio mode.

        Parameters
        ----------
        form: Form
            form to use for event subscription
        subscription: EventSubscription
            the subscription to serve. Implementations set the `canceller` and then
            check `interrupt`, so that a cancellation while connecting is not lost.
        """
        raise NotImplementedError("implement listen per protocol")

    async def async_listen(self, form: Form, subscription: EventSubscription) -> None:
        """
        Listen to events and call the callbacks.

        This method needs to be invoked by the `subscribe()` method in asyncio mode. Use `listen()` for threaded mode.

        Parameters
        ----------
        form: Form
            form to use for event subscription
        subscription: EventSubscription
            the subscription to serve.
        """
        raise NotImplementedError("implement async_listen per protocol")

    def schedule_callbacks(self, callbacks: list[Callable], event_data: Any, concurrent: bool = False) -> None:
        """
        Schedule the callbacks to be called with the event data.

        Parameters
        ----------
        callbacks: list[Callable]
            list of callbacks to call
        event_data: Any
            event data to pass to the callbacks
        concurrent: bool
            whether to run each callback in a separate thread concurrently
        """
        for cb in callbacks:
            try:
                if not concurrent:
                    cb(event_data)
                else:
                    threading.Thread(target=cb, args=(event_data,)).start()
            except Exception as ex:
                self.logger.error(f"Error occurred in callback {cb} - {ex}", exc_info=True)

    async def async_schedule_callbacks(self, callbacks, event_data: Any, concurrent: bool = False) -> None:
        """
        Async schedule the callbacks to be called with the event data.

        Parameters
        ----------
        callbacks: list[Callable]
            list of callbacks to call
        event_data: Any
            event data to pass to the callbacks
        concurrent: bool
            whether to run each callback in a separate asyncio task concurrently
        """
        loop = get_current_async_loop()
        for cb in callbacks:
            try:
                if concurrent:
                    if asyncio.iscoroutinefunction(cb):
                        loop.create_task(cb(event_data))
                    else:
                        loop.run_in_executor(None, cb, event_data)
                elif asyncio.iscoroutinefunction(cb):
                    await cb(event_data)
                else:
                    cb(event_data)
            except Exception as ex:
                self.logger.error(f"Error occurred in callback {cb} - {ex}", exc_info=True)

    def add_callbacks(self, callbacks: list[Callable] | Callable) -> None:
        """
        Add callbacks to the oldest open event stream, whichever options it was opened with.

        Parameters
        ----------
        callbacks: list[Callable] | Callable
            callback or list of callbacks to add

        Raises
        ------
        RuntimeError
            if there is no open event stream
        TypeError
            if a callback is a coroutine function and the event stream is a threaded one
        """
        subscription = next((s for s in list(self.subscriptions) if s.active), None)
        if subscription is None:
            raise RuntimeError(f"No open subscription to {self.resource.name} to add callbacks to")
        subscription.add_callbacks(callbacks)


@dataclass
class SSE:
    """Dataclass representing a server sent event and the data used to invoke event callbacks."""

    event: str
    """event name, defaults to message"""
    raw: bytes
    """event payload as received, defaults to empty bytes"""
    data: Any
    """deserialized event payload, same as `raw` if deserialization was not requested, defaults to None"""
    id: str | int | None
    """unique event id, defaults to None"""
    retry: int | None
    """reconnection time in milliseconds, defaults to None, currently unused."""

    __slots__ = ("data", "event", "id", "raw", "retry")

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        """Reset to default/empty values."""
        self.event = "message"
        self.raw = b""
        self.data = None
        self.id = None
        self.retry = None

    def flush(self) -> dict[str, Any] | None:
        """
        Obtain the event payload as dictionary and reset to default values.

        Returns
        -------
        dict[str, Any] | None
            dictionary with keys - `event`, `raw`, `data`, `id`, `retry` if event has a payload or id, None otherwise
        """
        if not self.raw and self.id is None:
            return None
        payload = {
            "event": self.event,
            "raw": self.raw,
            "data": self.data,
            "id": self.id,
            "retry": self.retry,
        }
        # reset to default for next event
        self.clear()
        return payload
