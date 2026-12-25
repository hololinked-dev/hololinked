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
import itertools
import threading
import time

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import structlog

from hololinked.constants import Operations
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
    """
    Callbacks subscribed to an event, along with their options.

    Subscriptions may share a connection, which is handled by the worker. Call `add_callbacks` to add callbacks to this
    subscription, and `cancel` to stop it without affecting the others.
    """

    event: str
    """event name"""
    callbacks: list[Callable] = field(default_factory=list)
    """callbacks invoked for each event"""
    asynch: bool = False
    """whether the worker is an asyncio task instead of a thread"""
    concurrent: bool = False
    """whether the callbacks run concurrently instead of one after the other"""
    deserialize: bool = True
    """whether the event payload is deserialized before it reaches the callbacks"""
    worker: threading.Thread | asyncio.Task | None = None
    """worker thread or asyncio task handling the event, None if the protocol client delivers events by itself"""
    created_at: float = field(default_factory=time.time)
    """timestamp when the subscription was created"""
    stopped: threading.Event = field(default_factory=threading.Event)
    """set once cancelled, or once the worker has finished if no other subscription uses it"""

    worker_id: str = field(kw_only=True)
    """ID of the worker serving this subscription, which is the name of the thread or the asyncio task"""
    consumer: "ConsumedThingEvent" = field(repr=False, kw_only=True)
    """the consumed event that was subscribed to"""
    logger: structlog.stdlib.BoundLogger = field(repr=False, kw_only=True)
    """logger of the consumed event"""

    @property
    def active(self) -> bool:
        """Whether the subscription is neither cancelled nor finished, waits for a cancellation in progress."""
        with self.consumer._lock:
            return not self.stopped.is_set() and self.consumer.is_worker_active(self.worker_id)

    def add_callbacks(self, callbacks: list[Callable] | tuple[Callable, ...] | Callable) -> None:
        """
        Add callbacks to this subscription.

        Parameters
        ----------
        callbacks: list[Callable] | tuple[Callable, ...] | Callable
            callback or callbacks to add

        Raises
        ------
        TypeError
            if a callback is a coroutine function but the worker is a thread, which cannot await it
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

    def schedule_callbacks(self, event_data: "SSE") -> None:
        """
        Call the callbacks with the event data, each in a separate thread if `concurrent` is `True`.

        Parameters
        ----------
        event_data: SSE
            the received event, already prepared according to `deserialize`. Callbacks are not called if it has an
            error.
        """
        if event_data.error:
            self.logger.error(
                f"Not scheduling callbacks for {self.event} due to error in event data - {event_data.error}",
                exc_info=event_data.error,
            )
            return
        for cb in self.callbacks:
            if not self.active:  # cancelled by a previous callback
                break
            try:
                if not self.concurrent:
                    cb(event_data)
                else:
                    threading.Thread(target=cb, args=(event_data,)).start()
            except Exception as ex:
                self.logger.error(f"Error occurred in callback {cb} - {ex}", exc_info=True)

    async def async_schedule_callbacks(self, event_data: "SSE") -> None:
        """
        Call or await the callbacks with the event data, each in a separate asyncio task if `concurrent` is `True`.

        Parameters
        ----------
        event_data: SSE
            the received event, already prepared according to `deserialize`. Callbacks are not called if it has an
            error.
        """
        if event_data.error:
            self.logger.error(
                f"Not scheduling callbacks for {self.event} due to error in event data - {event_data.error}",
                exc_info=event_data.error,
            )
            return
        loop = get_current_async_loop()
        for cb in self.callbacks:
            if not self.active:  # cancelled by a previous callback
                break
            try:
                if self.concurrent:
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

    def cancel(self) -> None:
        """
        Stop this subscription, the connection is closed if no other subscription uses it.

        Returns without waiting for the message handling worker to finish, use `stopped` to check for that. A callback
        that is already running may still finish.
        """
        with self.consumer._lock:
            if self.stopped.is_set():
                return
            if any(s is not self for s in self.consumer.get_subscriptions(self.worker_id)):
                self.consumer.subscriptions.remove(self)
                self.stopped.set()
            else:
                self.consumer.cancel_worker(self.worker_id)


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
        self._workers = {}  # type: dict[str, Callable[[], None] | None]
        # active workers by ID, along with the function that unblocks them
        self._worker_count = itertools.count(1)
        self._lock = threading.RLock()  # for subscriptions and workers, never held while callbacks run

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

        Subscribing again reuses the oldest open connection unless a new one is requested. Threaded and asyncio
        subscriptions do not share a connection, neither do subscriptions in different event loops.

        Parameters
        ----------
        callbacks: list[Callable] | Callable
            callback or list of callbacks to add
        asynch: bool
            whether to receive the events in an asyncio task instead of a thread
        concurrent: bool
            - asyncio - if `True`, each callback is scheduled as a separate task, if `False` they are awaited sequentially.
            - threading - if `True`, each callback is called in a separate thread, if `False` they are called sequentially.
        deserialize: bool
            if `False`, event payload is passed to the callbacks as raw bytes, if `True` it is deserialized
        create_new_connection: bool
            if `True`, open another connection even if there is one already

        Returns
        -------
        EventSubscription
            a new subscription for the given callbacks, use its `cancel()` to stop only these callbacks

        Raises
        ------
        ValueError
            if no form is found for the event subscription
        TypeError
            if a callback is a coroutine function and `asynch` is `False`
        """
        op = Operations.observeproperty if isinstance(self.resource, PropertyAffordance) else Operations.subscribeevent
        form = self.resource.retrieve_form(op, None)
        if form is None:
            raise ValueError(f"No form found for {op} operation for {self.resource.name}")
        # raises already here if there is no running loop, before anything is registered
        loop = asyncio.get_running_loop() if asynch else None
        with self._lock:
            worker, worker_id = None, None
            if not create_new_connection:
                worker, worker_id = next(
                    (
                        (s.worker, s.worker_id)
                        for s in self.subscriptions
                        if s.active
                        and s.asynch == asynch
                        and (not isinstance(s.worker, asyncio.Task) or s.worker.get_loop() is loop)
                    ),
                    (None, None),
                )
            worker_id = worker_id or f"{self.resource.name}-worker-{next(self._worker_count)}"
            subscription = EventSubscription(
                event=self.resource.name,
                consumer=self,
                worker=worker,
                worker_id=worker_id,
                logger=self.logger,
                asynch=asynch,
                concurrent=concurrent,
                deserialize=deserialize,
            )
            subscription.add_callbacks(callbacks)
            self.subscriptions.append(subscription)
            if self.is_worker_active(worker_id):
                return subscription
            self._workers[worker_id] = None
            try:
                self.start_worker(form, subscription)
            except BaseException:
                self.finish_worker(worker_id)
                raise
            return subscription

    def unsubscribe(self) -> None:
        """Unsubscribe from the event, cancelling all of its subscriptions."""
        with self._lock:
            for worker_id in list(self._workers):
                try:
                    self.cancel_worker(worker_id)
                except Exception as ex:
                    self.logger.error(f"Error cancelling subscription to {self.resource.name} - {ex}", exc_info=True)

    def start_worker(self, form: Form, subscription: EventSubscription) -> None:
        """
        Start listening to events in a thread or an asyncio task, as requested by the subscription.

        Not threadsafe for an end-user caller. Consider using `subscribe()` to manage subscriptions safely.

        Parameters
        ----------
        form: Form
            form to use for event subscription
        subscription: EventSubscription
            the subscription to serve
        """
        worker_id = subscription.worker_id
        if subscription.asynch:
            loop = asyncio.get_running_loop()
            task = loop.create_task(self.async_listen(form, worker_id), name=worker_id)

            def cancel_task() -> None:
                if loop.is_closed():  # the task will never run again
                    self.finish_worker(worker_id)
                else:
                    loop.call_soon_threadsafe(task.cancel)

            subscription.worker = task
            self.set_cancel_worker(worker_id, cancel_task)
            # not a finally within the coroutine, which never runs if the task is cancelled before its first step
            task.add_done_callback(
                lambda task: self.finish_worker(worker_id, None if task.cancelled() else task.exception())
            )
        else:

            def listen_in_thread() -> None:
                try:
                    self.listen(form, worker_id)
                except Exception as ex:  # noqa: BLE001
                    self.finish_worker(worker_id, ex)
                else:
                    self.finish_worker(worker_id)

            subscription.worker = threading.Thread(target=listen_in_thread, name=worker_id, daemon=True)
            subscription.worker.start()

    def finish_worker(self, worker_id: str, ex: BaseException | None = None) -> None:
        """
        Remove the subscriptions of a worker that has ended and mark them as stopped.

        Does not interrupt a running worker, use `cancel_worker()` for that.

        Parameters
        ----------
        worker_id: str
            ID of the worker that has ended
        ex: BaseException | None
            the exception that ended the worker, if any
        """
        with self._lock:
            # closing a connection under a blocked read can fail that read in many ways, only unexpected ones are logged
            if ex and self.is_worker_active(worker_id):
                self.logger.error(f"Event worker for {self.resource.name} failed - {ex}", exc_info=ex)
            self._workers.pop(worker_id, None)
            for subscription in list(self.subscriptions):
                if subscription.worker_id == worker_id:
                    self.subscriptions.remove(subscription)
                    subscription.stopped.set()

    def is_worker_active(self, worker_id: str) -> bool:
        """
        Whether the worker is active, listening loops must stop once this is `False`.

        Parameters
        ----------
        worker_id: str
            ID of the worker

        Returns
        -------
        bool
            `False` if the worker was cancelled or has ended
        """
        return worker_id in self._workers

    def set_cancel_worker(self, worker_id: str, canceller: Callable[[], None]) -> None:
        """
        Set the function that unblocks a worker when it is cancelled, ignored if it is cancelled already.

        Parameters
        ----------
        worker_id: str
            ID of the worker
        canceller: Callable[[], None]
            function that unblocks the worker, for example by closing its connection
        """
        with self._lock:
            if self.is_worker_active(worker_id):
                self._workers[worker_id] = canceller

    def cancel_worker(self, worker_id: str) -> None:
        """
        Stop a worker, without waiting for it to finish.

        Parameters
        ----------
        worker_id: str
            ID of the worker, ignored if it is not active
        """
        with self._lock:
            # removed first, a worker woken up by the canceller must be able to tell it from a connection failure
            canceller = self._workers.pop(worker_id, None)
            if canceller:
                canceller()

    def get_subscriptions(self, worker_id: str) -> list[EventSubscription]:
        """
        Get the subscriptions served by a worker.

        Parameters
        ----------
        worker_id: str
            ID of the worker

        Returns
        -------
        list[EventSubscription]
            the subscriptions, empty if the worker is not active
        """
        if not self.is_worker_active(worker_id):
            return []
        return [subscription for subscription in list(self.subscriptions) if subscription.worker_id == worker_id]

    def listen(self, form: Form, worker_id: str) -> None:
        """
        Listen to events and call the callbacks in threaded mode.

        This method needs to be invoked by the `subscribe()` method. Use `async_listen()` for asyncio mode.

        Parameters
        ----------
        form: Form
            form to use for event subscription
        worker_id: str
            ID of this worker. Implementations call `set_cancel_worker()` and then
            check `is_worker_active()`, so that a cancellation while connecting is not lost.
        """
        raise NotImplementedError("implement listen per protocol")

    async def async_listen(self, form: Form, worker_id: str) -> None:
        """
        Listen to events and call the callbacks.

        This method needs to be invoked by the `subscribe()` method in asyncio mode. Use `listen()` for threaded mode.

        Parameters
        ----------
        form: Form
            form to use for event subscription
        worker_id: str
            ID of this worker. Implementations check `is_worker_active()` before waiting for the next event, as a
            callback may swallow the cancellation of the task.
        """
        raise NotImplementedError("implement async_listen per protocol")


@dataclass
class SSE:
    """Dataclass representing a server sent event and the data used to invoke event callbacks."""

    event: str
    """event name, defaults to message"""
    raw: bytes
    """event payload as received, defaults to empty bytes"""
    content_type: str
    """content type of the event payload's raw bytes, defaults to application/json"""
    data: Any
    """deserialized event payload, same as `raw` if deserialization was not requested, defaults to None"""
    error: Exception | None
    """exception raised while processing the event, callbacks are not called in that case, defaults to None"""
    id: str | int | None
    """unique event id, defaults to None"""
    retry: int | None
    """reconnection time in milliseconds, defaults to None, currently unused."""

    __slots__ = ("content_type", "data", "error", "event", "id", "raw", "retry")

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        """Reset to default/empty values."""
        self.event = "message"
        self.raw = b""
        self.content_type = "application/json"
        self.data = None
        self.error = None
        self.id = None
        self.retry = None

    def flush(self) -> dict[str, Any] | None:
        """
        Obtain the event payload as dictionary and reset to default values.

        Returns
        -------
        dict[str, Any] | None
            dictionary with keys - `event`, `raw`, `content_type`, `data`, `error`, `id`, `retry` if event has a payload or
            id, None otherwise
        """
        if not self.raw and self.id is None:
            return None
        payload = {
            "event": self.event,
            "raw": self.raw,
            "content_type": self.content_type,
            "data": self.data,
            "error": self.error,
            "id": self.id,
            "retry": self.retry,
        }
        # reset to default for next event
        self.clear()
        return payload
