"""HTTP(s) server exposing `Thing`s over HTTP 1.1, along with its application router."""

import asyncio
import inspect
import socket
import ssl
import warnings

from copy import deepcopy
from typing import Any, Iterable, Self, Type, cast

import structlog


# from tornado_http2.server import Server as TornadoHTTP2Server
from descriptorkit.parameters import ClassSelector, IPAddress
from tornado import ioloop
from tornado.httpserver import HTTPServer as TornadoHTTP1Server
from tornado.web import Application

from hololinked.config import global_config
from hololinked.constants import HTTP_METHODS
from hololinked.core.actions import Action
from hololinked.core.events import Event
from hololinked.core.interfaces import BaseProtocolServer
from hololinked.core.property import Property
from hololinked.core.thing import Thing
from hololinked.metadata.wot import ActionAffordance, EventAffordance, PropertyAffordance
from hololinked.server.http.config import HandlerMetadata, RuntimeConfig
from hololinked.server.http.handlers import (
    ActionHandler,
    BaseHandler,
    EventHandler,
    LivenessProbeHandler,
    PropertyHandler,
    ReadinessProbeHandler,
    RWMultiplePropertiesHandler,
    StopHandler,
    ThingDescriptionHandler,
)
from hololinked.server.http.services import ThingDescriptionService
from hololinked.server.security import Security
from hololinked.utils import (
    get_current_async_loop,
    issubklass,
    pep8_to_dashed_name,
    run_callable_somehow,
)


class HTTPServer(BaseProtocolServer):
    """
    HTTP(s) server to expose `Thing` over HTTP protocol. Supports HTTP 1.1.

    Use `add_thing`, or `add_property` or `add_action` or `add_event` methods to add things to the server.
    """

    address = IPAddress(default="0.0.0.0", doc="IP address")  # type: str
    # SAST(id='hololinked.server.http.HTTPServer.address', description='B104:hardcoded_bind_all_interfaces', tool='bandit')
    """IP address, especially to bind to all interfaces or not"""

    ssl_context = ClassSelector(
        class_=ssl.SSLContext,
        default=None,
        allow_None=True,
    )  # type: ssl.SSLContext | None
    """SSL context to provide encrypted communication"""

    config = ClassSelector(
        class_=RuntimeConfig,
        default=None,
        allow_None=True,
    )  # type: RuntimeConfig
    """Runtime configuration for the HTTP server. See `hololinked.server.http.config.RuntimeConfig` for details"""

    def __init__(
        self,
        *,
        port: int = 8080,
        address: str = "0.0.0.0",  # SAST(id='hololinked.server.http.HTTPServer.__init__.address', description='B104:hardcoded_bind_all_interfaces', tool='bandit')
        things: list[Thing] | None = None,
        # host: Optional[str] = None,
        logger: structlog.stdlib.BoundLogger | None = None,
        ssl_context: ssl.SSLContext | None = None,
        security_schemes: list[Security] | None = None,
        # protocol_version : int = 1, network_interface : str = 'Ethernet',
        allowed_clients: str | Iterable[str] | None = None,
        config: dict[str, Any] | None = None,
        **kwargs,
    ) -> None:
        """
        Initialize the HTTP server.

        Parameters
        ----------
        port: int, default 8080
            the port at which the server should be run
        address: str, default 0.0.0.0
            IP address, use 0.0.0.0 to bind to all interfaces to expose the server to other devices in the network
            and 127.0.0.1 to bind only to localhost
        logger: structlog.stdlib.BoundLogger, optional
            structlog.stdlib.BoundLogger instance
        ssl_context: ssl.SSLContext
            SSL context to provide encrypted communication
        security_schemes: list[Security], optional
            list of security schemes to be used by the server. If None, no security scheme is used.
        allowed_clients: List[str]
            serves request and sets CORS only from these clients, other clients are reject with 403. Unlike pure CORS
            feature, the server resource is not even executed if the client is not an allowed client.
        **kwargs:
            additional keyword arguments for server configuration. Usually:

            - `property_handler`: `BaseHandler` | `PropertyHandler`, optional.
                custom web request handler for property read-write
            - `action_handler`: `BaseHandler` | `ActionHandler`, optional.
                custom web request handler for action
            - `event_handler`: `EventHandler` | `BaseHandler`, optional.
                custom event handler for sending HTTP SSE

            or RuntimeConfig attributes can be passed as keyword arguments.
        """
        default_config: dict[str, Any] = dict(
            cors=global_config.ALLOW_CORS,
            property_handler=kwargs.get("property_handler", PropertyHandler),
            action_handler=kwargs.get("action_handler", ActionHandler),
            event_handler=kwargs.get("event_handler", EventHandler),
            thing_description_handler=kwargs.get("thing_description_handler", ThingDescriptionHandler),
            RW_multiple_properties_handler=kwargs.get("RW_multiple_properties_handler", RWMultiplePropertiesHandler),
            liveness_probe_handler=kwargs.get("liveness_handler", LivenessProbeHandler),
            readiness_probe_handler=kwargs.get("readiness_handler", ReadinessProbeHandler),
            stop_handler=kwargs.get("stop_handler", StopHandler),
            thing_description_service=kwargs.get("thing_description_service", ThingDescriptionService),
            allowed_clients=allowed_clients,
            security_schemes=security_schemes,
        )
        default_config.update(config or dict())
        # need to be extended when more options are added
        super().__init__(
            port=port,
            address=address,
            logger=logger,
            ssl_context=ssl_context,
            config=RuntimeConfig(**default_config),
        )

        self._IP = f"{self.address}:{self.port}"  # TODO, remove this variable later?
        self.config.server_id = self._IP
        if self.logger is None:
            self.logger = structlog.get_logger().bind(component="http-server", host=f"{self.address}:{self.port}")

        self.tornado_instance = None
        self.app = Application(
            handlers=[
                (
                    r"/stop",
                    self.config.stop_handler,
                    dict(config=self.config, logger=self.logger, owner_inst=self),
                ),
                (
                    r"/liveness",
                    self.config.liveness_probe_handler,
                    dict(config=self.config, logger=self.logger, owner_inst=self),
                ),
                (
                    r"/readiness",
                    self.config.readiness_probe_handler,
                    dict(config=self.config, logger=self.logger, owner_inst=self),
                ),
            ]
        )
        self.router = ApplicationRouter(self.app, self)

        self.add_things(*(things or []))

    @classmethod
    def from_params(cls, id: str, params: str | int | dict | list[str] | None) -> Self:
        # docstring already there in base
        if isinstance(params, int):
            params = dict(port=params)
        elif not isinstance(params, dict):
            raise ValueError("HTTP server parameters must be supplied as a dict or just the port as an integer.")
        return cls(**params)

    def welcome_lines(self) -> list[str]:
        # docstring already there in base
        td_path = "/resources/wot-td?ignore_errors=true"
        lines = ["", "📡 HTTP:"]
        for thing in self.things.values():
            lines.append(f"   ➜ Local:   {self.router.get_basepath(use_localhost=True)}/{thing.id}{td_path}")
            lines.append(f"   ➜ Network: {self.router.get_basepath()}/{thing.id}{td_path}")
        return lines

    async def setup(self) -> None:
        """
        Check if all the requirements are met before starting the server, auto invoked by listen().

        Raises
        ------
        ValueError
            if a `Thing` to be served is not bound to an event loop
        """
        # Add only those code here that needs to be redone always before restarting the server.
        # One time creation attributes/activities must be in init

        # Comments are above the relevant lines, not below
        # 1. clear the event loop in case any pending tasks exist, also restarting with same
        # event loop is buggy, so we remove it.
        ioloop.IOLoop.clear_current()
        # 2. sets async loop for a non-possessing thread as well
        self.serving_loop = get_current_async_loop()  # type: asyncio.AbstractEventLoop
        # 3. every thing must already be bound to an eventloop
        for thing in self.things.values():
            if not thing.eventloop:
                raise ValueError(f"You need to expose thing {thing.id} via an EventLoop before trying to serve it")
        # 4. finally also get a reference of the event loop from tornado
        self.tornado_event_loop = ioloop.IOLoop.current()

        self.tornado_instance = TornadoHTTP1Server(self.app, ssl_options=self.ssl_context)  # type: TornadoHTTP1Server

    async def start(self) -> None:
        await self.setup()
        if self.tornado_instance is None:
            raise RuntimeError("tornado server was not created by setup(), cannot start")
        self.tornado_instance.listen(port=self.port, address=self.address)
        self.logger.info(f"started HTTP webserver at {self._IP}, ready to receive requests.")

    def stop(self, attempt_async_stop: bool = True) -> None:
        """
        Stop the HTTP server - unreliable, use `async_stop()` if possible.

        A stop handler at the path `/stop` with POST method is already implemented that invokes this
        method for the clients.

        Parameters
        ----------
        attempt_async_stop: bool, default `True`
            if `True`, attempts to run the `async_stop` method to close all connections gracefully.
        """
        if attempt_async_stop:
            run_callable_somehow(self.async_stop())
            return
        run_callable_somehow(self.shutdown_tornado())

    async def async_stop(self) -> None:
        """
        Stop the HTTP server.

        A stop handler at the path `/stop` with POST method is already implemented
        that invokes this method for the clients.
        """
        if not self.tornado_instance:
            return
        if self.serving_loop.is_running() and self.serving_loop is not asyncio.get_running_loop():
            await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(self.shutdown_tornado(), self.serving_loop))
            return
        await self.shutdown_tornado()

    async def shutdown_tornado(self) -> None:
        """Stop listening and close every open connection."""
        if not self.tornado_instance:  # type gaurd, not a real logic.
            return
        try:
            self.tornado_instance.stop()
            await self.tornado_instance.close_all_connections()
        except Exception as ex:
            self.logger.error(
                "error while stopping tornado server, use stop() method "
                + f"from hololinked.server and do not reuse the port - {ex}"
            )

    def _inject_security_schemes(
        self,
        handler: type[BaseHandler],
        kwargs: dict[str, Any],
        security_schemes: list[Security] | None,
        override_default_security: bool,
        thing_id: str | None,
    ) -> None:
        if override_default_security and not security_schemes:
            raise ValueError("override_default_security requires at least one security scheme")
        if not security_schemes:
            return
        parameters = inspect.signature(handler.initialize).parameters.values()
        if not any(p.name == "security_schemes" or p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters):
            raise TypeError(f"handler {handler.__name__} must accept security_schemes in its initialize method")
        known = list(self.config.security_schemes or [])
        if thing_id:
            known += self.router.registered_security_schemes(thing_id)
        for scheme in security_schemes:
            name = getattr(scheme, "name", None)
            for other in known:
                same_name = getattr(other, "name", None) == name
                if other is not scheme and same_name and other.model_dump() != scheme.model_dump():
                    raise ValueError(
                        f"security scheme name {name} is already used by a different security scheme, "
                        + "give each security scheme its own name"
                    )
        # injected only when an endpoint asks for it, handlers with an older initialize signature keep working
        if override_default_security:
            kwargs["security_schemes"] = list(security_schemes)
            return
        schemes = list(self.config.security_schemes or [])
        for scheme in security_schemes:
            if not any(scheme is known for known in schemes):
                schemes.append(scheme)
        kwargs["security_schemes"] = schemes

    def add_property(
        self,
        URL_path: str,
        property: Property | PropertyAffordance,
        http_methods: str | tuple[str, ...] = ("GET", "PUT"),
        handler: type[BaseHandler] = PropertyHandler,
        security_schemes: list[Security] | None = None,
        override_default_security: bool = False,
        **kwargs,
    ) -> None:
        """
        Add a property to be accessible by HTTP.

        Parameters
        ----------
        URL_path: str
            URL path to access the property
        property: Property | PropertyAffordance
            Property (object) to be served or its JSON representation
        http_methods: Tuple[str, str, str]
            tuple of http methods to be used for read, write and delete. Use None or omit HTTP method for
            unsupported operations. For example - for readonly property use ('GET', None, None) or ('GET',)
        handler: BaseHandler | PropertyHandler, optional
            custom handler for the property, otherwise the default handler will be used
        security_schemes: list[Security], optional
            security schemes of this endpoint, accepted in addition to the server's security schemes
        override_default_security: bool, default `False`
            if `True`, only `security_schemes` are accepted for this endpoint and the server's are ignored
        kwargs: dict
            additional keyword arguments to be passed to the handler's __init__

        Raises
        ------
        TypeError
            if `property` is not a `Property`/`PropertyAffordance`, or `handler` is not a `BaseHandler` subclass
        ValueError
            if the read, write or delete HTTP method is not one the operation allows,
            or if `override_default_security` is `True` without any `security_schemes`,
            or if a security scheme name is already used by a different security scheme
        """
        if not isinstance(property, (Property, PropertyAffordance)):
            raise TypeError(f"property should be of type Property, given type {type(property)}")
        if not issubklass(handler, BaseHandler):
            raise TypeError(f"handler should be subclass of BaseHandler, given type {type(handler)}")
        if isinstance(property, Property):
            affordance = cast(PropertyAffordance, property.to_metadata())
        else:
            affordance = property
        read_http_method = write_http_method = delete_http_method = None
        http_methods = self.router.adapt_http_methods(http_methods)
        if len(http_methods) == 1:
            read_http_method = http_methods[0]
        elif len(http_methods) == 2:
            read_http_method, write_http_method = http_methods
        elif len(http_methods) == 3:
            read_http_method, write_http_method, delete_http_method = http_methods
        if read_http_method != "GET":
            raise ValueError("read method should be GET")
        if write_http_method and write_http_method not in ["POST", "PUT"]:
            raise ValueError("write method should be POST or PUT")
        if delete_http_method and delete_http_method != "DELETE":
            raise ValueError("delete method should be DELETE")
        self._inject_security_schemes(
            handler, kwargs, security_schemes, override_default_security, getattr(affordance, "thing_id", None)
        )
        kwargs["resource"] = affordance
        kwargs["logger"] = self.logger
        kwargs["config"] = self.config
        kwargs["metadata"] = HandlerMetadata(http_methods=http_methods)
        URL_path = self.router.add_rule(affordance=affordance, URL_path=URL_path, handler=handler, kwargs=kwargs)
        if affordance.observable and "security_schemes" in kwargs:
            self.router.apply_security_to_observable_property(
                affordance, f"{URL_path}/change-event", kwargs["security_schemes"]
            )

    def add_action(
        self,
        URL_path: str,
        action: Action | ActionAffordance,
        http_method: str | tuple[str, ...] | None = "POST",
        handler: type[BaseHandler] = ActionHandler,
        security_schemes: list[Security] | None = None,
        override_default_security: bool = False,
        **kwargs,
    ) -> None:
        """
        Add an action to be accessible by HTTP.

        Parameters
        ----------
        URL_path: str
            URL path to access the action
        action: Action | ActionAffordance
            Action (object) to be served or its JSON representation
        http_method: str
            http method to be used for the action
        handler: BaseHandler | ActionHandler, optional
            custom handler for the action
        security_schemes: list[Security], optional
            security schemes of this endpoint, accepted in addition to the server's security schemes
        override_default_security: bool, default `False`
            if `True`, only `security_schemes` are accepted for this endpoint and the server's are ignored
        kwargs: dict
            additional keyword arguments to be passed to the handler's __init__

        Raises
        ------
        TypeError
            if `action` is not an `Action`/`ActionAffordance`, or `handler` is not a `BaseHandler` subclass
        ValueError
            if `override_default_security` is `True` without any `security_schemes`,
            or if a security scheme name is already used by a different security scheme
        """
        if not isinstance(action, (Action, ActionAffordance)):
            raise TypeError(f"Given action should be of type Action or ActionAffordance, given type {type(action)}")
        if not issubklass(handler, BaseHandler):
            raise TypeError(f"handler should be subclass of BaseHandler, given type {type(handler)}")
        http_methods = self.router.adapt_http_methods(http_method)
        if isinstance(action, Action):
            affordance = cast(ActionAffordance, action.to_metadata())
        else:
            affordance = action
        self._inject_security_schemes(
            handler, kwargs, security_schemes, override_default_security, getattr(affordance, "thing_id", None)
        )
        kwargs["resource"] = affordance
        kwargs["config"] = self.config
        kwargs["logger"] = self.logger
        kwargs["metadata"] = HandlerMetadata(http_methods=http_methods)
        self.router.add_rule(affordance=affordance, URL_path=URL_path, handler=handler, kwargs=kwargs)

    def add_event(
        self,
        URL_path: str,
        event: Event | EventAffordance | PropertyAffordance,
        handler: type[BaseHandler] = EventHandler,
        security_schemes: list[Security] | None = None,
        override_default_security: bool = False,
        **kwargs,
    ) -> None:
        """
        Add an event to be accessible by HTTP server; only GET method is supported for events.

        Parameters
        ----------
        URL_path: str
            URL path to access the event
        event: Event | EventAffordance
            Event (object) to be served or its JSON representation
        handler: BaseHandler | EventHandler, optional
            custom handler for the event
        security_schemes: list[Security], optional
            security schemes of this endpoint, accepted in addition to the server's security schemes
        override_default_security: bool, default `False`
            if `True`, only `security_schemes` are accepted for this endpoint and the server's are ignored
        kwargs: dict
            additional keyword arguments to be passed to the handler's __init__

        Raises
        ------
        TypeError
            if `event` is not an `Event`/`EventAffordance`, or `handler` is not a `BaseHandler` subclass
        ValueError
            if `override_default_security` is `True` without any `security_schemes`,
            or if a security scheme name is already used by a different security scheme
        """
        if not isinstance(event, (Event, EventAffordance)) and (
            not isinstance(event, PropertyAffordance) or not event.observable
        ):
            raise TypeError(f"event should be of type Event or EventAffordance, given type {type(event)}")
        if not issubklass(handler, BaseHandler):
            raise TypeError(f"handler should be subclass of BaseHandler, given type {type(handler)}")
        if isinstance(event, Event):
            affordance = cast(EventAffordance, event.to_metadata())
        else:
            affordance = event
        self._inject_security_schemes(
            handler, kwargs, security_schemes, override_default_security, getattr(affordance, "thing_id", None)
        )
        kwargs["resource"] = affordance
        kwargs["config"] = self.config
        kwargs["logger"] = self.logger
        kwargs["metadata"] = HandlerMetadata(http_methods=("GET",))
        self.router.add_rule(affordance=affordance, URL_path=URL_path, handler=handler, kwargs=kwargs)

    def add_thing(self, thing: Thing) -> None:
        self.router.add_thing(thing)
        super().add_thing(thing)

    def __hash__(self):
        return hash(self._IP)

    def __eq__(self, other):
        if not isinstance(other, HTTPServer):
            return False
        return self._IP == other._IP

    def __str__(self):
        return f"{self.__class__.__name__}(address={self.address}, port={self.port})"


class ApplicationRouter:
    """
    Covering implementation (as in - a layer on top) of the application router to add rules to the tornado application.

    Not a real router, which is taken care of
    by the tornado application automatically.
    """

    def __init__(self, app: Application, server: HTTPServer) -> None:
        self.app = app
        self.server = server
        self.logger = server.logger.bind(component="http-router")
        self._pending_rules = []
        self._rules = dict()  # type: dict[str, Any]

    # can add a single property, action or event rule
    def add_rule(
        self,
        affordance: PropertyAffordance | ActionAffordance | EventAffordance,
        URL_path: str,
        handler: Type[BaseHandler],
        kwargs: dict[str, Any],
    ) -> str:
        """
        Add rule to the application router.

        Note that this method replaces any existing rule registered for the same URL path. Different URL paths
        can still point to the same affordance (i.e. you could technically add two different endpoints for the
        same affordance).

        Parameters
        ----------
        affordance: PropertyAffordance | ActionAffordance | EventAffordance
            the interaction affordance for which the rule is being added
        URL_path: str
            URL path to access the affordance
        handler: Type[BaseHandler]
            handler class to be used for the affordance
        kwargs: dict[str, Any]
            additional keyword arguments to be passed to the handler's __init__

        Returns
        -------
        str
            the URL path the rule was registered under, including the thing id prefix

        Raises
        ------
        RuntimeError
            if the affordance carries neither a thing id nor a thing class to route it under
        """
        thing_id = getattr(affordance, "thing_id", None)
        if thing_id:
            if not URL_path.startswith(f"/{thing_id}"):
                warnings.warn(
                    f"URL path {URL_path} does not start with the thing id {thing_id},"
                    + f" adding it to the path, new path = {f'/{thing_id}{URL_path}'}. "
                    + " This warning can be usually safely ignored."
                )
                URL_path = f"/{thing_id}{URL_path}"
        elif affordance.thing_cls is None:
            raise RuntimeError("object has no thing id or thing class associated with it, cannot add rule")

        replaced, replaced_pending = self.remove_rules(affordance, URL_path)

        if thing_id:
            self.logger.info(
                f"adding rule for {affordance.what} {affordance.name} at path {URL_path} for thing id {thing_id}"
            )
            self.app.wildcard_router.add_rules([(URL_path, handler, kwargs)])
            if replaced is not None:
                rules = self.app.wildcard_router.rules
                rules.insert(replaced, rules.pop())
        else:
            self.logger.info(
                f"adding pending rule for {affordance.what} {affordance.name} at path {URL_path}"
                + f" for thing class {affordance.thing_cls.__name__}, probably no forms exist yet."
            )
            self._pending_rules.append((URL_path, handler, kwargs))
            if replaced_pending is not None:
                self._pending_rules.insert(replaced_pending, self._pending_rules.pop())
        """
        for handler based tornado rule matcher, the Rule object has following
        signature
        
        def __init__(
            self,
            matcher: "Matcher",
            target: Any,
            target_kwargs: Optional[Dict[str, Any]] = None,
            name: Optional[str] = None,
        ) -> None:

        matcher - based on route
        target - handler
        target_kwargs - given to handler's initialize
        name - ...

        len == 2 tuple is route + handler
        len == 3 tuple is route + handler + target kwargs
    
        so we give (path, BaseHandler, {'resource' : PropertyAffordance, 'owner' : self})
        
        path is extracted from interaction affordance name or given by the user
        BaseHandler is the base handler of this package for interaction affordances
        resource goes into target kwargs which is needed for the handler to work correctly
        """
        return URL_path

    def remove_rules(
        self,
        affordance: PropertyAffordance | ActionAffordance | EventAffordance,
        URL_path: str,
    ) -> tuple[int | None, int | None]:
        """
        Remove the registered and pending rules of a URL path, before another rule takes their place.

        Parameters
        ----------
        affordance: PropertyAffordance | ActionAffordance | EventAffordance
            the interaction affordance the new rule is added for, named in the warning
        URL_path: str
            URL path, including the thing id prefix, whose rules are removed

        Returns
        -------
        tuple[int | None, int | None]
            position of the first rule removed from the registered rules and from the pending rules,
            `None` where nothing was removed
        """
        path = URL_path.rstrip("$")
        rules = self.app.wildcard_router.rules
        stale = [
            index
            for index, rule in enumerate(rules)
            if getattr(getattr(rule.matcher, "regex", None), "pattern", "").rstrip("$") == path
        ]
        stale_pending = [index for index, rule in enumerate(self._pending_rules) if rule[0].rstrip("$") == path]
        if not stale and not stale_pending:
            return None, None
        warnings.warn(
            f"URL path {URL_path} already exists in the router -"
            + f" replacing it for {affordance.what} {affordance.name}",
            category=UserWarning,
        )
        # lookups by affordance take the first rule of that affordance, and the route of an observable property
        # must stay ahead of its change-event route, so the replacement takes over the position of what it replaces
        position = stale[0] if stale else None
        pending_position = stale_pending[0] if stale_pending else None
        # in place, tornado's router iterates this very list and the first match wins
        for index in reversed(stale):
            del rules[index]
        for index in reversed(stale_pending):
            del self._pending_rules[index]
        return position, pending_position

    def registered_security_schemes(self, thing_id: str) -> list[Security]:
        """
        Get every security scheme injected into a handler of a `Thing`, without duplicates.

        Returns
        -------
        list[Security]
            the security schemes of the routes of the `Thing`, in the order they were registered
        """
        schemes: list[Security] = []
        for rule in self.app.wildcard_router.rules:
            if getattr(rule.target_kwargs.get("resource"), "thing_id", None) != thing_id:
                continue
            for scheme in rule.target_kwargs.get("security_schemes") or []:
                if not any(scheme is known for known in schemes):
                    schemes.append(scheme)
        return schemes

    def property_security_schemes(self, thing_id: str, name: str) -> list[Security] | None:
        """
        Get the security schemes injected into the handler that serves a property.

        Returns
        -------
        list[Security] | None
            the schemes of the property's own route, `None` when it relies on the server's security schemes
        """
        for rule in self.app.wildcard_router.rules:
            resource = rule.target_kwargs.get("resource")
            if (
                isinstance(resource, PropertyAffordance)
                and resource.thing_id == thing_id
                and resource.name == name
                and not issubklass(rule.target, EventHandler)
            ):
                return rule.target_kwargs.get("security_schemes")
        return None

    def apply_security_to_observable_property(
        self,
        affordance: PropertyAffordance,
        URL_path: str,
        security_schemes: list[Security],
    ) -> None:
        """Mirror the endpoint security of an observable property onto its change-event route."""
        path = URL_path.rstrip("$")
        for rule in self.app.wildcard_router.rules:
            pattern = getattr(getattr(rule.matcher, "regex", None), "pattern", "")
            if pattern.rstrip("$") == path and rule.target_kwargs.get("resource") == affordance:
                rule.target_kwargs["security_schemes"] = security_schemes

    # can add multiple properties, actions and events at once
    def add_interaction_affordances(
        self,
        properties: Iterable[PropertyAffordance],
        actions: Iterable[ActionAffordance],
        events: Iterable[EventAffordance],
        thing_id: str | None = None,
        thing: Thing | None = None,
    ) -> None:
        """
        Can add multiple properties, actions and events at once to the application router.

        Calls `add_rule` method internally for each affordance.

        Parameters
        ----------
        properties: Iterable[PropertyAffordance]
            list of properties to be added
        actions: Iterable[ActionAffordance]
            list of actions to be added
        events: Iterable[EventAffordance]
            list of events to be added
        thing_id: str, optional
            thing id to be prefixed to the URL path of each property, action, and event.
            If the thing_id is not provided, then the rule will be in pending state and not exposed
            until a thing instance with the given thing_id is added to the server.
        thing: Thing, optional
            the Thing instance.

        Raises
        ------
        ValueError
            if no `get_thing_model` action is present to build the thing description routes from
        """
        for property in properties:
            if property in self:
                continue
            route = self.adapt_route(property.name)
            if property.thing_id is not None:
                path = f"/{property.thing_id}{route}"
            self.server.add_property(
                URL_path=path,
                property=property,
                http_methods=("GET",) if property.readOnly else ("GET", "PUT"),
                # if prop.fdel is None else ('GET', 'PUT', 'DELETE')
                handler=self.server.config.property_handler,
                thing=thing,
            )
            if property.observable:
                self.server.add_event(
                    URL_path=f"{path}/change-event",
                    event=property,
                    handler=self.server.config.event_handler,
                    thing=thing,
                )
        for action in actions:
            if action in self:
                continue
            elif action.name == "get_thing_model":
                continue
            route = self.adapt_route(action.name)
            if action.thing_id is not None:
                path = f"/{action.thing_id}{route}"
            self.server.add_action(URL_path=path, action=action, handler=self.server.config.action_handler, thing=thing)
        for event in events:
            if event in self:
                continue
            route = self.adapt_route(event.name)
            if event.thing_id is not None:
                path = f"/{event.thing_id}{route}"
            self.server.add_event(URL_path=path, event=event, handler=self.server.config.event_handler, thing=thing)

        # thing model handler
        get_thing_model_action = next((action for action in actions if action.name == "get_thing_model"), None)
        if get_thing_model_action is None:
            raise ValueError("no 'get_thing_model' action found, cannot add thing description routes")
        self.server.add_action(
            URL_path=f"/{thing_id}/resources/wot-tm" if thing_id else "/resources/wot-tm",
            action=get_thing_model_action,
            http_method=("GET",),
            thing=thing,
        )

        # thing description handler
        get_thing_description_action = deepcopy(get_thing_model_action)
        get_thing_description_action.override_defaults(name="get_thing_description")
        self.server.add_action(
            URL_path=f"/{thing_id}/resources/wot-td" if thing_id else "/resources/wot-td",
            action=get_thing_description_action,
            http_method=("GET",),
            handler=self.server.config.thing_description_handler,
            owner_inst=self.server,
            thing=thing,
        )

        # RW multiple properties handler
        read_properties = Thing._get_properties.to_metadata(Thing)
        write_properties = Thing._set_properties.to_metadata(Thing)
        read_properties.override_defaults(thing_id=get_thing_model_action.thing_id)
        write_properties.override_defaults(thing_id=get_thing_model_action.thing_id)
        self.server.add_action(
            URL_path=f"/{thing_id}/properties" if thing_id else "/properties",
            action=read_properties,
            http_method=("GET", "PUT", "PATCH"),
            handler=self.server.config.RW_multiple_properties_handler,
            read_properties_resource=read_properties,
            write_properties_resource=write_properties,
            owner_inst=self.server,
            thing=thing,
        )

    # can add an entire thing instance at once
    def add_thing(self, thing: Thing) -> None:
        """
        Internal method to add a thing instance to be served by the HTTP server.

        Iterates through the interaction affordances and adds a route for each property, action and event.

        Raises
        ------
        TypeError
            if `thing` is not a `Thing`
        """
        # Prepare affordance lists with error handling (single loop)
        if not isinstance(thing, Thing):
            raise TypeError(f"thing should be of type Thing, unknown type given - {type(thing)}")
        TM = thing.get_thing_model(ignore_errors=True).json()
        properties, actions, events = [], [], []
        for prop in TM.get("properties", dict()).keys():
            affordance = PropertyAffordance.from_TD(prop, TM)
            affordance.override_defaults(thing_id=thing.id, thing_cls=thing.__class__, owner=thing)
            properties.append(affordance)
        for action in TM.get("actions", dict()).keys():
            affordance = ActionAffordance.from_TD(action, TM)
            affordance.override_defaults(thing_id=thing.id, thing_cls=thing.__class__, owner=thing)
            actions.append(affordance)
        for event in TM.get("events", dict()).keys():
            affordance = EventAffordance.from_TD(event, TM)
            affordance.override_defaults(thing_id=thing.id, thing_cls=thing.__class__, owner=thing)
            events.append(affordance)
        self._resolve_rules(thing)
        self.add_interaction_affordances(
            properties,
            actions,
            events,
            thing_id=thing.id,
            thing=thing,
        )

    def _resolve_rules(self, thing: Thing) -> None:
        """
        Process the pending rules and add them to the application router.

        Rules become pending only when a property, action or event has a thing class associated
        but no thing instance.
        """
        thing_id, thing_cls = thing.id, thing.__class__
        pending_rules = self._pending_rules
        self._pending_rules = []
        for rule in pending_rules:
            affordance = rule[2].get("resource", None)  # type: PropertyAffordance | ActionAffordance | EventAffordance
            if not affordance or affordance.owner != thing_cls:
                self._pending_rules.append(rule)
                continue
            affordance.override_defaults(thing_cls=thing_cls, thing_id=thing_id)
            URL_path, handler, kwargs = rule
            URL_path = f"/{thing_id}{URL_path}"
            kwargs["thing"] = thing
            rule = (URL_path, handler, kwargs)
            self.add_rule(affordance=affordance, URL_path=URL_path, handler=handler, kwargs=kwargs)

    def __contains__(
        self,
        item: str | Property | Action | Event | PropertyAffordance | ActionAffordance | EventAffordance,
    ) -> bool:
        """
        Check if the item is in the application router.

        Not exact for torando's rules when a string is provided for the URL path,
        as you need to provide the Matcher object.

        Returns
        -------
        bool
            `True` if a rule exists for the item, whether already registered or still pending
        """
        affordance = item
        if isinstance(item, str):
            for rule in self.app.wildcard_router.rules:
                if rule.matcher == item:
                    return True
                if hasattr(rule.matcher, "regex") and rule.matcher.regex.match(item):
                    return True
            for rule in self._pending_rules:
                if rule[0] == item:
                    return True
        elif isinstance(item, (Property, Action, Event)):
            affordance = item.to_metadata()
        if isinstance(affordance, (PropertyAffordance, ActionAffordance, EventAffordance)):
            for rule in self.app.wildcard_router.rules:
                if rule.target_kwargs.get("resource", None) == affordance:
                    return True
            for rule in self._pending_rules:
                if rule[2].get("resource", None) == affordance:
                    return True
        return False

    def get_href_for_affordance(self, affordance, authority: str | None = None, use_localhost: bool = False) -> str:
        """
        Get the full URL path for the affordance in the application router.

        Parameters
        ----------
        affordance: PropertyAffordance | ActionAffordance | EventAffordance
            the interaction affordance for which the URL path is to be retrieved
        authority: str, optional
            authority (protocol + host + port) to be used in the URL path. If None, the machine's hostname is used.
        use_localhost: bool, default `False`
            if `True`, localhost is used in the basepath instead of the server's hostname.

        Returns
        -------
        str
            full URL path for the affordance

        Raises
        ------
        ValueError
            if the affordance is not in the router, or has no route registered yet
        """
        if affordance not in self:
            raise ValueError(f"affordance {affordance} not found in the application router")
        for rule in self.app.wildcard_router.rules:
            if rule.target_kwargs.get("resource", None) == affordance:
                path = str(rule.matcher.regex.pattern).rstrip("$")
                return f"{self.get_basepath(authority, use_localhost)}{path}"
        raise ValueError(f"affordance {affordance} has no route in the application router yet")

    def get_injected_dependencies(self, affordance) -> dict[str, Any]:
        """
        Get the target kwargs for the affordance in the application router.

        Returns
        -------
        dict[str, Any]
            the keyword arguments injected into the handler serving that affordance

        Raises
        ------
        ValueError
            if the affordance is not in the router, or has no rule registered for it
        """
        if affordance not in self:
            raise ValueError(f"affordance {affordance} not found in the application router")
        for rule in self.app.wildcard_router.rules:
            if rule.target_kwargs.get("resource", None) == affordance:
                return rule.target_kwargs
        for rule in self._pending_rules:
            if rule[2].get("resource", None) == affordance:
                return rule[2]
        raise ValueError(f"affordance {affordance} not found in the application router rules")

    def get_basepath(self, authority: str | None = None, use_localhost: bool = False) -> str:
        """
        Get the basepath of the server.

        Parameters
        ----------
        authority: str, optional
            authority (protocol + host + port) to be used in the basepath. If None, the machine's hostname is used.
        use_localhost: bool, default `False`
            if `True`, localhost is used in the basepath instead of the server's hostname.

        Returns
        -------
        str
            the protocol, host and port that prefixes every route of this server
        """
        if authority:
            return authority
        protocol = "https" if self.server.ssl_context else "http"
        port = f":{self.server.port}" if self.server.port != 80 else ""
        if not use_localhost:
            return f"{protocol}://{socket.gethostname()}{port}"
        if self.server.address == "0.0.0.0" or self.server.address == "127.0.0.1":
            # SAST(id='hololinked.server.http.ApplicationRouter.get_basepath', description='B104:hardcoded_bind_all_interfaces', tool='bandit')
            return f"{protocol}://127.0.0.1{port}"
        elif self.server.address == "::":
            return f"{protocol}://[::1]{port}"
        return f"{protocol}://localhost{port}"

    basepath = property(fget=get_basepath, doc="basepath of the server")

    def adapt_route(self, interaction_affordance_name: str) -> str:
        """
        Adapt the URL path to default conventions.

        Returns
        -------
        str
            the URL path under which the affordance is served
        """
        if interaction_affordance_name == "get_thing_model":
            return "/resources/wot-tm"
        return f"/{pep8_to_dashed_name(interaction_affordance_name)}"

    def adapt_http_methods(self, http_methods: str | tuple[str, ...] | None) -> tuple[str, ...]:
        """
        Comply the supplied HTTP method to the router to a tuple and check if the method is supported.

        Returns
        -------
        tuple[str, ...]
            the supplied HTTP methods as a tuple

        Raises
        ------
        TypeError
            if `http_methods` is neither a string nor a tuple
        ValueError
            if one of the given methods is not a supported HTTP method
        """
        if isinstance(http_methods, str):
            http_methods = (http_methods,)
        if not isinstance(http_methods, tuple):
            raise TypeError("http_method should be a tuple")
        for method in http_methods:
            if method not in HTTP_METHODS.__members__.values() and method is not None:
                raise ValueError(f"method {method} not supported")
        return http_methods

    def print_rules(self) -> None:
        """
        Print the rules in the application router.

        prettytable is used if available, otherwise a simple print is done.
        """
        try:
            from prettytable import PrettyTable  # ty: ignore[unresolved-import]

            table = PrettyTable()
            table.field_names = ["URL Path", "Handler", "Resource Name"]

            for rule in self.app.wildcard_router.rules:
                table.add_row(
                    [
                        rule.matcher,
                        rule.target.__name__,
                        getattr(rule.target_kwargs.get("resource"), "name", "N/A"),
                    ]
                )
            for rule in self._pending_rules:
                table.add_row([rule[0], rule[1].__name__, rule[2]["resource"].name])
            print(table)
        except ImportError:
            print("Application Router Rules:")
            for rule in self.app.wildcard_router.rules:
                print(rule)
            for rule in self._pending_rules:
                print(rule[0], rule[2]["resource"].name)


__all__ = [HTTPServer.__name__]
