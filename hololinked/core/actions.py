"""Concrete definition of an Action. Implemention of async and sync versions, action decorator."""

from __future__ import annotations

import warnings

from collections.abc import Callable
from enum import Enum
from functools import partial, update_wrapper
from inspect import Parameter, Signature, getfullargspec, iscoroutinefunction, signature
from types import FunctionType, MethodType
from typing import TYPE_CHECKING, Any

from descriptorkit.parameterized import ParameterizedFunction
from descriptorkit.parameters import Tuple
from pydantic import BaseModel, RootModel

from hololinked import SchemaValidators
from hololinked.config import global_config
from hololinked.constants import JSON
from hololinked.core.exceptions import StateMachineError
from hololinked.core.interfaces.metadata import ActionMetadata
from hololinked.core.utils import (
    check_input_signature,
    get_input_model_from_signature,
    get_return_type_from_signature,
)
from hololinked.utils import (
    has_async_def,
    isclassmethod,
    issubklass,
)


if TYPE_CHECKING:
    from hololinked.core.interfaces import ActionMetadata, BaseSchemaValidator
    from hololinked.core.meta import ThingMeta
    from hololinked.core.thing import Thing


class Action:
    """
    Object that models an action.

    These actions are unbound and return a bound action when accessed using the owning object.
    """

    __slots__ = [
        "_schema_validator",
        "argument_schema",
        "create_task",
        "delegate",
        "doc",
        "idempotent",
        "isclassmethod",
        "iscoroutine",
        "isparameterized",
        "name",
        "obj",
        "owner",
        "request_as_argument",
        "return_value_schema",
        "safe",
        "state",
        "synchronous",
    ]

    state: tuple[Enum | str] | None
    """state machine state(s) in which this action can be executed, any state when None"""

    name: str
    """name of the action, the attribute it is assigned to on the owning class"""

    doc: str | None
    """description of the action, the docstring of its method unless given explicitly"""

    delegate: ActionDelegate | None
    """calls the method of another object, like a driver, when `obj` is this delegate, None if not delegated"""

    def __init__(self, obj: MethodType | ActionDelegate) -> None:
        """
        Initialize an Action.

        Parameters
        ----------
        obj: MethodType | ActionDelegate
            the method that is being wrapped as an action, or the delegate to the method of another object
        """
        self.obj = obj
        self.doc = obj.__doc__
        self.state = None
        self.iscoroutine = False
        self.isclassmethod = False  # legacy, no longer necessary, but left as metadata
        self.isparameterized = False
        self.request_as_argument = False
        self.create_task = False
        self.safe = False
        self.idempotent = False
        self.synchronous = True
        self.argument_schema = None
        self.return_value_schema = None
        self._schema_validator = None
        self.delegate = None

    def __set_name__(self, owner, name):
        self.owner = owner
        self.name = name

    def __str__(self) -> str:
        return f"<Action({self.owner.__name__}.{self.name})>"

    def __eq__(self, other) -> bool:
        if not isinstance(other, Action):
            return False
        return self.obj == other.obj

    def __hash__(self) -> int:
        return hash(self.obj)

    def __get__(self, instance, owner):
        if instance is None and not self.isclassmethod:
            return self
        if self.iscoroutine:
            return BoundAsyncAction(self.obj, self, instance, owner)
        return BoundSyncAction(self.obj, self, instance, owner)

    def __call__(self, *args, **kwargs):
        raise NotImplementedError(
            f"Cannot invoke unbound action {self.name} of {self.owner.__name__}."
            + " Bound methods must be called, not the action itself. Use the appropriate instance to call the method."
        )

    @property
    def schema_validator(self) -> BaseSchemaValidator | None:
        """
        Validator for the arguments of this action, None if the action has no validation.

        Built from `argument_schema` the first time it is needed, which is when the action is first invoked.
        Further calls return the cached instance.
        """
        if self._schema_validator is None and self.argument_schema:
            self._schema_validator = SchemaValidators.for_schema(self.argument_schema)(self.argument_schema)
        return self._schema_validator

    def set_handler(self, handler: Callable, override: bool = False) -> None:
        """
        Register the function invoked for this action, used by the API-first approach.

        The handler is called with the action input only, without the `Thing` instance, and may be sync or async.
        Its parameters are checked against the action input when registered, not on first call.

        Parameters
        ----------
        handler: Callable
            sync or async function taking the action input
        override: bool
            replace a handler or implementation already present, otherwise only the placeholder is replaced

        Raises
        ------
        TypeError
            if `handler` is not callable
        ValueError
            if the action is already implemented and `override` is `False`
        InputSignatureError
            if the parameters of `handler` do not match the action input
        """
        if not callable(handler):
            raise TypeError(f"handler of action {self.name!r} must be callable, given type {type(handler)}")
        current = self.delegate
        if not (isinstance(current, ActionHandler) and current.unhandled) and not override:
            raise ValueError(f"action {self.name!r} already has a handler, pass override=True to replace it")
        if isinstance(current, ActionHandler):
            input_schema = current.input_schema
        else:
            # implemented by an object, the TD input is rebuilt from the descriptor
            input_schema = self.to_metadata().json().get("input")
        new = ActionHandler(handler, self.name, input_schema=input_schema)
        if input_schema:
            check_input_signature(new, input_schema)
        # obj, delegate and iscoroutine change together, __get__ picks the bound action type from iscoroutine
        self.obj = new
        self.delegate = new
        self.iscoroutine = iscoroutinefunction(handler)

    def to_metadata(self, owner_inst: Thing | ThingMeta | None = None, format: str = "wot") -> ActionMetadata:
        """
        Generates a `ActionAffordance` TD fragment for this Action.

        Parameters
        ----------
        owner_inst: Thing, optional
            The instance of the owning `Thing` object. If not supplied, the class is used.

        Returns
        -------
        ActionAffordance
            the affordance TD fragment for this action
        """
        from hololinked import MetadataFormats

        return MetadataFormats.get(format).action.from_descriptor(
            self,
            owner_inst or self.owner,
        )


class BoundAction:
    """A bound action, base class for both sync and async methods."""

    obj: FunctionType | MethodType | ActionDelegate

    __slots__ = [
        "action",
        "bound_obj",
        "obj",
        "owner",
        "owner_inst",
    ]

    def __init__(self, obj: FunctionType | MethodType | ActionDelegate, descriptor: Action, owner_inst, owner) -> None:
        self.obj = obj
        self.action = descriptor
        self.owner = owner
        self.owner_inst = owner_inst
        self.bound_obj = owner if descriptor.isclassmethod else owner_inst
        # checking classmethod feels necessary, we should reuse python's binding mechanism

    @property
    def descriptor(self) -> Action:
        """The action descriptor."""
        return self.action

    def __post_init__(self):
        # never called, neither possible to call, only type hinting
        # owner class and instance
        self.owner: ThingMeta
        self.owner_inst: Thing
        self.obj: FunctionType
        self.action: Action

    def validate_call(self, args, kwargs: dict[str, Any]) -> None:
        """
        Validate the call to the action, like payload, state machine state etc.

        Errors are raised as exceptions.

        Parameters
        ----------
        args: tuple
            positional arguments to the action
        kwargs: dict
            keyword arguments to the action

        Raises
        ------
        StateMachineError
            if the action cannot be executed in the current state of the owning thing
        RuntimeError
            if the action explicity accepts only keyword arguments but some positional arguments are given
        """
        if self.action.isparameterized and len(args) > 0:
            raise RuntimeError("parameterized functions cannot have positional arguments")
        if self.owner_inst is None:
            return
        if self.action.state is None or (
            hasattr(self.owner_inst, "state_machine")
            and self.owner_inst.state_machine.current_state in self.action.state  # ty: ignore[unresolved-attribute]
        ):
            if self.action.schema_validator is not None:
                self.action.schema_validator.validate_method_call(args, kwargs)
        else:
            raise StateMachineError(
                f"Thing '{self.owner_inst}' is in '{self.owner_inst.state}' state, however action can be executed only in '{self.action.state}' state"
            )

    @property
    def name(self) -> str:
        """Name of the action."""
        return self.action.name

    def set_handler(self, handler: Callable, override: bool = False) -> None:
        """
        Register the function invoked for this action on its descriptor, see `Action.set_handler()`.

        This bound object keeps its sync or async type, access the action again from the `Thing` to call
        a handler of the other kind.

        Parameters
        ----------
        handler: Callable
            sync or async function taking the action input
        override: bool
            replace a handler or implementation already present
        """
        self.action.set_handler(handler, override=override)
        self.obj = self.action.obj

    def __call__(self, *args, **kwargs):
        raise NotImplementedError("call must be implemented by subclass")

    def external_call(self, *args, **kwargs):
        """
        Validated call to the action with state machine and payload checks.

        Returns
        -------
        Any
            the return value of the action
        """
        raise NotImplementedError("external_call must be implemented by subclass")

    def __str__(self):
        return f"<BoundAction({self.owner.__name__}.{self.name} of {self.owner_inst.id})>"

    def __eq__(self, value):
        if not isinstance(value, BoundAction):
            return False
        return self.obj == value.obj

    def __hash__(self):
        return hash(str(self))

    def __getattribute__(self, name):
        # https://docs.python.org/3/howto/descriptor.html#functions-and-methods
        if name == "__doc__":
            return self.action.doc
        return super().__getattribute__(name)

    def to_metadata(self, owner_inst: Thing | ThingMeta | None = None, format: str = "wot") -> ActionMetadata:
        """
        Generates a `ActionAffordance` TD fragment for this Action.

        Parameters
        ----------
        owner_inst: Thing, optional
            The instance of the owning `Thing` object. If not supplied, the class is used.

        Returns
        -------
        ActionAffordance
            the affordance TD fragment for this action
        """
        return Action.to_metadata(self.descriptor, owner_inst or self.owner_inst or self.owner, format=format)


class BoundSyncAction(BoundAction):
    """
    Non-async(io) action call.

    The call is passed to the method as-it-is to allow local
    invocation without state machine checks. Use `external_call` to have validation.
    """

    def external_call(self, *args, **kwargs):
        """
        Validated call to the action with state machine and payload checks.

        Returns
        -------
        Any
            the return value of the action
        """
        self.validate_call(args, kwargs)
        return self.__call__(*args, **kwargs)

    def __call__(self, *args, **kwargs):
        if self.action.delegate is not None:
            return self.obj(*args, **kwargs)
        return self.obj(self.bound_obj, *args, **kwargs)


class BoundAsyncAction(BoundAction):
    """
    async(io) action call.

    The call is passed to the method as-it-is to allow local
    invocation without state machine checks. Use `external_call` to have validation.
    """

    async def external_call(self, *args, **kwargs):
        """
        Validated call to the action with state machine and payload checks.

        Returns
        -------
        Any
            the return value of the action
        """
        self.validate_call(args, kwargs)
        return await self.__call__(*args, **kwargs)

    async def __call__(self, *args, **kwargs):
        if self.action.delegate is not None:
            return await self.obj(*args, **kwargs)
        return await self.obj(self.bound_obj, *args, **kwargs)


class ActionDelegate:
    """
    A thing wrapper that delegates the action call to another object's method.

    For example, in the case of a driver serving a Thing Model, the action call on the Thing can be delegated to the
    corresponding method on the driver object.

    Generally used when an API document binds actions to specific implementation methods; could technically be
    subsumed within an `Action` class itself, but is separated for explicit delegation.
    """

    __slots__ = ("_handler", "bound", "delegate", "impl", "member_name", "thing")

    def __init__(
        self,
        impl: Any,
        member_name: str,
        thing: Any | None = None,
        delegate: Any = None,
        bound: bool = False,
    ) -> None:
        """
        Initialize the delegate.

        Parameters
        ----------
        impl: Any
            the object whose method implements the action
        member_name: str
            name of the method on that object
        thing: Any | None, optional
            the Thing instance this action is associated with, if any
        delegate: Any, optional
            A custom implementation of a method determined to be the Action on the impl, not accessible through
            `__getattr__` or similar (this is usually not the case). Use this argument when the action cannot be
            accessed through python builtin attribute lookup on the implementation object.
        bound: bool
            whether the delegate is already bound to its owner and called as `delegate(*args, **kwargs)`, otherwise
            it is called as `delegate(impl, *args, **kwargs)`. See `hololinked.core.utils.is_unbound_action_delegate()`.
        """
        self.impl = impl
        self.member_name = member_name
        self.thing = thing
        self.delegate = delegate
        self.bound = bound
        self._handler = None

    @property
    def handler(self) -> Callable:
        """The method, looked up on the object at every access, or the delegate (bound to the object like a method)."""
        if self.delegate is None:
            return getattr(self.impl, self.member_name)
        if self._handler is None:  # built once, the delegate and the object do not change
            call = self.delegate.__call__
            if self.bound:
                self._handler = call
            else:
                handler = partial(call, self.impl)
                handler.__signature__ = signature(handler)  # ty: ignore[unresolved-attribute]
                self._handler = update_wrapper(handler, call)  # docstring and type hints of the delegate
        return self._handler

    def __call__(self, *args, **kwargs) -> Any:
        return self.handler(*args, **kwargs)

    def __repr__(self) -> str:
        return f"<ActionDelegate({type(self.impl).__name__}.{self.member_name})>"


class ActionHandler(ActionDelegate):
    """
    Delegates an action call to a plain function registered as its handler, used by the API-first approach.

    `ActionDelegate.handler` resolves through `delegate.__call__`, which for a plain function is a method-wrapper
    with an opaque `(*args, **kwargs)` signature. Input signature checks would then accept or reject every handler
    regardless of its real parameters, so the function itself is returned instead.
    """

    __slots__ = ("input_schema", "unhandled")

    def __init__(
        self,
        func: Callable,
        name: str,
        input_schema: dict[str, Any] | None = None,
        unhandled: bool = False,
    ) -> None:
        """
        Initialize the handler.

        Parameters
        ----------
        func: Callable
            the function invoked for the action, called with the action input only, without the `Thing` instance
        name: str
            name of the action
        input_schema: dict[str, Any] | None
            the input DataSchema of the action, kept so later registrations are checked against the same input
        unhandled: bool
            whether `func` is the placeholder installed until a real handler is registered
        """
        # no implementation object, the function is already bound to whatever state it needs
        super().__init__(impl=None, member_name=name, delegate=func, bound=True)
        self.input_schema = input_schema
        self.unhandled = unhandled

    @property
    def handler(self) -> Callable:
        """The registered function, returned as-is so its signature stays inspectable."""
        return self.delegate

    @classmethod
    def placeholder(cls, name: str, input_schema: dict[str, Any] | None) -> ActionHandler:
        """
        Create a handler that raises until a real one is registered.

        The placeholder carries a signature shaped like the action input, so it passes the same input signature
        check a real handler must pass when the descriptor is created.

        Parameters
        ----------
        name: str
            name of the action
        input_schema: dict[str, Any] | None
            the input DataSchema of the action, `None` if it has no input

        Returns
        -------
        ActionHandler
            a handler marked as `unhandled`
        """

        def unhandled(*args: Any, **kwargs: Any) -> Any:
            raise NotImplementedError(f"action {name!r} has no handler, register one with set_handler()")

        if not input_schema:
            parameters = []
        elif input_schema.get("type") == "object" or "properties" in input_schema:
            # object inputs arrive as keyword arguments
            parameters = [Parameter("kwargs", Parameter.VAR_KEYWORD)]
        else:
            # any other input arrives as a single value
            parameters = [Parameter("value", Parameter.POSITIONAL_OR_KEYWORD)]
        unhandled.__signature__ = Signature(parameters)  # ty: ignore[unresolved-attribute]
        unhandled.__name__ = f"{name}_unhandled"
        return cls(unhandled, name, input_schema=input_schema, unhandled=True)

    def __repr__(self) -> str:
        state = "unhandled" if self.unhandled else getattr(self.delegate, "__name__", repr(self.delegate))
        return f"<ActionHandler({self.member_name}: {state})>"


__action_kw_arguments__ = ["safe", "idempotent", "synchronous", "doc"]


def action(
    input_schema: JSON | BaseModel | RootModel | None = None,
    output_schema: JSON | BaseModel | RootModel | None = None,
    state: str | Enum | None = None,
    **kwargs,
) -> Callable[[Any], Action]:
    """
    Decorate on your methods to make them accessible remotely or create 'actions' out of them.

    When used with hardware, actions generally command the hardware to do something.

    Parameters
    ----------
    input_schema: JSON | BaseModel | RootModel, optional
        schema for arguments to validate
    output_schema: JSON | BaseModel | RootModel, optional
        schema for return value, currently only used to inform clients which are supposed to validate on their own
    state: str | Tuple[str], optional
        state machine state under which the action can be executed. When not provided, the action can be executed
        under any state.
    **kwargs:
        additional keyword arguments to specify action characteristics:

        - `synchronous`: bool,
            indicate in thing description if action is synchronous (not long running/threaded or async) - completes
            in a deterministic (& usually) short period of time, default `True`
        - `threaded`: bool,
            indicate that a method/action should be run in a separate thread, default `False`.
            Alternative to `synchronous` for non-async methods.
        - `create_task`: bool,
            indicate that a method/action should be run in a new task, default `True`.
            Alternative to `synchronous` for async methods.
        - `safe`: bool,
            indicate in thing description if action is safe to execute, default `False`
        - `idempotent`: bool,
            indicate in thing description if action is idempotent (for example, allows HTTP clients to cache return value),
            default `False`
        - `doc`: str,
            description of the action, used instead of the docstring of the method, which is the default

    Returns
    -------
    Action
        returns the callable object wrapped in an `Action` object. When accessed at instance level,
        a `BoundSyncAction` or `BoundAsyncAction` object is returned.

    Raises
    ------
    TypeError
        if the decorated object is not a function or method, or if the input/output schema is of invalid type
    ValueError
        if the decorated function is a dunder method, or if unknown keyword arguments are provided
    """

    def inner(obj):
        input_schema = inner._arguments.get("input_schema", None)  # ty: ignore[unresolved-attribute]
        output_schema = inner._arguments.get("output_schema", None)  # ty: ignore[unresolved-attribute]
        state = inner._arguments.get("state", None)  # ty: ignore[unresolved-attribute]
        kwargs = inner._arguments.get("kwargs", {})  # ty: ignore[unresolved-attribute]

        is_classmethod = isclassmethod(obj)
        if (
            not isinstance(obj, (FunctionType, MethodType, Action, BoundAction, ActionDelegate))
            and not is_classmethod
            and not issubklass(obj, ParameterizedFunction)
        ):
            raise TypeError(f"target for action or is not a function/method. Given type {type(obj)}") from None
        if is_classmethod:
            # the function itself, called with the class the action is accessed through
            obj = obj.__func__
        if isinstance(obj, (Action, BoundAction)):
            if (obj if isinstance(obj, Action) else obj.action).isclassmethod:
                raise RuntimeError("cannot wrap a classmethod as action once again, please skip")
            warnings.warn(
                f"{obj.obj.__name__} is already wrapped as an action, wrapping it again with newer settings.",
                category=UserWarning,
            )
            obj = obj.obj

        delegate = obj if isinstance(obj, ActionDelegate) else None
        name = delegate.member_name if delegate is not None else obj.__name__
        if name.startswith("__"):
            raise ValueError(f"dunder objects cannot become remote : {name}")

        action = Action(obj)  # type: Action
        action.delegate = delegate
        if delegate is not None:
            obj = delegate.handler  # the method the delegate calls, inspected below

        action.state = Tuple(
            default=None,
            item_type=(Enum, str),
            allow_None=True,
            accept_list=True,
            accept_item=True,
        ).validate_and_adapt(state)

        if "request" in getfullargspec(obj).kwonlyargs:
            action.request_as_argument = True

        action.create_task = kwargs.get("create_task", False)
        action.safe = kwargs.get("safe", False)
        action.idempotent = kwargs.get("idempotent", False)
        action.synchronous = kwargs.get("synchronous", True)
        action.doc = kwargs.get("doc", None) or obj.__doc__

        if is_classmethod:
            action.iscoroutine = has_async_def(obj)
            action.isclassmethod = True
        elif issubklass(obj, ParameterizedFunction):
            action.iscoroutine = iscoroutinefunction(obj.__call__)
            action.isparameterized = True
        else:
            action.iscoroutine = iscoroutinefunction(obj)

        if not input_schema:
            try:
                input_schema = get_input_model_from_signature(obj, remove_first_positional_arg=delegate is None)
            except Exception as ex:
                warnings.warn(
                    f"Could not infer input schema for {name} due to - {ex!s}. "
                    + "Considering filing a bug report if you think this should have worked correctly",
                    category=RuntimeWarning,
                )
        if input_schema:
            if not SchemaValidators.is_supported(input_schema):
                raise TypeError(
                    "no registered schema validator can validate against the input schema "
                    + f"of {name}, which is of type {type(input_schema)}. Supply a JSON schema, "
                    + "a pydantic model, or register a validator that matches it with "
                    + "SchemaValidators.register()."
                )
            if global_config.VALIDATE_SCHEMAS:
                SchemaValidators.check_schema(input_schema)
        action.argument_schema = input_schema

        if not output_schema:
            try:
                output_schema = get_return_type_from_signature(obj)
            except Exception as ex:
                warnings.warn(
                    f"Could not infer output schema for {name} due to {ex!s}. "
                    + "Considering filing a bug report if you think this should have worked correctly",
                    category=RuntimeWarning,
                )

        if output_schema:
            # output is not validated by us, so we just check the schema and dont create a validator
            if not SchemaValidators.is_supported(output_schema):
                raise TypeError(
                    "no registered schema validator can validate against the output schema "
                    + f"of {name}, which is of type {type(output_schema)}. Supply a JSON schema, "
                    + "a pydantic model, or register a validator that matches it with "
                    + "SchemaValidators.register()."
                )
            if global_config.VALIDATE_SCHEMAS:
                SchemaValidators.check_schema(output_schema)
            action.return_value_schema = output_schema

        return action

    if isinstance(input_schema, (FunctionType, MethodType)):  # a model class is callable too
        raise TypeError(
            "input schema should be a JSON or pydantic BaseModel, not a function/method, "
            + "did you decorate your action wrongly? use @action() instead of @action"
        )
    if any(key not in __action_kw_arguments__ for key in kwargs):
        raise ValueError(
            f"Only {', '.join(repr(key) for key in __action_kw_arguments__)} are allowed as keyword arguments, "
            + f"unknown arguments found {kwargs.keys()}"
        )
    inner._arguments = dict(  # ty: ignore[unresolved-attribute]
        input_schema=input_schema,
        output_schema=output_schema,
        state=state,
        kwargs=kwargs,
    )
    return inner


__all__ = [action.__name__, Action.__name__, ActionDelegate.__name__, ActionHandler.__name__]
