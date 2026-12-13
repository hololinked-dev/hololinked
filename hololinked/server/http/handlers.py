"""HTTP request handlers that run operations on a `Thing`."""

from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING, Any, Optional

import msgspec
import structlog

from msgspec import DecodeError as MsgspecJSONDecodeError
from tornado.iostream import StreamClosedError
from tornado.web import RequestHandler

from hololinked import Serializers
from hololinked.config import global_config
from hololinked.constants import Operations
from hololinked.core.eventloop import (
    EventSubscription,
    Operation,
    SchedulerExecutionContext,
    ThingExecutionContext,
    default_scheduler_execution_context,
    default_thing_execution_context,
)
from hololinked.core.eventloop.operations import Reply, SerializableNone
from hololinked.core.eventloop.payloads import PreserializedData, SerializableData
from hololinked.core.thing import Thing
from hololinked.metadata.wot import (
    ActionAffordance,
    EventAffordance,
    InteractionAffordance,
    PropertyAffordance,
)
from hololinked.server.security import (
    APIKeySecurity,
    Argon2BasicSecurity,
    BcryptBasicSecurity,
    OIDCSecurity,
)
from hololinked.utils import format_exception_as_json, get_current_async_loop, uuid_hex


if TYPE_CHECKING:
    from hololinked.server.http.config import HandlerMetadata, RuntimeConfig
    from hololinked.server.http.server import HTTPServer
    from hololinked.server.security import Security

class LocalExecutionContext(msgspec.Struct):
    """Execution options that apply to a single HTTP request, parsed from its query arguments."""

    noblock: Optional[bool] = None
    messageID: Optional[str] = None


class BaseHandler(RequestHandler):
    """Base request handler for running operations on the `Thing`."""

    userinfo: dict[str, Any] | None
    authenticated_scheme: Security | None
    
    # Would be a Controller in layered architecture.

    def initialize(  # ty: ignore[invalid-method-override]
        self,
        resource: InteractionAffordance | PropertyAffordance | ActionAffordance | EventAffordance,
        config: RuntimeConfig,
        logger: structlog.stdlib.BoundLogger,
        thing: Thing,
        metadata: HandlerMetadata | None = None,
        security_schemes: list[Security] | None = None,
    ) -> None:
        """
        Set up the handler with the affordance it serves and the server's runtime configuration.

        Parameters
        ----------
        resource: InteractionAffordance | PropertyAffordance | ActionAffordance | EventAffordance
            dataclass representation of `Thing`'s exposed object that can quickly convert to a ZMQ Request object
        metadata: HandlerMetadata | None,
            additional metadata about the resource, like allowed HTTP methods
        thing: Thing
            the `Thing` this handler serves
        security_schemes: list[Security] | None
            security schemes guarding this endpoint, the server's security schemes are used when `None`
        """
        from hololinked.server.http.config import HandlerMetadata

        self.resource = resource  # type: InteractionAffordance | PropertyAffordance | ActionAffordance | EventAffordance
        self.config = config
        self.logger = logger.bind(
            resource=resource.name,
            what=resource.what,
            thing_id=resource.thing_id,
            path=self.request.path,
            impl=self.__class__.__name__,
        )
        self.thing: Thing = thing
        self.thing_id = self.resource.thing_id
        self.allowed_clients = self.config.allowed_clients
        self.security_schemes = security_schemes if security_schemes is not None else self.config.security_schemes
        self.metadata = metadata or HandlerMetadata()
        self.userinfo = None
        self.authenticated_scheme = None

    async def has_access_control(self) -> bool:
        """
        Checks if a client is an allowed client and enforces security schemes.

        Custom web request handlers can use this property to check if a client has access control on the server or `Thing`
        and let this property automatically generate a 401/403.

        Returns
        -------
        bool
            `True` if the client may proceed, `False` if a 401/403 was already set on the response
        """
        if not self.allowed_clients and not self.security_schemes:
            return True
        # First check if the client is allowed to access the server
        origin = self.request.headers.get("Origin")
        if (
            self.allowed_clients
            and origin is not None
            and (origin not in self.allowed_clients and origin + "/" not in self.allowed_clients)
        ):
            self.set_status(401, "Unauthorized")
            return False
        # Then check an authentication scheme either if the client is allowed
        # or if there is no such list of allowed clients
        if not self.security_schemes:
            self.logger.debug("no security schemes defined, allowing access")
            return True
        if await self.is_authenticated():
            self.logger.info("client authenticated successfully")
            if not self.userinfo:
                return True
            if await self.is_authorized():
                return True
            self.set_status(403, "Forbidden")
            self.logger.info("insufficient permissions")
            return False
        self.set_status(401, "Unauthorized")
        self.logger.info("client authentication failed or is not authorized to proceed")
        return False  # keep False always at the end

    async def is_authenticated(self) -> bool:
        """
        Enforces authentication using the defined security schemes, freshly computed everytime.

        Returns
        -------
        bool
            `True` if one of the security schemes accepted the credentials supplied with the request
        """
        authenticated = False
        # 1. Basic Authentication
        authorization_header = self.request.headers.get("Authorization", None)  # type: str
        if authorization_header and "basic " in authorization_header[:10].lower():  # basic <base64-encoded>
            for security_scheme in self.security_schemes or []:
                if isinstance(security_scheme, (BcryptBasicSecurity, Argon2BasicSecurity)):
                    try:
                        self.logger.info(
                            "authenticating client",
                            origin=self.request.headers.get("Origin"),
                            security_scheme=security_scheme.__class__.__name__,
                        )
                        if security_scheme.expect_base64:  # ty: ignore[unresolved-attribute]
                            authenticated = security_scheme.validate_base64(  # ty: ignore[unresolved-attribute]
                                authorization_header.split()[1]
                            )
                        else:
                            authenticated = security_scheme.validate_input(  # ty: ignore[unresolved-attribute]
                                username=authorization_header.split()[1].split(":", 1)[0],
                                password=authorization_header.split()[1].split(":", 1)[1],
                            )
                    except Exception as ex:
                        self.logger.error(f"error while authenticating client - {str(ex)}")
                    if authenticated:
                        return True
        # 2. API Key Authentication
        apikey = self.request.headers.get("X-API-Key", None)  # type: str
        if apikey:
            for security_scheme in self.security_schemes or []:
                if isinstance(security_scheme, APIKeySecurity):
                    try:
                        self.logger.info(
                            "authenticating client with API key",
                            origin=self.request.headers.get("Origin"),
                            security_scheme=security_scheme.__class__.__name__,
                        )
                        authenticated = security_scheme.validate_input(apikey)  # ty: ignore[unresolved-attribute]
                    except Exception as ex:
                        self.logger.error(f"error while authenticating client with API key - {str(ex)}")
                    if authenticated:
                        return True
        # 3. JWT from OIDC
        if authorization_header and "bearer " in authorization_header[:10].lower():  # bearer <bla-bla>
            for security_scheme in self.security_schemes or []:
                if not isinstance(security_scheme, OIDCSecurity):
                    continue
                try:
                    self.logger.info(
                        "authenticating client with OIDC JWT",
                        origin=self.request.headers.get("Origin"),
                        security_scheme=security_scheme.__class__.__name__,
                    )
                    jwt = authorization_header.split(maxsplit=1)[1]
                    userinfo = security_scheme.userinfo(jwt)  # ty: ignore[unresolved-attribute]
                except Exception as ex:
                    self.logger.error(f"error while authenticating client with OIDC JWT - {str(ex)}")
                    continue
                if not userinfo:
                    continue
                if self.authenticated_scheme is None:
                    # the first scheme that accepts the token is kept, so that a token to which no scheme grants a
                    # role ends in a 403 from is_authorized() and not in a 401
                    self.authenticated_scheme, self.userinfo = security_scheme, userinfo
                if security_scheme.user_has_role(userinfo):  # ty: ignore[unresolved-attribute]
                    self.authenticated_scheme, self.userinfo = security_scheme, userinfo
                    return True
            authenticated = self.authenticated_scheme is not None
        return authenticated

    async def is_authorized(self) -> bool:
        """
        Enforces authorization using the defined security schemes, freshly computed everytime.

        Do not call this method without doing authentication first and having a userinfo property.

        Returns
        -------
        bool
            `True` if there is no user info to check against, or the user carries one of the allowed roles
        """
        if not self.userinfo:
            return True
        scheme = self.authenticated_scheme
        if isinstance(scheme, OIDCSecurity):
            return scheme.user_has_role(self.userinfo)  # ty: ignore[unresolved-attribute]
        return False

    def set_access_control_allow_headers(self) -> None:
        """
        For credential login, access control allow headers cannot be a wildcard '*'.

        Some requests require exact list of allowed headers for the client to access the response.
        """
        headers = ", ".join(self.request.headers.keys())
        if self.request.headers.get("Access-Control-Request-Headers", None):
            headers += ", " + self.request.headers["Access-Control-Request-Headers"]
        self.set_header("Access-Control-Allow-Headers", headers)

    def set_custom_default_headers(self) -> None:
        """
        Sets general default headers, override in child classes to add more headers.

        ```yaml
        Content-Type: application/json
        Access-Control-Allow-Origin: <client>
        ```
        """
        # Access-Control-Allow-Credentials: true # only for cookie auth
        if self.config.cors:
            # For credential login, access control allow origin cannot be '*',
            # See: https://developer.mozilla.org/en-US/docs/Web/HTTP/CORS#examples_of_access_control_scenarios
            self.set_header("Access-Control-Allow-Origin", "*")

    def get_execution_parameters(
        self,
    ) -> tuple[
        SchedulerExecutionContext,
        ThingExecutionContext,
        LocalExecutionContext,
        SerializableData,
    ]:
        """
        Aggregates all arguments to a standard dataclasses from the query parameters.

        Retrieves execution context (like oneway calls, fetching executing
        logs), timeouts, etc. Non recognized arguments are passed as additional payload to the `Thing`.

        An example would be the following URL:

        ```
        http://localhost:8080/property/temperature?oneway=true&invokationTimeout=5&some_arg=42
        ```

        scheduler execution context would have `oneway` set to true & `invokationTimeout` set to 5 seconds,
        local execution context would be empty as no such arguments were passed,
        and additional payload would have `{"some_arg": 42}` as its value.

        Returns
        -------
        tuple[
            SchedulerExecutionContext,
            ThingExecutionContext,
            LocalExecutionContext,
            SerializableData,
        ]
            scheduler execution context, thing execution context, local execution context and payload (if any)
        """
        arguments = dict()
        if len(self.request.query_arguments) == 0:
            return (
                default_scheduler_execution_context,
                default_thing_execution_context,
                LocalExecutionContext(),
                SerializableNone,
            )
        for key, value in self.request.query_arguments.items():
            if key == "messageID":
                # not a JSON value, a hex ID like `1765e270` becomes a float
                arguments[key] = value[0].decode("utf-8")
            elif len(value) == 1:
                try:
                    arguments[key] = Serializers.json.loads(value[0])
                except MsgspecJSONDecodeError:
                    arguments[key] = value[0].decode("utf-8")
            else:
                final_value = []
                for val in value:
                    try:
                        final_value.append(Serializers.json.loads(val))
                    except MsgspecJSONDecodeError:
                        final_value.append(val.decode("utf-8"))
                arguments[key] = final_value
        # if self.resource.request_as_argument:
        #     arguments['request'] = self.request # find some way to pass the request object to the thing
        thing_execution_context = ThingExecutionContext(
            fetch_execution_logs=bool(arguments.pop("fetchExecutionLogs", False))
        )
        scheduler_execution_context = SchedulerExecutionContext(
            invokation_timeout=arguments.pop(
                "invokationTimeout", default_scheduler_execution_context.invokation_timeout
            ),
            execution_timeout=arguments.pop("executionTimeout", default_scheduler_execution_context.execution_timeout),
            oneway=arguments.pop("oneway", default_scheduler_execution_context.oneway),
        )
        local_execution_context = LocalExecutionContext(
            noblock=arguments.pop("noblock", None),
            messageID=arguments.pop("messageID", None),
        )
        additional_payload = SerializableNone if not arguments else SerializableData(arguments)  # application/json
        return scheduler_execution_context, thing_execution_context, local_execution_context, additional_payload

    @property
    def message_id(self) -> str | None:
        """Retrieves the message id from the request headers."""
        try:
            return self._message_id
        except AttributeError:
            message_id = self.request.headers.get("X-Message-ID", None)
            if not message_id:
                _, _, local_execution_context, _ = self.get_execution_parameters()
                # TODO avoid calling get_execution_parameters twice in the same request
                message_id = local_execution_context.messageID
            self._message_id = message_id
            return message_id

    def get_request_payload(self) -> tuple[SerializableData, PreserializedData]:
        """
        Retrieves the payload from the request body, does not necessarily deserialize it.

        Returns
        -------
        tuple[SerializableData, PreserializedData]
            the request body as serializable data and as preserialized data - the body is carried by whichever
            of the two matches the request's content type

        Raises
        ------
        ValueError
            if the request declares a content type that is not supported
        """
        payload = SerializableData(value=None)
        preserialized_payload = PreserializedData(value=b"")
        if self.request.body:
            if self.request.headers.get("Content-Type", "application/json") in Serializers.allowed_content_types:
                payload.value = self.request.body
                payload.content_type = self.request.headers.get("Content-Type", "application/json")
            elif global_config.ALLOW_UNKNOWN_SERIALIZATION:
                preserialized_payload.value = self.request.body
                content_type = self.request.headers.get("Content-Type", None)
                if content_type:
                    preserialized_payload.content_type = content_type
            else:
                raise ValueError("Content-Type not supported")
                # NOTE that was assume that the content type is JSON even if unspecified in the header.
                # This error will be raised only when a specified content type is not supported.
        return payload, preserialized_payload

    async def get(self) -> None:  # ty: ignore[invalid-method-override]
        """Runs property or action if accessible by 'GET' method. Default for property reads."""
        raise NotImplementedError("implement GET request method in child handler class")

    async def post(self) -> None:  # ty: ignore[invalid-method-override]
        """Runs property or action if accessible by 'POST' method. Default for action execution."""
        raise NotImplementedError("implement POST request method in child handler class")

    async def put(self) -> None:  # ty: ignore[invalid-method-override]
        """Runs property or action if accessible by 'PUT' method. Default for property writes."""
        raise NotImplementedError("implement PUT request method in child handler class")

    async def delete(self) -> None:  # ty: ignore[invalid-method-override]
        """
        Runs property or action if accessible by 'DELETE' method.

        Default for property deletes (not a valid operation as per web of things semantics).
        """
        raise NotImplementedError("implement DELETE request method in child handler class")

    async def is_method_allowed(self, method: str) -> bool:
        """Checks if the method is allowed for the property."""
        raise NotImplementedError("implement is_method_allowed in child handler class")


class RPCHandler(BaseHandler):
    """Handler for property read-write and method calls."""

    async def is_method_allowed(self, method: str) -> bool:
        """
        Checks if the method is allowed for the property:

        - Access control (authentication & authorization)
        - if the HTTP method is allowed for the resource.
        - if its GET method with message id for no-block response.

        Returns
        -------
        bool
            `True` if the method may be served, `False` if a 401/403/405 was already set on the response
        """  # noqa: D400
        if not await self.has_access_control():
            return False
        if self.message_id is not None and method.upper() == "GET":
            return True
        if method in self.metadata.http_methods:
            return True
        self.set_status(405, "method not allowed")
        return False

    async def options(self) -> None:  # ty: ignore[invalid-method-override]
        """
        Options for the resource.

        Main functionality is to inform the client is a specific HTTP method is supported by
        the property or the action (Access-Control-Allow-Methods).
        """
        if await self.has_access_control():
            self.set_status(204)
            self.set_custom_default_headers()
            self.set_access_control_allow_headers()
            self.set_header("Access-Control-Allow-Methods", ", ".join(self.metadata.http_methods))
        self.finish()

    async def write_reply(self, reply: Reply) -> None:
        """Write the event loop's reply onto the wire."""
        # only one payload reaches the client for now, no support for multipart # TODO
        if reply.preserialized_payload.value:
            if reply.payload.value is not None:
                self.logger.warning(
                    "multipart payloads are not supported over HTTP, only the preserialized payload is written",
                    content_type=reply.payload.content_type,
                )
            reply_payload = reply.preserialized_payload
        else:
            reply_payload = reply.payload
        body = reply_payload.serialize() if isinstance(reply_payload, SerializableData) else reply_payload.value
        self.set_header("Content-Type", reply_payload.content_type or "application/json")
        if body:
            super().write(body)

    async def handle_through_thing(self, operation: str) -> None:
        """
        Handles the `Thing` operations and writes the reply to the HTTP client.

        Parameters
        ----------
        operation: str
            operation to be performed on the Thing, like `readproperty`,
            `writeproperty`, `invokeaction`, `deleteproperty`

        Raises
        ------
        RuntimeError
            If the `Thing` is not served by an event loop
        """
        if not self.thing.eventloop:  # type gaurd, not a real logic.
            raise RuntimeError("Thing is not served by an event loop")
        try:
            scheduler_execution_context, thing_execution_context, local_execution_context, additional_payload = (
                self.get_execution_parameters()
            )
            payload, preserialized_payload = self.get_request_payload()
            payload = payload if payload.value else additional_payload
        except Exception as ex:
            self.set_status(400, f"error while decoding request - {str(ex)}")
            self.logger.error(f"error while decoding request - {str(ex)}")
            return
        try:
            request = Operation(
                thing_id=self.thing_id,
                objekt=self.resource.name,
                operation=operation,
                payload=payload,
                preserialized_payload=preserialized_payload,
                scheduler_execution_context=scheduler_execution_context,
                thing_execution_context=thing_execution_context,
                id=uuid_hex(),
                sender_id=self.request.remote_ip or "",
            )
            if scheduler_execution_context.oneway:
                # no reply is wanted, so the future is dropped rather than awaited
                self.thing.eventloop.submit(request)
                self.set_status(204, "ok")
            elif local_execution_context.noblock:
                # the client collects this on a second request, quoting the message ID back to us
                message_id = uuid_hex()
                pending = self.thing.eventloop.pending_operations
                pending.add(self.config.server_id, message_id, self.thing.eventloop.submit(request))
                self.set_status(204, "ok")
                self.set_header("X-Message-ID", message_id)
            else:
                reply = await self.thing.eventloop.execute(request)
                if reply.timed_out:
                    self.set_status(408, f"{reply.kind.value.replace('_', ' ')} while executing the operation")
                    return
                if reply.is_error:
                    self.set_status(500, "error while executing the operation")
                else:
                    self.set_status(200, "ok")
                await self.write_reply(reply)
        except ConnectionAbortedError as ex:
            self.set_status(503, f"lost connection to thing - {str(ex)}")
            # TODO handle reconnection
        except Exception as ex:
            self.logger.error(f"error while scheduling RPC call - {str(ex)}")
            self.set_status(500, f"error while scheduling RPC call - {str(ex)}")
            self.set_header("Content-Type", "application/json")
            response_payload = SerializableData(
                value=Serializers.json.dumps({"exception": format_exception_as_json(ex)}),
                content_type="application/json",
            )
            response_payload.serialize()
            self.write(response_payload.value)

    async def handle_no_block_response(self) -> None:
        """Handles the no-block response for the noblock calls."""  # noqa: DOC501
        if not self.thing.eventloop:  # type gaurd, not a real logic.
            raise RuntimeError("Thing is not served by an event loop")
        future = None  # held only while this request owns the claim, so that `finally` can give it back
        message_id = None
        try:
            message_id = self.message_id
            if message_id is None:
                raise ValueError("no message id available to wait for a no-block response")
            self.logger.info("waiting for no-block response", message_id=message_id)
            future = self.thing.eventloop.pending_operations.claim(self.config.server_id, message_id)
            invokation = default_scheduler_execution_context.invokation_timeout
            execution = default_scheduler_execution_context.execution_timeout
            # either being None means wait indefinitely, so there is no bound to compute
            bound = None if invokation is None or execution is None else invokation + execution
            # shielded - a timeout here must not cancel the operation, it should continue running for later collection
            reply: Reply = await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(future)), timeout=bound)
            if reply.timed_out:
                self.set_status(408, f"{reply.kind.value.replace('_', ' ')} while executing the operation")
            else:
                if reply.is_error:
                    self.set_status(500, "error while executing the operation")
                else:
                    self.set_status(200, "ok")
                await self.write_reply(reply)
            future = None  # answered - the caller has no reason to come back with this message ID
        except KeyError as ex:
            # if the message id is not found, it means that the response was not received in time
            self.logger.error(f"message ID not found for no-block response - {str(ex)}")
            self.set_status(404, "message id not found")
        except TimeoutError as ex:
            self.logger.error(f"timeout while waiting for no-block response - {str(ex)}")
            self.set_status(408, "timeout while waiting for response, ask later")
        except Exception as ex:
            self.logger.error(f"error while receiving no-block response - {str(ex)}")
            self.set_status(500, f"error while receiving no-block response - {str(ex)}")
            self.set_header("Content-Type", "application/json")
            response_payload = SerializableData(
                value=Serializers.json.dumps({"exception": format_exception_as_json(ex)}),
                content_type="application/json",
            )
            response_payload.serialize()
            self.write(response_payload.value)
        finally:
            if future is not None and message_id is not None:
                # the operation is still running
                self.thing.eventloop.pending_operations.add(self.config.server_id, message_id, future)


class PropertyHandler(RPCHandler):
    """handles property requests."""

    async def get(self) -> None:
        """Read the property, or fetch the reply of an earlier no-block read."""
        if await self.is_method_allowed("GET"):
            self.set_custom_default_headers()
            if self.message_id is not None:
                await self.handle_no_block_response()
            else:
                await self.handle_through_thing(Operations.readproperty)
        self.finish()

    async def post(self) -> None:
        """Write the property."""
        if await self.is_method_allowed("POST"):
            self.set_custom_default_headers()
            await self.handle_through_thing(Operations.writeproperty)
        self.finish()

    async def put(self) -> None:
        """Write the property."""
        if await self.is_method_allowed("PUT"):
            self.set_custom_default_headers()
            await self.handle_through_thing(Operations.writeproperty)
        self.finish()

    async def delete(self) -> None:
        """Delete the property."""
        if await self.is_method_allowed("DELETE"):
            self.set_custom_default_headers()
            await self.handle_through_thing(Operations.deleteproperty)
        self.finish()


class ActionHandler(RPCHandler):
    """handles action requests."""

    async def get(self) -> None:
        """Invoke the action, or fetch the reply of an earlier no-block invocation."""
        if await self.is_method_allowed("GET"):
            self.set_custom_default_headers()
            if self.message_id is not None:
                await self.handle_no_block_response()
            else:
                await self.handle_through_thing(Operations.invokeaction)
        self.finish()

    async def post(self) -> None:
        """Invoke the action."""
        if await self.is_method_allowed("POST"):
            self.set_custom_default_headers()
            await self.handle_through_thing(Operations.invokeaction)
        self.finish()

    async def put(self) -> None:
        """Invoke the action."""
        if await self.is_method_allowed("PUT"):
            self.set_custom_default_headers()
            await self.handle_through_thing(Operations.invokeaction)
        self.finish()

    async def delete(self) -> None:
        """Invoke the action."""
        if await self.is_method_allowed("DELETE"):
            self.set_custom_default_headers()
            await self.handle_through_thing(Operations.invokeaction)
        self.finish()


class RWMultiplePropertiesHandler(ActionHandler):
    """handles read-write of multiple properties via an action."""

    def initialize(  # ty: ignore[invalid-method-override]
        self,
        resource: ActionAffordance,
        config: RuntimeConfig,
        logger: structlog.stdlib.BoundLogger,
        thing: Thing,
        metadata: HandlerMetadata | None = None,
        **kwargs,
    ) -> None:
        """Set up the handler with the affordances that read and write multiple properties."""
        self.read_properties_resource = kwargs.get("read_properties_resource", None)
        self.write_properties_resource = kwargs.get("write_properties_resource", None)
        self.server = kwargs.get("owner_inst", None)
        return super().initialize(resource, config, logger, thing, metadata, kwargs.get("security_schemes"))

    def requested_property_names(self, write: bool) -> list[str]:
        """
        Get the names of the properties the request reads or writes.

        Parameters
        ----------
        write: bool
            whether the names come from the request body (write) or from the query (read)

        Returns
        -------
        list[str]
            the names the request touches, every remote property when a read names none
        """
        _, _, _, query_payload = self.get_execution_parameters()
        if write:
            body, _ = self.get_request_payload()
            values = (body if body.value else query_payload).deserialize()
        else:
            values = query_payload.deserialize()
        if not values:
            return [] if write else list(self.thing.properties.remote_objects)
        if not isinstance(values, dict):
            return []
        if write or "names" not in values:
            return [name for name in values if isinstance(name, str)]
        names = values["names"]
        if isinstance(names, str):
            return names.split(",")
        if isinstance(names, (list, tuple)):
            return [name for name in names if isinstance(name, str)]
        return []

    async def has_access_control(self) -> bool:
        """
        Check the client against the server's security and the security of every property the request touches.

        Returns
        -------
        bool
            `True` if the client may proceed, `False` if a 400/401/403 was already set on the response
        """
        if not await super().has_access_control():
            return False
        if self.request.method not in ("GET", "PUT", "PATCH"):
            return True
        if self.message_id is not None:
            # reply of an earlier no-block request: the message id does not say which properties were requested,
            # so this stays behind the server level authentication only for now
            return True
        if self.server is None:
            # without the server there is no router to look up the security of the properties
            return True
        try:
            names = self.requested_property_names(write=self.request.method != "GET")
        except Exception as ex:
            self.logger.error(f"error while decoding request - {ex!s}")
            self.set_status(400, f"error while decoding request - {ex!s}")
            return False
        scheme_sets = {}
        for name in names:
            schemes = self.server.router.property_security_schemes(self.thing_id, name)
            if schemes:
                scheme_sets[tuple(id(scheme) for scheme in schemes)] = schemes
        server_schemes = self.security_schemes
        try:
            for schemes in scheme_sets.values():
                self.security_schemes = schemes
                self.userinfo = None
                self.authenticated_scheme = None
                if not await super().has_access_control():
                    return False
        finally:
            self.security_schemes = server_schemes
        return True

    async def get(self) -> None:
        """Read multiple properties, or fetch the reply of an earlier no-block read."""
        if await self.is_method_allowed("GET"):
            self.set_custom_default_headers()
            self.resource = self.read_properties_resource
            if self.message_id is not None:
                await self.handle_no_block_response()
            else:
                await self.handle_through_thing(Operations.invokeaction)
        self.finish()

    async def post(self) -> None:
        """Reject the request with 405, multiple properties are written with PUT or PATCH."""
        if await self.is_method_allowed("POST"):
            self.set_status(405, "method not allowed, PUT instead")
        self.finish()

    async def put(self) -> None:
        """Write multiple properties."""
        if await self.is_method_allowed("PUT"):
            self.set_custom_default_headers()
            self.resource = self.write_properties_resource
            await self.handle_through_thing(Operations.invokeaction)
        self.finish()

    async def patch(self) -> None:  # ty: ignore[invalid-method-override]
        """Write multiple properties."""
        if await self.is_method_allowed("PATCH"):
            self.set_custom_default_headers()
            self.resource = self.write_properties_resource
            await self.handle_through_thing(Operations.invokeaction)
        self.finish()


class EventHandler(BaseHandler):
    """handles events emitted by `Thing` and tunnels them as HTTP SSE."""

    resource: EventAffordance | PropertyAffordance
    """an event, or the observable property whose change event is streamed - both name an event to subscribe to"""

    def initialize(
        self,
        resource: InteractionAffordance | EventAffordance,
        config: RuntimeConfig,
        logger: structlog.stdlib.BoundLogger,
        thing: Thing,
        metadata: HandlerMetadata | None = None,
        security_schemes: list[Security] | None = None,
    ) -> None:
        """
        Set up the handler to stream events with a plain SSE data header.

        Raises
        ------
        RuntimeError
            If the `Thing` is not served by an event loop.
        """
        super().initialize(resource, config, logger, thing, metadata, security_schemes)
        self.data_header = b"data: %s\n\n"
        if self.thing.eventloop is None:  # type gaurd, not a real logic
            raise RuntimeError("Thing is not served by an event loop")

    def set_custom_default_headers(self) -> None:
        """
        Sets default headers for event handling. The general headers are listed as follows:

        ```yaml
        Content-Type: text/event-stream
        Cache-Control: no-cache
        Connection: keep-alive
        Access-Control-Allow-Credentials: true # Possibly for cookie auth
        Access-Control-Allow-Origin: <client> # if CORS is enabled
        ```
        """  # noqa: D400
        self.set_header("Content-Type", "text/event-stream")
        self.set_header("Cache-Control", "no-cache")
        self.set_header("Connection", "keep-alive")
        super().set_custom_default_headers()

    async def get(self):
        """Events are support only with GET method."""
        if await self.has_access_control():
            self.set_custom_default_headers()
            await self.handle_datastream()
        self.finish()

    async def options(self):  # ty: ignore[invalid-method-override]
        """Options for the resource."""
        if await self.has_access_control():
            self.set_status(204)
            self.set_custom_default_headers()
            self.set_access_control_allow_headers()
            self.set_header("Access-Control-Allow-Methods", "GET")
        self.finish()

    async def handle_datastream(self) -> None:
        """Called by GET method and handles the event publishing."""  # noqa: DOC501
        if not self.thing.eventloop:  # type gaurd, not a real logic.
            raise RuntimeError("Thing is not served by an event loop")
        try:
            subscription = EventSubscription(
                self.thing.eventloop.event_bus,
                self.resource.event_unique_identifier,
            )
            self.set_status(200)
        except Exception as ex:
            self.logger.error(f"error while subscribing to event - {str(ex)}")
            self.set_status(500, f"could not subscribe to event source from thing - {str(ex)}")
            self.write(Serializers.json.dumps({"exception": format_exception_as_json(ex)}))
            return

        # Send the header right away. One needs to flush to even send headers.
        # This confirms that a subscription happened. If clients end with too short timeout even without receiving
        # headers, then they think that the subscription did not go through.
        await self.flush()

        try:
            while True:
                try:
                    data = await subscription.receive(timeout=10)
                    body, content_type = subscription.encode(data)
                    # TODO use content_type and get rid of other event handlers
                    self.write(self.data_header % body)
                    self.logger.debug(f"new data scheduled to flush - {self.resource.name}")
                    # flushes and handles heartbeat - raises StreamClosedError if the client left
                    await self.flush()
                except TimeoutError:
                    self.logger.debug(f"found no new data - {self.resource.name}")
                except StreamClosedError:
                    break
                except Exception as ex:
                    self.logger.error(f"error while pushing event - {str(ex)}")
                    self.write(self.data_header % Serializers.json.dumps({"exception": format_exception_as_json(ex)}))
        finally:
            subscription.unsubscribe()


class JPEGImageEventHandler(EventHandler):
    """handles events with images with JPEG image data header."""

    def initialize(
        self,
        resource: InteractionAffordance | EventAffordance,
        config: RuntimeConfig,
        logger: structlog.stdlib.BoundLogger,
        thing: Thing,
        metadata: HandlerMetadata | None = None,
        security_schemes: list[Security] | None = None,
    ) -> None:
        """Set up the handler to stream events with a base64 JPEG image SSE data header."""
        super().initialize(resource, config, logger, thing, metadata, security_schemes)
        self.data_header = b"data:image/jpeg;base64,%s\n\n"


class PNGImageEventHandler(EventHandler):
    """handles events with images with PNG image data header."""

    def initialize(
        self,
        resource: InteractionAffordance | EventAffordance,
        config: RuntimeConfig,
        logger: structlog.stdlib.BoundLogger,
        thing: Thing,
        metadata: HandlerMetadata | None = None,
        security_schemes: list[Security] | None = None,
    ) -> None:
        """Set up the handler to stream events with a base64 PNG image SSE data header."""
        super().initialize(resource, config, logger, thing, metadata, security_schemes)
        self.data_header = b"data:image/png;base64,%s\n\n"


class StopHandler(BaseHandler):
    """Stops the tornado HTTP server."""

    def initialize(  # ty: ignore[invalid-method-override]
        self,
        config: RuntimeConfig,
        logger: structlog.stdlib.BoundLogger,
        owner_inst: HTTPServer,
    ) -> None:
        """Set up the handler with the HTTP server it stops."""
        self.config = config
        self.logger = logger.bind(path=self.request.path)
        self.allowed_clients = self.config.allowed_clients
        self.security_schemes = self.config.security_schemes
        self.server = owner_inst

    async def post(self):
        """Schedule a graceful shutdown of the HTTP server."""
        if not await self.has_access_control():
            return
        try:
            self.set_custom_default_headers()
            # Stop the Tornado server
            origin = self.request.headers.get("Origin")
            self.logger.info(f"stopping HTTP server as per client request from {origin}, scheduling a stop message...")
            # create a task in current loop
            loop = get_current_async_loop()
            loop.create_task(self.server.async_stop())
            # dont call it in sequence, its not clear whether its designed for that
            self.set_status(204, "ok")
        except Exception as ex:
            self.logger.error(f"error while stopping HTTP server - {str(ex)}")
            self.set_status(500, f"error while stopping HTTP server - {str(ex)}")
        self.finish()


class LivenessProbeHandler(BaseHandler):
    """Liveness probe handler."""

    def initialize(  # ty: ignore[invalid-method-override]
        self,
        config: RuntimeConfig,
        logger: structlog.stdlib.BoundLogger,
        owner_inst: HTTPServer | None = None,
    ) -> None:
        """Set up the handler with the HTTP server it probes."""
        self.config = config
        self.logger = logger.bind(path=self.request.path)
        self.server = owner_inst

    async def get(self):
        """Report that the server is alive and accepting requests."""
        self.set_status(200, "ok")
        self.set_custom_default_headers()
        self.finish()


class ReadinessProbeHandler(BaseHandler):
    """Readiness probe handler."""

    def initialize(  # ty: ignore[invalid-method-override]
        self,
        config: RuntimeConfig,
        logger: structlog.stdlib.BoundLogger,
        owner_inst: HTTPServer | None = None,
    ) -> None:
        """Set up the handler with the HTTP server it probes."""
        self.config = config
        self.logger = logger.bind(path=self.request.path)
        self.server = owner_inst

    async def get(self):
        """Report whether every served `Thing` is connected and answering a ping."""  # noqa: DOC501
        self.set_custom_default_headers()
        try:
            things = list(self.server.things.values()) if self.server else []
            if not things:
                self.set_status(200, "ok")  # nothing served, so nothing to be ready for
                self.finish()
                return
            eventloops = [thing.eventloop for thing in things]
            if any(eventloop is None or not eventloop.is_running for eventloop in eventloops):
                raise RuntimeError("the event loop is not running yet, retry later")
            replies = await asyncio.gather(
                *[
                    eventloop.execute(Operation(thing_id=thing.id, objekt="ping", operation=Operations.invokeaction))
                    for thing, eventloop in zip(things, eventloops, strict=True)
                    if eventloop is not None
                ]
            )
            if any(reply.is_error or reply.timed_out for reply in replies):
                self.set_status(500, "not all things are ready")
            else:
                self.set_status(200, "ok")
        except Exception as ex:
            self.logger.error(f"error while checking readiness - {str(ex)}")
            self.set_status(500, f"error while checking readiness - {str(ex)}")
        self.finish()


class ThingDescriptionHandler(BaseHandler):
    """Thing Description handler."""

    def initialize(  # ty: ignore[invalid-method-override]
        self,
        resource: InteractionAffordance | PropertyAffordance,
        config: RuntimeConfig,
        logger: structlog.stdlib.BoundLogger,
        thing: Thing,
        owner_inst: HTTPServer,
        metadata: HandlerMetadata | None = None,
        security_schemes: list[Security] | None = None,
    ) -> None:
        """Set up the handler along with the service that generates the Thing Description."""
        super().initialize(
            resource=resource,
            config=config,
            logger=logger,
            metadata=metadata,
            thing=thing,
            security_schemes=security_schemes,
        )
        self.thing_description = self.config.thing_description_service(
            resource=resource,
            config=config,
            logger=logger,
            server=owner_inst,
            thing=thing,
        )

    async def get(self):
        """Generate and return the Thing Description of the `Thing`."""  # noqa: DOC501
        if not await self.has_access_control():
            self.finish()
            return

        try:
            self.set_custom_default_headers()
            _, _, _, body = self.get_execution_parameters()
            body = body.deserialize() or dict()
            if not isinstance(body, dict):
                raise ValueError("request body must be or convertable to JSON when supplied as path parameters")

            ignore_errors = body.get("ignore_errors", False)
            skip_names = body.get("skip_names", [])
            authority = body.get("authority", None)
            use_localhost = body.get("use_localhost", False)

            TD = await self.thing_description.generate(
                ignore_errors=ignore_errors,
                skip_names=skip_names,
                use_localhost=use_localhost,
                authority=authority,
            )

            self.set_status(200, "ok")
            self.set_header("Content-Type", "application/json")
            self.write(TD)
        except Exception as ex:
            self.set_status(500, str(ex).replace("\n", " "))
        self.finish()
