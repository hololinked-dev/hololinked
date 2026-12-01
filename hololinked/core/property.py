"""Concrete implementation of a `Property` through python's descriptor procotol."""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from operator import attrgetter
from typing import TYPE_CHECKING, Any

from descriptorkit.parameterized import Parameter, ParameterizedMetaclass
from descriptorkit.parameters import Tuple

from hololinked import SchemaValidators
from hololinked.config import global_config
from hololinked.core.events import Event, EventDispatcher  # noqa: F401
from hololinked.core.exceptions import StateMachineError
from hololinked.utils import issubklass


if TYPE_CHECKING:
    from hololinked.core.interfaces import BaseSchemaValidator, PropertyMetadata
    from hololinked.core.thing import Thing


class Property(Parameter):
    """
    get/set/delete an object/instance attribute with type definitions, validations, post-set effects, metadata and more.

    Please note the capital 'P' in `Property` to differentiate from python's own `property`.
    `Property` objects are similar to python's `property` but not a subclass of it due to limitations and redundancy.
    """

    __slots__ = [
        "_observable_event_descriptor",
        "_old_value_internal_name",
        "_remote",
        "_schema_validator",
        "db_commit",
        "db_init",
        "db_persist",
        "delegate",
        "fcomparator",
        "metadata",
        "model",
        "state",
    ]

    state: tuple[Enum | str] | None
    """state machine state(s) in which this property can be written, any state when None"""

    delegate: PropertyDelegate | None
    """reads and writes an attribute of another object, like a driver, instead of the `Thing`, None if not delegated"""

    model: Any
    """
    schema the value is validated against - a JSON schema, a pydantic model, or any other kind of schema for
    which a validator is registered with `SchemaValidators`. None when the property has no schema.
    """

    def __init__(
        self,
        default: Any = None,
        *,
        doc: str | None = None,
        constant: bool = False,
        readonly: bool = False,
        allow_None: bool = False,
        label: str | None = None,
        state: list | tuple | str | Enum | None = None,
        db_persist: bool = False,
        db_init: bool = False,
        db_commit: bool = False,
        observable: bool = False,
        model: Any = None,
        class_member: bool = False,
        fget: Callable | None = None,
        fset: Callable | None = None,
        fdel: Callable | None = None,
        fcomparator: Callable | None = None,
        delegate: PropertyDelegate | None = None,
        deepcopy_default: bool = False,
        per_instance_descriptor: bool = False,
        remote: bool = True,
        precedence: float | None = None,
        metadata: dict | None = None,
    ) -> None:
        """
        Initialize a `Property` object.

        Parameters
        ----------
        default: None or corresponding to property type
            The default value of the property.

        doc: str, default empty
            docstring explaining what this property represents.

        allow_None: bool, default `False`
            if `True`, None is accepted as a valid value in addition to any other values that are allowed.

        readonly: bool, default `False`
            if `True`, the value cannot be changed at all. Either the value is fetched always or a getter method
            is executed which may still generate dynamic values at each read/get operation.

        constant: bool, default `False`
            if `True`, the value can be changed only once when `allow_None` is set to `True`. The
            value is otherwise constant on the `Thing` instance.

        observable: bool, default `False`
            if `True`, pushes change events after every read and write if the value is different from the previous operation.
            Supply a function if interested to evaluate on what conditions the change event must be emitted.
            Default condition is a plain not-equal-to operator.

        state: str | Enum, default None
            state of state machine where property write can be executed

        db_persist: bool, default `False`
            if `True`, every write is stored in a database and the property value persists `Thing` instance destruction and
            recreation. The loaded value from database is written into the property at `Thing.__post_init__`.
            set `Thing.use_default_db` to `True`, to set up a default SQLite database or supply a `db_config_file`.

        db_init: bool, default `False`
            if `True`, property's first value is loaded from database and written using setter.
            Further writes are not written to database. Use this to load predetermined configuration which may change at
            a later time temporarily. if `db_persist` is `True`, this value is ignored.

        db_commit: bool,
            if `True`, all write values are stored to database. The database value is not loaded at `Thing.__post_init__()`.
            if db_persist is `True`, this value is ignored.

        fget: Callable, default None
            custom getter method, mandatory when setter method is also custom supplied.

        fset: Callable, default None
            custom setter method

        fdel: Callable, default None
            custom deleter method

        delegate: PropertyDelegate, default None
            reads and writes an attribute of another object instead of the `Thing`, used instead of `fget` and `fset`.

        remote: bool, default `True`
            set to `False` to make the property local/not remotely accessible

        label: str, default extracted from object name
            optional text label to be used when this Property is shown in a listing. If no label is supplied,
            the attribute name for this property in the owning `Thing` object is used.

        metadata: dict, default None
            store your own metadata for the property which gives useful (and modifiable) information
            about the property. Properties operate using slots which means you cannot set foreign attributes on this object
            normally. This metadata dictionary should overcome this limitation.

        per_instance_descriptor: bool, default `False`
            whether a separate Property instance will be created for every `Thing` instance. `False` by default.
            If `False`, all instances of a `Thing` class will share the same Property object, including all validation
            attributes (bounds, allow_None etc.).

        deepcopy_default: bool, default `False`
            controls whether the default value of this Property will be deepcopied when a `Thing` object is instantiated (if
            `True`), or if the single default value will be shared by all `Thing` instances (if `False`). For an immutable
            Property value, it is best to leave deep_copy at the default of `False`. For a mutable Property value,
            for example - lists and dictionaries, the default of `False` is also appropriate if you want all instances to share
            the same value state, e.g. if they are each simply referring to a single global object like a singleton.
            If instead each `Thing` should have its own independently mutable value, deep_copy should be set to
            `True`. This setting is similar to using `field`'s `default_factory` in python dataclasses.

        class_member : bool, default `False`
            when `True`, property is set on `Thing` class instead of `Thing` instance.

        precedence: float, default None
            a numeric value, usually in the range 0.0 to 1.0, which allows the order of Properties in a class to be defined in
            a listing or e.g. in GUI menus. A negative precedence indicates a property that should be hidden in such listings.

        Raises
        ------
        ValueError
            if `delegate` is given together with `fget` or `fset`.
        """
        if delegate is not None:
            if fget is not None or fset is not None or fdel is not None:
                raise ValueError("a delegated property takes its getter, setter and deleter from the delegate")
            fget, fset, fdel = delegate.get, delegate.set, delegate.delete
        super().__init__(
            default=default,
            doc=doc,
            constant=constant,
            readonly=readonly,
            allow_None=allow_None,
            label=label,
            per_instance_descriptor=per_instance_descriptor,
            deepcopy_default=deepcopy_default,
            class_member=class_member,
            fget=fget,
            fset=fset,
            fdel=fdel,
            isbound=delegate is not None,
            precedence=precedence,
        )
        self.delegate = delegate
        self.db_persist = db_persist
        self.db_init = db_init
        self.db_commit = db_commit
        self.fcomparator = fcomparator
        self.metadata = metadata
        self._observable_event_descriptor = None
        if observable:
            self._observable_event_descriptor = Event()
        self._remote = remote

        self.state = Tuple(
            default=None,
            item_type=(Enum, str),
            allow_None=True,
            accept_list=True,
            accept_item=True,
        ).validate_and_adapt(state)

        self.model = None
        self._schema_validator = None
        if not model:
            return
        if SchemaValidators.is_supported(model):
            self.model = model
            if global_config.VALIDATE_SCHEMAS:
                SchemaValidators.check_schema(model)
            self._schema_validator = SchemaValidators.for_schema(model)(model)
        else:
            self._schema_validator = SchemaValidators.for_plain_type(model)
            self.model = self._schema_validator.schema

    def __set_name__(self, owner: Any, attrib_name: str) -> None:
        super().__set_name__(owner, attrib_name)
        if self._observable_event_descriptor:
            _observable_event_name = f"{self.name}_change_event"
            self._old_value_internal_name = f"{self._internal_name}_old_value"
            self._observable_event_descriptor.doc = f"change event for {self.name}"
            self._observable_event_descriptor._observable = True
            self._observable_event_descriptor.__set_name__(owner, _observable_event_name)
            # This is a descriptor object, so we need to set it on the owner class
            setattr(owner, _observable_event_name, self._observable_event_descriptor)

    @property
    def schema_validator(self) -> BaseSchemaValidator | None:
        """Validator for the value of this property, created with the property, None if the property has no model."""
        return self._schema_validator

    def __get__(self, obj: Thing, objtype: ParameterizedMetaclass) -> Any:  # ty: ignore[invalid-method-override]
        read_value = super().__get__(obj, objtype)
        self.push_change_event(obj, read_value)
        return read_value

    def push_change_event(self, obj: Thing, value: Any) -> None:
        """
        Pushes change event both on read and write if an event publisher object is available on the owning `Thing`.

        An event publisher will be available upon serving the `Thing` instance.

        Parameters
        ----------
        obj: Thing
            the `Thing` instance owning this property
        value: Any
            the value that was just read or written
        """
        if obj is None:
            return
        if self._observable_event_descriptor and obj.event_bus:
            event_dispatcher = getattr(obj, self._observable_event_descriptor.name, None)  # type: EventDispatcher
            old_value = obj.__dict__.get(self._old_value_internal_name, NotImplemented)
            obj.__dict__[self._old_value_internal_name] = value
            if self.fcomparator:
                if issubklass(self.fcomparator, classmethod):
                    if not self.fcomparator(self.owner, old_value, value):
                        return
                elif not self.fcomparator(obj, old_value, value):
                    return
            elif old_value == value:
                return
            event_dispatcher.push(value)  # ty: ignore[unresolved-attribute]

    def validate_and_adapt(self, value) -> Any:
        """
        Validate the given value and adapt it if a proper logical reasoning can be given.

        For example, cropping a number to its bounds.

        Returns
        -------
        Any
            modified or original value.

        Raises
        ------
        ValueError
            If the value is None but None is not allowed.
        """
        if value is None:
            if self.allow_None:
                return
            else:
                raise ValueError(f"Property {self.name} does not allow None values")
        if self.model:
            value = self.schema_validator.validate(value)  # ty: ignore[unresolved-attribute]  # created with the model
        return super().validate_and_adapt(value)

    def external_set(self, obj: Thing, value: Any) -> None:
        """
        Called when the value of the property is set from an external source, e.g. a remote client.

        Introduces a state machine check before allowing the set operation.

        Raises
        ------
        StateMachineError
            If the `Thing` instance is in a state where this property cannot be written.
        """
        if self.state is None or (
            hasattr(obj, "state_machine") and obj.state_machine.current_state in self.state  # ty: ignore[unresolved-attribute]
        ):
            return self.__set__(obj, value)
        else:
            raise StateMachineError(
                "Thing {} is in `{}` state, however attribute can be written only in `{}` state".format(
                    obj.id,
                    obj.state_machine.current_state,  # ty: ignore[unresolved-attribute]
                    self.state,
                )
            )

    def _post_value_set(self, obj, value: Any) -> None:
        if (self.db_persist or self.db_commit) and getattr(obj, "db_engine", None) is not None:
            obj.db_engine.set_property(self, value)
        self.push_change_event(obj, value)
        return super()._post_value_set(obj, value)

    def comparator(self, func: Callable) -> Callable:
        """
        Register a comparator method using this decorator to decide when to push a change event.

        Signature of the comparator method must be:
        ```
        def func(self, old_value, new_value) -> bool
        ```

        Parameters
        ----------
        func: Callable
            a method which takes two arguments - the old value and new value - and returns
            `True` if the values are considered different enough to push a change event.
            If the method is a classmethod, the first argument will be the owning class.
            If the method is a normal method, the first argument will be the owning instance.
            The second and third arguments will be the old and new values respectively.

        Returns
        -------
        Callable
            the supplied function, no modifications made but a reference is stored
        """
        self.fcomparator = func
        return func

    def set_handler(
        self,
        fget: Callable | None = None,
        fset: Callable | None = None,
        override: bool = False,
    ) -> None:
        """
        Register functions reading and writing the value of this property, used by the API-first approach.

        Handlers are called without the `Thing` instance, as `fget()` and `fset(value)`. Writes are validated
        against the property schema before `fset` runs.

        Parameters
        ----------
        fget: Callable
            returns the current value
        fset: Callable, optional
            receives the validated value, required for writable properties and not accepted for read-only ones
        override: bool
            replace a handler or implementation already present, otherwise only a placeholder or a stored value
            is replaced

        Raises
        ------
        TypeError
            if `fget` is missing, or `fset` does not match whether the property is writable
        ValueError
            if the property is already implemented and `override` is `False`
        """
        if fget is None:
            raise TypeError(f"property {self.name!r} needs an fget handler")
        writable = not (self.readonly or self.constant)
        if fset is not None and not writable:
            raise TypeError(f"property {self.name!r} is read-only, it takes no fset handler")
        if writable and fset is None:
            # a half-registered writable property would only fail later, on its first write
            raise TypeError(f"property {self.name!r} is writable, it needs an fset handler as well")
        implemented = self.delegate is not None or (
            self.fget is not None and not isinstance(self.fget, UnhandledProperty)
        )
        if implemented and not override:
            raise ValueError(f"property {self.name!r} already has a handler, pass override=True to replace it")
        # fget, fset and isbound change together, isbound with a missing handler fails on every access
        self.delegate = None
        self.fget = fget
        self.fset = fset
        self.isbound = True # true for functional handlers although not exactly "bound"

    @property
    def is_remote(self):
        """`False` if the property is not remotely accessible."""
        return self._remote

    @property
    def observable(self) -> bool:
        """`True` if the property pushes change events on read and write."""
        return self._observable_event_descriptor is not None

    def to_metadata(self, owner_inst: Thing | None = None, format: str = "wot") -> PropertyMetadata:
        """
        Generates a `PropertyAffordance` TD fragment for this Property.

        Parameters
        ----------
        owner_inst: Thing, optional
            The instance of the owning `Thing` object. If not supplied, the class is used.
        format: str, default "wot"
            The metadata format to generate the affordance in. Currently, the only supported format is "wot" or
            W3C Web of Things.

        Returns
        -------
        PropertyAffordance
            the affordance TD fragment for this property

        Raises
        ------
        ValueError
            If the specified format is not supported. Currently, the only supported format is
            "wot" or W3C Web of Things.
        """
        from hololinked import MetadataFormats

        return MetadataFormats.get(format).property.from_descriptor(self, owner_inst or self.owner)


class PropertyDelegate:
    """Reads and writes an attribute of another object for a property, such as a driver serving a Thing Model."""

    __slots__ = ("impl", "member_name", "thing", "delegate", "bound")

    def __init__(
        self,
        impl: Any,
        member_name: str,
        thing: Thing | None = None,
        delegate: Any = None,
        bound: bool = False,
    ) -> None:
        """
        Initialize the delegate.

        Parameters
        ----------
        impl: Any
            the object whose attribute implements the property
        member_name: str
            name of the attribute on that object, a dotted name `a.b.c` walks the attributes at every access
        thing: Thing | None, optional
            the `Thing` owning the property, set later if it does not exist yet
        delegate: Any, optional
            the member of `impl` implementing the property, either unbound through `get(impl)`, `set(impl, value)`
            and `delete(impl)`, or already bound to its owner through `get()`, `set(value)` and `delete()`.
            Use this argument when the property has a custom implementation for getting, setting, or deleting its
            value which is not auto-invoked with `getattr(impl, member_name)`, `setattr(impl, member_name, value)`,
            or `delattr(impl, member_name)`.
        bound: bool
            whether the delegate is already bound to its owner, otherwise `impl` is passed as first argument.
            See `hololinked.core.utils.is_unbound_property_delegate()`.
        """
        self.impl = impl
        self.member_name = member_name
        self.thing = thing
        self.delegate = delegate
        self.bound = bound

    def get(self) -> Any:
        """
        Read the attribute.

        Returns
        -------
        Any
            the value of the attribute
        """
        if self.delegate is not None and hasattr(self.delegate, "get"):
            return self.delegate.get() if self.bound else self.delegate.get(self.impl)
        return attrgetter(self.member_name)(self.impl)  # also walks dotted names, a.b.c

    def set(self, value: Any) -> None:
        """
        Write the attribute.

        Parameters
        ----------
        value: Any
            the value to write to the attribute
        """
        if self.delegate is not None and hasattr(self.delegate, "set"):
            if self.bound:
                self.delegate.set(value)
            else:
                self.delegate.set(self.impl, value)
            return
        parent, _, leaf = self.member_name.rpartition(".")  # the owner of a dotted name a.b.c is looked up every call
        owner = attrgetter(parent)(self.impl) if parent else self.impl
        setattr(owner, leaf, value)

    def delete(self) -> None:
        """
        Delete the attribute.

        Raises
        ------
        AttributeError
            If the attribute does not exist.
        """
        if self.delegate is not None and hasattr(self.delegate, "delete"):
            if self.bound:
                self.delegate.delete()
            else:
                self.delegate.delete(self.impl)
            return
        parent, _, leaf = self.member_name.rpartition(".")  # the owner of a dotted name a.b.c is looked up every call
        owner = attrgetter(parent)(self.impl) if parent else self.impl
        delattr(owner, leaf)

    def __repr__(self) -> str:
        return f"<PropertyDelegate({type(self.impl).__name__}.{self.member_name})>"


class UnhandledProperty:
    """
    Placeholder getter and setter of a property produced from a Thing Model without an implementation.

    Installed so that production succeeds in the API-first approach, where handlers are registered after the `Thing`
    exists. Any read or write fails with a clear error until `Property.set_handler()` replaces it. Kept as a class,
    not a function, so registration can recognise it with `isinstance` and allow replacing it without `override`.
    """

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        """
        Initialize the placeholder.

        Parameters
        ----------
        name: str
            name of the property, used in the error message
        """
        self.name = name

    def __call__(self, *args: Any) -> Any:
        """
        Fail the read or write.

        Accepts any positional arguments since it stands in for both `fget(obj)` and `fset(obj, value)`.

        Raises
        ------
        NotImplementedError
            always, the property has no handler yet
        """
        raise NotImplementedError(f"property {self.name!r} has no handler, register one with set_handler()")

    def __repr__(self) -> str:
        return f"<UnhandledProperty({self.name})>"


__all__ = [Property.__name__, PropertyDelegate.__name__, UnhandledProperty.__name__]
