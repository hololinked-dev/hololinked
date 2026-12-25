"""Implementation of the ClientFactory class for creating clients to interact with Things over different protocols."""

from __future__ import annotations

import ssl
import threading
import warnings

from typing import TYPE_CHECKING, Any, cast

import structlog

from hololinked import Serializers
from hololinked.client.abstractions import (
    ConsumedThingAction,
    ConsumedThingEvent,
    ConsumedThingProperty,
)
from hololinked.client.security import (
    APIKeySecurity,
    BasicSecurity,
    OAuth2Security,
    OAuthDirectAccessGrant,
)
from hololinked.client.thing import ConsumedThing
from hololinked.core import Thing
from hololinked.metadata.wot.forms import Form
from hololinked.metadata.wot.interaction_affordance import (
    ActionAffordance,
    EventAffordance,
    PropertyAffordance,
)
from hololinked.utils import uuid_hex


if TYPE_CHECKING:
    # aiomqtt is the `mqtt` extra, so only `ClientFactory.mqtt()` may import it - and it does, locally
    from paho.mqtt.client import Client as PahoMQTTClient
    from paho.mqtt.client import ConnectFlags, MQTTMessage, MQTTProtocolVersion
    from paho.mqtt.properties import Properties
    from paho.mqtt.reasoncodes import ReasonCode


class ClientFactory:
    """
    A factory class for creating clients to interact with `Thing`s over different protocols.

    This object is not meant to be instantiated, but rather provides class methods for creating clients.

    [Documentation](https://docs.hololinked.dev/beginners-guide/articles/object-proxy/#__tabbed_1_1)

    Example:

    ```python
    from hololinked.client import ClientFactory

    zmq_client = ClientFactory.zmq(server_id="server1", thing_id="thing1", access_point="IPC")
    http_client = ClientFactory.http(url="https://example.com/thing-description")
    mqtt_client = ClientFactory.mqtt(hostname="broker.example.com", port=8883, thing_id="thing1")
    ```
    """

    __wrapper_assignments__ = ("__name__", "__qualname__", "__doc__")
    """Dunder attributes to be assigned onto dynamically populated properties, actions and events."""

    @staticmethod
    def zmq(
        server_id: str,
        thing_id: str,
        access_point: str = "IPC",
        **kwargs,
    ) -> ConsumedThing:
        """
        Create a ZMQ client for the specified server and thing.

        [Documentation](https://docs.hololinked.dev/beginners-guide/articles/object-proxy/#__tabbed_1_1)

        Provide the server ID and thing ID used to start the `Thing` instance, apart from the protocol or access point
        of the ZMQ transport mechanism. If a shorthand method like `Thing.run_with_zmq_server()` was used without
        specifying the server ID, the thing ID is the server ID by default.

        ```python
        thing = Thing("thing1")
        thing.run_with_zmq_server(access_point="IPC", forked=True)

        client = ClientFactory.zmq(
            server_id="thing1",
            thing_id="thing1",
            access_point="IPC"
        )
        ```

        ```python
        thing = Thing("thing1")
        thing.run_with_zmq_server(access_point="IPC", server_id="thing1-server", forked=True)

        client = ClientFactory.zmq(
            server_id="thing1-server",
            thing_id="thing1",
            access_point="IPC"
        )
        ```

        ```python
        thing = Thing("thing1")
        server = ZMQServer(thing, id="thing1-server", access_point="tcp://*:3569")
        server.run(forked=True)

        client = ClientFactory.zmq(
            server_id="thing1-server",
            thing_id="thing1",
            access_point="tcp://localhost:3569"
        )
        ```

        ```python
        client = ClientFactory.zmq(
            server_id="thing1-server",
            thing_id="thing1",
            access_point="tcp://localhost:3569",
            security=APIKeySecurity(value=os.getenv("APIKEY")),
        )
        ```

        Parameters
        ----------
        server_id: str
            The ID of the server to connect to
        thing_id: str
            The ID of the thing to interact with
        access_point: str
            The ZMQ protocol to use for communication (`IPC` or `INPROC`) or `tcp://<host>:<port>` for TCP
        kwargs:
            Additional configuration options:

            - `logger`: `structlog.stdlib.BoundLogger`, optional.
                 A custom logger instance to use for logging
            - `ignore_TD_errors`: `bool`, default `False`.
                Whether to ignore errors while fetching the Thing Description (TD). Supported only for this runtime,
                not against a 3rd party Web of Things (WoT) implementation.
            - `skip_interaction_affordances`: `list[str]`, default `[]`.
                A list of interaction names to skip (any of property, action or event names)
            - `invokation_timeout`: `float`, optional, default `5.0`.
                The timeout for invokation requests (in seconds)
            - `execution_timeout`: `float`, optional, default `5.0`.
                The timeout for execution requests (in seconds)
            - `security`: `APIKeySecurity`, optional.
                API key sent with every request as the `authorization` header in the format `apikey <value>`.
                Only API keys are supported over ZMQ.

        Returns
        -------
        ConsumedThing
            An `ConsumedThing` instance representing the remote `Thing` with ZMQ protocol.

        Raises
        ------
        ValueError
            if `security` is not an `APIKeySecurity`
        ImportError
            if `pyzmq` is not installed - `pip install pyzmq`. Version should be less than 26.2 to support IPC in
            windows machines.
        ModuleNotFoundError
            if some other dependency of the ZMQ client is missing
        """
        from hololinked.client.zmq.consumed_interactions import (
            ReadMultipleProperties,
            WriteMultipleProperties,
            ZMQAction,
            ZMQEvent,
            ZMQProperty,
        )
        from hololinked.server.zmq import AsyncZMQClient, SyncZMQClient

        id = kwargs.get("id", f"{server_id}|{thing_id}|{access_point}|{uuid_hex()}")

        # configs
        ignore_TD_errors = kwargs.get("ignore_TD_errors", False)
        skip_interaction_affordances = kwargs.get("skip_interaction_affordances", [])
        invokation_timeout = kwargs.get("invokation_timeout", 5.0)
        execution_timeout = kwargs.get("execution_timeout", 5.0)
        logger = kwargs.get("logger", structlog.get_logger()).bind(
            component="client",
            client_id=id,
            protocol="zmq",
            thing_id=thing_id,
        )

        # an unsupported scheme fails here, rather than being silently ignored and rejected by the server later
        security = kwargs.get("security")
        if security is not None and not isinstance(security, APIKeySecurity):
            raise ValueError(f"ZMQ client supports only APIKeySecurity, got {type(security).__name__}")
        authorization = f"apikey {security.value}" if security is not None else ""

        # ZMQ req-rep clients, both carry the credentials so the TD fetch below is authenticated as well
        sync_zmq_client = SyncZMQClient(
            f"{id}|sync",
            server_id=server_id,
            logger=logger,
            access_point=access_point,
            authorization=authorization,
        )
        async_zmq_client = AsyncZMQClient(
            f"{id}|async",
            server_id=server_id,
            logger=logger,
            access_point=access_point,
            authorization=authorization,
        )

        # Fetch the TD
        Thing.get_thing_model  # ruff: ignore[useless-expression]  # type: Action
        FetchTDAffordance = Thing.get_thing_model.to_metadata()
        FetchTDAffordance.override_defaults(name="get_thing_description", thing_id=thing_id)
        FetchTD = ZMQAction(
            resource=FetchTDAffordance,
            sync_client=sync_zmq_client,
            async_client=async_zmq_client,
            invokation_timeout=invokation_timeout,
            execution_timeout=execution_timeout,
            owner_inst=None,
            logger=logger,
        )
        TD = FetchTD(
            ignore_errors=ignore_TD_errors,
            protocol=access_point.split("://", maxsplit=1)[0].upper() if access_point else "IPC",
            skip_names=skip_interaction_affordances,
        )  # dict[str, Any]

        # create ConsumedThing
        consumed_thing = ConsumedThing(
            id=id,
            td=TD,
            logger=logger,
            invokation_timeout=invokation_timeout,
            execution_timeout=execution_timeout,
            security=security,
        )

        # add properties
        for name in TD.get("properties", []):
            affordance = PropertyAffordance.from_TD(name, TD)
            consumed_property = ZMQProperty(
                resource=affordance,
                sync_client=sync_zmq_client,
                async_client=async_zmq_client,
                owner_inst=consumed_thing,
                invokation_timeout=invokation_timeout,
                execution_timeout=execution_timeout,
                logger=logger,
            )
            ClientFactory.add_property(consumed_thing, consumed_property)
            if hasattr(affordance, "observable") and affordance.observable:
                consumed_observable = ZMQEvent(
                    resource=affordance,
                    owner_inst=consumed_thing,
                    logger=logger,
                )
                ClientFactory.add_event(consumed_thing, consumed_observable)
        # add actions
        for action in TD.get("actions", []):
            affordance = ActionAffordance.from_TD(action, TD)
            consumed_action = ZMQAction(
                resource=affordance,
                sync_client=sync_zmq_client,
                async_client=async_zmq_client,
                owner_inst=consumed_thing,
                invokation_timeout=invokation_timeout,
                execution_timeout=execution_timeout,
                logger=logger,
            )
            ClientFactory.add_action(consumed_thing, consumed_action)
        # add events
        for event in TD.get("events", []):
            affordance = EventAffordance.from_TD(event, TD)
            consumed_event = ZMQEvent(
                resource=affordance,
                owner_inst=consumed_thing,
                logger=logger,
            )
            ClientFactory.add_event(consumed_thing, consumed_event)
        # add top level form handlers (for ZMQ even if said form exists or not)
        for opname, ophandler in zip(
            ["_get_properties", "_set_properties"],
            [ReadMultipleProperties, WriteMultipleProperties],
        ):
            setattr(
                consumed_thing,
                opname,
                ophandler(
                    sync_client=sync_zmq_client,
                    async_client=async_zmq_client,
                    owner_inst=consumed_thing,
                    invokation_timeout=invokation_timeout,
                    execution_timeout=execution_timeout,
                    logger=logger,
                ),
            )
        return consumed_thing

    @staticmethod
    def http(url: str, **kwargs) -> ConsumedThing:
        """
        Create a HTTP client using the Thing Description (TD) available at the specified URL.

        [Documentation](https://docs.hololinked.dev/beginners-guide/articles/object-proxy/#__tabbed_1_1)

        ```python
        client = ClientFactory.http(
            url="https://example.com/thing-description",
            username="user",
            password="pass"
        )
        ```

        ```python
        thing = Thing("thing1")
        thing.run_with_http_server(port=8080, forked=True)

        client = ClientFactory.http(
            url="http://localhost:8080/thing1/resources/wot-td",
            ignore_TD_errors=True
        )
        ```

        Parameters
        ----------
        url: str
            The URL of the Thing Description (TD) to fetch.
        kwargs:
            Additional configuration options:

            - `logger`: `structlog.stdlib.BoundLogger`, optional.
                A custom logger instance to use for logging
            - `ignore_TD_errors`: `bool`, default `False`.
                Whether to ignore errors while fetching the Thing Description (TD)
            - `skip_interaction_affordances`: `list[str]`, default `[]`.
                A list of interaction names to skip (any of property, action or event names)
            - `invokation_timeout`: `float`, optional, default `5.0`.
                The timeout for operation invokation (in seconds), for example when invoking an action or
                reading/writing a property. This is a server-side timeout.
            - `execution_timeout`: `float`, optional, default `5.0`.
                The timeout for operation execution (in seconds) - the time it waits for an operation to be completed
                after invokation before timing out. This is a server-side timeout.
            - `connect_timeout`: `float`, optional, default `10.0`.
                The timeout for establishing a HTTP connection (in seconds). This is a client-side timeout.
            - `request_timeout`: `float`, optional, default `60.0`.
                The timeout for completing a HTTP request (in seconds) after the connection is established.
                This is a client-side timeout.
            - `security`: `BasicSecurity` | `APIKeySecurity` | `OAuthDirectAccessGrant`, optional.
                The security scheme to use for authentication. Not all schemes are supported for all protocols.
                See [here](https://docs.hololinked.dev/introduction/use-cases/).
            - `username`: `str`, optional.
                The username for HTTP Basic Authentication, shortcut for creating a `BasicSecurity` instance
            - `password`: `str`, optional.
                The password for HTTP Basic Authentication, shortcut for creating a `BasicSecurity` instance
            - `verify_ssl`: `bool` | `str`, default `True`.
                Whether to verify the server's TLS certificate, or the path to a CA bundle to verify it against.
                Pass `False` to accept untrusted certificates, for example a self signed one used in development.
                Note that `OAuthDirectAccessGrant` contacts the identity provider itself, so pass `verify_ssl`
                there as well if that endpoint also serves an untrusted certificate.
            - `ssl_context`: `ssl.SSLContext`, optional.
                A preconfigured SSL context, which takes precedence over `verify_ssl`.

        Returns
        -------
        ConsumedThing
            An `ConsumedThing` instance representing the remote Thing with HTTP protocol.
        """
        import httpx

        from hololinked.client.http.consumed_interactions import (
            HTTPAction,
            HTTPEvent,
            HTTPMultiplePropertiesAction,
            HTTPProperty,
        )

        # config
        skip_interaction_affordances = kwargs.get("skip_interaction_affordances", [])
        invokation_timeout = kwargs.get("invokation_timeout", 5.0)
        execution_timeout = kwargs.get("execution_timeout", 5.0)
        connect_timeout = kwargs.get("connect_timeout", 10.0)
        request_timeout = kwargs.get("request_timeout", 60.0)
        verify_ssl = kwargs.get("verify_ssl", True)
        ssl_context = kwargs.get("ssl_context")
        if ssl_context is None and isinstance(verify_ssl, str):
            ssl_context = ssl.create_default_context(cafile=verify_ssl)
        verify = ssl_context if ssl_context is not None else verify_ssl
        if verify is False:
            warnings.warn(
                "TLS certificate verification is disabled, the identity of the server is not checked.",
                category=UserWarning,
                stacklevel=2,
            )

        use_localhost = False
        if (
            "http://localhost" in url
            or "http://localhost" in url
            or "http://[::1]" in url
            or "http://[::1]" in url
            or "http://127.0.0.1" in url
        ):
            use_localhost = True

        # create clients
        req_rep_timeout = httpx.Timeout(
            connect=connect_timeout,
            read=request_timeout,
            write=request_timeout,
            pool=2,
        )
        sse_timeout = httpx.Timeout(
            connect=connect_timeout,
            # no heartbeats, indefinite read timeout for now
            read=None,
            write=request_timeout,
            pool=2,
        )

        req_rep_sync_client = httpx.Client(timeout=req_rep_timeout, verify=verify)
        req_rep_async_client = httpx.AsyncClient(timeout=req_rep_timeout, verify=verify)
        sse_sync_client = httpx.Client(timeout=sse_timeout, verify=verify)
        sse_async_client = httpx.AsyncClient(timeout=sse_timeout, verify=verify)

        # fetch TD
        url = (
            f"{url}?"
            + f"ignore_errors={str(kwargs.get('ignore_TD_errors', False)).lower()}"
            + (f"&skip_names={','.join(skip_interaction_affordances)}" if skip_interaction_affordances else "")
            + f"&use_localhost={str(use_localhost).lower()}"
        )

        # fetch TD
        headers = {"Content-Type": "application/json"}
        security = kwargs.pop("security", None)
        username = kwargs.pop("username", None)
        password = kwargs.pop("password", None)
        if not security and username and password:
            security = BasicSecurity(username=username, password=password)
        if security and not isinstance(security, OAuthDirectAccessGrant):
            headers[security.http_header_name] = security.http_header
        if security and isinstance(security, OAuthDirectAccessGrant):
            security = OAuth2Security(
                security,
                req_rep_sync_client=req_rep_sync_client,
                req_rep_async_client=req_rep_async_client,
            )
            security.login()
            headers[security.http_header_name] = security.http_header

        response = req_rep_sync_client.get(url, headers=headers)  # type: httpx.Response
        response.raise_for_status()

        TD = Serializers.json.loads(response.content)
        id = kwargs.get("id", f"client|{TD['id']}|HTTP|{uuid_hex()}")
        logger = kwargs.get("logger", structlog.get_logger()).bind(
            component="client",
            client_id=id,
            protocol="http",
            thing_id=TD["id"],
        )
        consumed_thing = ConsumedThing(id, td=TD, logger=logger, security=security, **kwargs)

        for name in TD.get("properties", []):
            affordance = PropertyAffordance.from_TD(name, TD)
            consumed_property = HTTPProperty(
                resource=affordance,
                sync_client=req_rep_sync_client,
                async_client=req_rep_async_client,
                invokation_timeout=invokation_timeout,
                execution_timeout=execution_timeout,
                owner_inst=consumed_thing,
                logger=logger,
            )
            ClientFactory.add_property(consumed_thing, consumed_property)
            if affordance.observable:
                consumed_event = HTTPEvent(
                    resource=affordance,
                    sync_client=sse_sync_client,
                    async_client=sse_async_client,
                    invokation_timeout=invokation_timeout,
                    execution_timeout=execution_timeout,
                    owner_inst=consumed_thing,
                    logger=logger,
                )
                ClientFactory.add_event(consumed_thing, consumed_event)
        for action in TD.get("actions", []):
            affordance = ActionAffordance.from_TD(action, TD)
            consumed_action = HTTPAction(
                resource=affordance,
                sync_client=req_rep_sync_client,
                async_client=req_rep_async_client,
                invokation_timeout=invokation_timeout,
                execution_timeout=execution_timeout,
                owner_inst=consumed_thing,
                logger=logger,
            )
            ClientFactory.add_action(consumed_thing, consumed_action)
        for event in TD.get("events", []):
            affordance = EventAffordance.from_TD(event, TD)
            consumed_event = HTTPEvent(
                resource=affordance,
                sync_client=sse_sync_client,
                async_client=sse_async_client,
                invokation_timeout=invokation_timeout,
                execution_timeout=execution_timeout,
                owner_inst=consumed_thing,
                logger=logger,
            )
            ClientFactory.add_event(consumed_thing, consumed_event)
        top_level_forms = [Form.from_TD(form) for form in TD.get("forms", [])]
        for opname, method, form_op in [
            ("_get_properties", Thing._get_properties, "readmultipleproperties"),
            ("_set_properties", Thing._set_properties, "writemultipleproperties"),
        ]:
            form = next((form for form in top_level_forms if form.op == form_op), None)
            if form is None:
                continue
            setattr(
                consumed_thing,
                opname,
                HTTPMultiplePropertiesAction(
                    method=method,
                    form=form,
                    sync_client=req_rep_sync_client,
                    async_client=req_rep_async_client,
                    invokation_timeout=invokation_timeout,
                    execution_timeout=execution_timeout,
                    owner_inst=consumed_thing,
                    logger=logger,
                ),
            )

        return consumed_thing

    @staticmethod
    def mqtt(
        hostname: str,
        port: int,
        thing_id: str,
        protocol_version: MQTTProtocolVersion | None = None,
        qos: int = 1,
        username: str | None = None,
        password: str | None = None,
        ssl_context: ssl.SSLContext | None = None,
        use_websocket: bool = False,
        **kwargs,
    ) -> ConsumedThing:
        """
        Create an MQTT client against the specified broker for the specified thing ID.

        [Documentation](https://docs.hololinked.dev/beginners-guide/articles/object-proxy/#__tabbed_1_1)

        Parameters
        ----------
        hostname: str
            The hostname of the MQTT broker.
        port: int
            The port of the MQTT broker.
        thing_id: str
            The ID of the thing to consume events from.
        protocol_version: paho.mqtt.client.MQTTProtocolVersion, optional
            The MQTT protocol version, MQTTv5 when not given.
        qos: int
            The Quality of Service level for MQTT messages (0, 1, or 2).
        username: str, optional
            The username for authenticating with MQTT broker.
        password: str, optional
            The password for authenticating with MQTT broker.
        ssl_context: ssl.SSLContext, optional
            Secure sockets layer for encrypted communication with the MQTT broker.
        use_websocket: bool
            Whether to use WebSocket transport instead of TCP.
        kwargs:
            Additional configuration options:

            - `logger`: `structlog.stdlib.BoundLogger`, optional.
                 A custom logger instance to use for logging

        Returns
        -------
        ConsumedThing
            An `ConsumedThing` instance representing the remote `Thing` with MQTT protocol.

        Raises
        ------
        TimeoutError
            If the Thing Description (TD) could not be fetched within the timeout period.
        """
        import aiomqtt

        from paho.mqtt.client import CallbackAPIVersion, MQTTProtocolVersion
        from paho.mqtt.client import Client as PahoMQTTClient

        from hololinked.client.mqtt.consumed_interactions import MQTTConsumer

        if protocol_version is None:
            protocol_version = MQTTProtocolVersion.MQTTv5

        id = kwargs.get("id", f"mqtt-client|{hostname}:{port}|{uuid_hex()}")
        logger = kwargs.get("logger", structlog.get_logger()).bind(
            component="client",
            client_id=id,
            protocol="mqtt",
            thing_id=thing_id,
        )

        td_received_event = threading.Event()
        TD = None

        def fetch_td(client: PahoMQTTClient, userdata, message: MQTTMessage) -> None:
            nonlocal TD, thing_id, logger
            if message.topic != f"{thing_id}/thing-description":
                return
            TD = Serializers.json.loads(message.payload)
            td_received_event.set()

        def on_connect(
            client: PahoMQTTClient,
            userdata: Any,
            connect_flags: ConnectFlags,
            reason_code: ReasonCode,
            properties: Properties | None,
        ) -> None:
            nonlocal qos
            client.subscribe(f"{thing_id}/#", qos=qos)

        sync_client = PahoMQTTClient(
            callback_api_version=CallbackAPIVersion.VERSION2,
            client_id=id,
            clean_session=True if protocol_version != MQTTProtocolVersion.MQTTv5 else None,
            protocol=protocol_version,
            transport="websockets" if use_websocket else "tcp",
        )
        if username and password:
            sync_client.username_pw_set(username=username, password=password)
        if ssl_context is not None:
            sync_client.tls_set_context(ssl_context)
        elif kwargs.get("ca_certs"):
            sync_client.tls_set(ca_certs=kwargs.get("ca_certs"))
        sync_client.on_connect = on_connect
        sync_client.on_message = fetch_td
        sync_client.connect(hostname, port)
        sync_client.loop_start()

        td_received_event.wait(timeout=10)
        if not TD:
            raise TimeoutError("Timeout while fetching Thing Description (TD) over MQTT")

        if not sync_client._ssl_context and port != 1883:
            warnings.warn(
                "MQTT used without TLS, if you intended to use TLS with a recognised CA & you saw this warning, considering "
                + "opening an issue at https://github.com/hololinked-dev/hololinked. ",
                category=RuntimeWarning,
            )

        async_client = aiomqtt.Client(
            hostname=hostname,
            port=port,
            username=username,
            password=password,
            protocol=protocol_version,
            tls_context=sync_client._ssl_context,
            transport="websockets" if use_websocket else "tcp",
        )

        consumed_thing = ConsumedThing(id=id, logger=logger, td=TD)

        for name in TD.get("properties", []):
            affordance = cast(PropertyAffordance, PropertyAffordance.from_TD(name, TD))
            consumed_property = MQTTConsumer(
                sync_client=sync_client,
                async_client=async_client,
                resource=affordance,
                qos=qos,
                logger=logger,
                owner_inst=consumed_thing,
            )
            ClientFactory.add_event(consumed_thing, consumed_property)
        for name in TD.get("events", []):
            affordance = cast(EventAffordance, EventAffordance.from_TD(name, TD))
            consumed_event = MQTTConsumer(
                sync_client=sync_client,
                async_client=async_client,
                resource=affordance,
                qos=qos,
                logger=logger,
                owner_inst=consumed_thing,
            )
            ClientFactory.add_event(consumed_thing, consumed_event)

        return consumed_thing

    @staticmethod
    def add_action(client, action: ConsumedThingAction) -> None:
        """Add action to the client instance."""
        action.__name__ = action.resource.name
        action.__qualname__ = f"{client.__class__.__name__}.{action.resource.name}"
        action.__doc__ = action.resource.description or f"Invokes the action {action.resource.name} on the remote Thing"
        setattr(client, action.resource.name, action)

    @staticmethod
    def add_property(client, property: ConsumedThingProperty) -> None:
        """Add property to the client instance."""
        property.__name__ = property.resource.name
        property.__qualname__ = f"{client.__class__.__name__}.{property.resource.name}"
        property.__doc__ = (
            property.resource.description or f"Represents the property {property.resource.name} on the remote Thing"
        )
        setattr(client, property.resource.name, property)

    @staticmethod
    def add_event(client, event: ConsumedThingEvent) -> None:
        """Add event to the client instance."""
        event.__name__ = event.resource.name
        event.__qualname__ = f"{client.__class__.__name__}.{event.resource.name}"
        event.__doc__ = event.resource.description or f"Represents the event {event.resource.name} on the remote Thing"
        if hasattr(event.resource, "observable") and event.resource.observable:
            setattr(client, f"{event.resource.name}_change_event", event)
        else:
            setattr(client, event.resource.name, event)
