"""Metadata Management Abstract Base Class."""

from __future__ import annotations

import inspect

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, ClassVar, Self, cast

from pydantic import BaseModel, ConfigDict

from hololinked.constants import ResourceTypes


if TYPE_CHECKING:
    from collections.abc import Mapping

    from hololinked.core.actions import Action
    from hololinked.core.events import Event
    from hololinked.core.property import Property
    from hololinked.core.thing import Thing, ThingMeta


class ConformanceError(TypeError):
    """
    Metadata conformance error while parsing it from a document.

    i.e. the device description language or an API did not confirm to the implementation given or asked to be created.
    """

    def __init__(self, problems: list[str]) -> None:
        """
        Initialize the error.

        Parameters
        ----------
        problems: list[str]
            every problem found
        """
        self.problems = problems
        super().__init__(
            "implementation does not conform to the Device Description Language:\n"
            + "\n".join(f"- {p}" for p in problems)
        )


class Metadata(BaseModel):
    """A base class to generate device or Thing metadata and conversely produce a Thing instance from the metadata."""

    model_config = ConfigDict(extra="allow")

    def __init__(
        self,
        thing: Thing | None = None,
        ignore_errors: bool = False,
        skip_names: list[str] | None = [],
    ) -> None:
        """
        Initialize the Metadata.

        Parameters
        ----------
        thing: Thing | None, optional
            The `Thing` instance for which the metadata is being generated. None, if the Thing instance is to be
            produced from the metadata.
        ignore_errors: bool, optional
            Whether to ignore errors during metadata generation. Defaults to False.
        skip_names: list[str], optional
            List of property, action, or event names to skip when generating the metadata. Defaults to an empty list.
        """
        super().__init__()
        self.thing = thing
        self.ignore_errors = ignore_errors
        self.skip_names = skip_names or []

    def generate(self) -> Metadata:
        """Populate the metadata from the Thing instance."""
        raise NotImplementedError("Implement generate() in subclass")

    def produce(self, *args: Any, **kwargs: Any) -> Thing:
        """Produce a Thing instance from the metadata."""
        raise NotImplementedError("Implement produce() in subclass")

    properties: Mapping[str, PropertyMetadata]
    """properties the metadata describes, keyed by name"""
    actions: Mapping[str, ActionMetadata]
    """actions the metadata describes, keyed by name"""
    events: Mapping[str, EventMetadata]
    """events the metadata describes, keyed by name"""

    @staticmethod
    def compile_descriptors_from(
        model: Metadata,
        impl: Any,
        member_names_map: Mapping[str, str] | None = None,
        allow_extra: bool = False,
        validator: str = "pydantic",
        **kwargs: Any,
    ) -> dict[str, Property | Action | Event]:
        """
        Match the members of an object to the interactions of a Device Description Language and create their descriptors.

        Parameters
        ----------
        model: Metadata
            the Device Description Language
        impl: Any
            the object implementing it, its members are looked up statically. `None` for the API-first approach,
            where handlers are registered on the produced `Thing` afterwards, interactions without a stored value
            then get placeholders that raise `NotImplementedError` until a handler is registered.
        member_names_map: Mapping[str, str], optional
            interaction name mapped to the member implementing it, when the two differ
        allow_extra: bool
            keep `Property`, `Action` and `Event` members that are not in the Device Description Language
        validator: str
            name the validator of payloads is registered under with `SchemaValidators`
        **kwargs: Any
            `property_impl` - type (or tuple of types) of members implementing a property through
            `get(impl)`, `set(impl, value)` and `delete(impl)`; `action_impl` - type (or tuple of types) of members
            implementing an action through `__call__(impl, *args, **kwargs)`; `dynamic_attributes` - bool, a property
            whose member is not found statically is read and written on the object at access time (through its
            `__getattr__` / `__setattr__`, dotted names like `a.b.c` walk the attributes) instead of being stored on
            the `Thing`. Such members are checked on first use only.

        Returns
        -------
        dict[str, Property | Action | Event]
            the descriptors keyed by their name in the Device Description Language, not yet assigned to a class

        Raises
        ------
        ConformanceError
            listing every problem found
        """  # noqa: DOC501 - the TypeErrors raised below are collected as problems
        from hololinked.core.actions import Action, ActionDelegate
        from hololinked.core.events import Event, EventDelegate
        from hololinked.core.property import Property, PropertyDelegate
        from hololinked.core.thing import Thing
        from hololinked.core.utils import is_unbound_action_delegate, is_unbound_property_delegate, make_placeholder

        member_names_map = dict(member_names_map or {})
        property_impl = kwargs.get("property_impl")
        action_impl = kwargs.get("action_impl")
        dynamic_attributes = kwargs.get("dynamic_attributes", False)
        # API-first: without an implementation object, handlers are registered on the produced Thing afterwards,
        # so missing ones become placeholders that fail on use instead of conformance errors
        is_functional_handler = impl is None
        interaction_names = {*model.properties, *model.actions, *model.events}
        problems = [
            f"member_names maps {name!r}, which is not in the Device Description Language"
            for name in member_names_map
            if name not in interaction_names
        ]
        descriptors: dict[str, Property | Action | Event] = {}

        for name, affordance in model.properties.items():
            builtin = getattr(Thing, name, None)
            member_name = member_names_map.get(name, name)
            impl_member = None if member_name.startswith("_") else inspect.getattr_static(impl, member_name, None)
            try:
                # check overlap with builtins
                if builtin is not None:
                    # our `Thing` class already defines this property, its presence on the implementation object may
                    # cause a conflict
                    if not (isinstance(builtin, Property) and getattr(builtin, "is_remote", True)):
                        # the member on the Thing class is not a remote Property, cannot be present on the DDL
                        # as it is not exposed
                        raise TypeError(f"clashes with Thing.{name}")
                    if impl_member is None:
                        # defined on Thing only, no conflict.
                        # TODO, slightly misleading, how will the impl access it?
                        continue
                if impl_member is None:
                    if dynamic_attributes and not member_name.startswith("_"):
                        # resolved on the object at access time, e.g. members loaded by a __getattr__
                        descriptors[name] = affordance.to_descriptor(
                            delegate=PropertyDelegate(impl, member_name),
                            validator=validator,
                        )
                    elif is_functional_handler and not affordance.has_starting_value:
                        # nothing to store a first value from, reads and writes wait for a registered handler
                        placeholder = make_placeholder("property", name)
                        descriptor = cast(
                            Property,
                            affordance.to_descriptor(fget=placeholder, fset=placeholder, validator=validator),
                        )
                        if descriptor.readonly or descriptor.constant:
                            # writes are rejected by the descriptor itself, a setter would never be reached
                            descriptor.fset = None
                        descriptors[name] = descriptor
                    else:
                        # the value is stored on the Thing as an internal attribute.
                        # TODO, slightly misleading, how will the impl access it?
                        descriptors[name] = affordance.to_descriptor(validator=validator)
                    continue
                # check the type of the implementation
                is_custom_property_impl_type = property_impl is not None and isinstance(impl_member, property_impl)
                is_data_descriptor = inspect.isdatadescriptor(impl_member) and not isinstance(impl_member, Property)
                is_plain_attribute = not hasattr(type(impl_member), "__get__") and not callable(impl_member)
                if not (is_custom_property_impl_type or is_data_descriptor or is_plain_attribute):
                    raise TypeError(
                        f"implemented by a {type(impl_member).__name__}, only a @property, a data descriptor,"
                        " a plain attribute or a property_impl implements a property"
                    )
                # create the descriptor now
                descriptor = cast(
                    Property,
                    affordance.to_descriptor(
                        delegate=PropertyDelegate(
                            impl,
                            member_name,
                            delegate=impl_member if is_custom_property_impl_type else None,
                            bound=is_custom_property_impl_type and not is_unbound_property_delegate(impl_member),
                        ),
                        validator=validator,
                    ),
                )
                # check readonly, constant and its consistency with the implementation
                if isinstance(impl_member, property):
                    if descriptor.readonly and impl_member.fset is not None:
                        raise TypeError("read-only, but the @property has a setter")
                    if not (descriptor.readonly or descriptor.constant) and impl_member.fset is None:
                        raise TypeError("writable, but the @property has no setter")
                if (
                    is_custom_property_impl_type
                    and not (descriptor.readonly or descriptor.constant)
                    and not callable(getattr(impl_member, "set", None))
                ):
                    # a set() on a read-only property_impl is allowed, as the Thing already blocks writes
                    raise TypeError(f"writable, but the {type(impl_member).__name__} has no set()")
                descriptors[name] = descriptor
            except (TypeError, ValueError) as ex:
                problems.append(f"property {name!r}: {ex}")

        for name, affordance in model.actions.items():
            builtin = getattr(Thing, name, None)
            member_name = member_names_map.get(name, name)
            impl_member = None if member_name.startswith("_") else inspect.getattr_static(impl, member_name, None)
            try:
                # same comments as for properties
                if builtin is not None:
                    if not (isinstance(builtin, Action) and getattr(builtin, "is_remote", True)):
                        raise TypeError(f"clashes with Thing.{name}")
                    if impl_member is None:
                        continue
                if impl_member is None:
                    if not is_functional_handler:
                        # this if condition differs from properties, as actions must have a handler
                        raise TypeError("has no handler")
                    action_descriptor = cast(
                        Action, affordance.to_descriptor(make_placeholder("action", name), validator=validator)
                    )
                    # called without the Thing instance, like the functional handler that replaces it later
                    action_descriptor.isbound = True
                    descriptors[name] = action_descriptor
                    continue
                is_custom_action_impl_type = action_impl is not None and isinstance(impl_member, action_impl)
                if not is_custom_action_impl_type and not (
                    inspect.isfunction(impl_member)
                    or inspect.ismethod(impl_member)
                    or isinstance(impl_member, (staticmethod, classmethod))
                ):
                    raise TypeError(
                        f"implemented by a {type(impl_member).__name__},"
                        " only a method or an action_impl implements an action"
                    )
                if is_custom_action_impl_type:
                    bound = not is_unbound_action_delegate(impl_member.__call__, getattr(affordance, "input", None))
                    action_delegate = ActionDelegate(impl, member_name, delegate=impl_member, bound=bound)
                else:
                    action_delegate = ActionDelegate(impl, member_name, delegate=None)
                descriptors[name] = affordance.to_descriptor(action_delegate, validator=validator)
            except (TypeError, ValueError) as ex:
                problems.append(f"action {name!r}: {ex}")

        for name, affordance in model.events.items():
            builtin = getattr(Thing, name, None)
            member_name = member_names_map.get(name, name)
            impl_member = None if member_name.startswith("_") else inspect.getattr_static(impl, member_name, None)
            try:
                # same comments as for properties
                if builtin is not None:
                    if not (isinstance(builtin, Event) and getattr(builtin, "is_remote", True)):
                        raise TypeError(f"clashes with Thing.{name}")
                    if impl_member is None:
                        continue
                if impl_member is not None:
                    raise TypeError(
                        "is created from the Device Description Language, "
                        f"remove the {type(impl_member).__name__} named after it"
                    )
                descriptors[name] = affordance.to_descriptor(validator=validator)
            except (TypeError, ValueError) as ex:
                problems.append(f"event {name!r}: {ex}")

        if not allow_extra:
            claimed = {member_names_map.get(name, name) for name in interaction_names}
            problems += [
                f"{type(member).__name__} {name!r} is not in the Device Description Language, pass allow_extra=True to keep it"
                for name, member in inspect.getmembers_static(impl)
                if isinstance(member, (Property, Action, Event)) and name not in claimed and not hasattr(Thing, name)
            ]
        if problems:
            raise ConformanceError(problems)
        # update the impl object itself only if there is no conformance errors
        for name, descriptor in descriptors.items():
            if isinstance(descriptor, Event):
                descriptor.delegate = EventDelegate(impl, name)
                if impl is not None:
                    # an implementation object reaches its events through this attribute,
                    # API-first code pushes through thing.events instead
                    setattr(impl, member_names_map.get(name, name), descriptor.delegate)
        return descriptors

    def add_interactions(self) -> None:
        """
        Add interaction(-affordances) to the metadata - properties, actions and events.

        This is to be tailored for the specific standard.
        """
        raise NotImplementedError("Implement add_interactions() in subclass")

    def json(self, **kwargs) -> dict[str, Any]:  # ty: ignore[invalid-method-override]
        """
        Return the JSON string representation.

        Returns
        -------
        dict[str, Any]
            The JSON string representation.
        """
        return self.model_dump(**kwargs)


class InteractionMetadata(BaseModel):
    """
    Generate metadata for a property, action or event.

    A property, action or event is called as an interaction(-affordance), and the metadata generated for it
    is named here as interaction metadata. This base class defines metadata methods common to all of properties,
    actions or events, and could be common to different metadata or device description standards. Specific standards
    need to extend this class.
    """

    _custom_metadata_generators: ClassVar[dict]

    def __init__(self):
        super().__init__()
        self._name = None
        self._objekt = None
        self._thing_id = None
        self._thing_cls = None
        self._owner = None

    @property
    def what(self) -> Enum:
        """Whether it is a property, action or event."""
        raise NotImplementedError("Unknown interaction (property, action, or event?), implement in subclass")

    @property
    def owner(self) -> Thing:
        """
        Owning `Thing` instance or `Thing` class of the interaction.

        Depending on how this object was created, returns either an instance or a class.

        Raises
        ------
        AttributeError
            If the owner is not set, which means this interaction is not properly bound to a `Thing`
            instance or class. Dont explicitly instantiate this class without the context of a `Thing` instance
            or class, or at least dont prematurely access this attribute.
        """
        if self._owner is None:
            raise AttributeError("owner is not set for this interaction")
        return self._owner

    @property
    def owner_cls(self) -> ThingMeta:
        """
        Return the owning `Thing` class of the interaction.

        Raises
        ------
        AttributeError
            If the owner is not set, which means this interaction is not properly bound to a `Thing`
            instance or class. Dont explicitly instantiate this class without the context of a `Thing` instance
            or class, or at least dont prematurely access this attribute.
        """
        if self._thing_cls is None:
            raise AttributeError("owner_cls is not set for this interaction")
        return self._thing_cls

    @property
    def objekt(self) -> Property | Action | Event:
        """
        Object instance of the interaction, instance of `Property`, `Action` or `Event`.

        Raises
        ------
        AttributeError
            If the metadata is not bound to any interaction object.
            Use `Thing<instance>.<property>.to_metadata()` only method to generate this metadata
            from a property object or similarly for action and event.
        """
        if self._objekt is None:
            raise AttributeError("Metadata bound to unknown object (property, action or event).")
        return self._objekt

    @property
    def name(self) -> str:
        """
        Name of the interaction that could be used as a key in the metadata.

        Raises
        ------
        AttributeError
            If the metadata is not bound to any interaction object. This usually happens
            when the metadata is not generated from an interaction object, but created manually or from a
            different source. Use `Thing<instance>.<property>.to_metadata()` only to generate the metadata
            from a property object, and similarly for action and event.
        """
        if self._name is None:
            raise AttributeError("Metadata bound to unknown object (property, action or event).")
        return self._name

    @property
    def thing_id(self) -> str:
        """
        ID of the `Thing` instance owning the interaction, if available, otherwise None.

        Raises
        ------
        AttributeError
            If the metadata is not bound to any `Thing` instance. This usually happens
            when the metadata is not generated from an interaction object, but created manually or from a
            different source. Use `thing.properties.descriptors[<property>].to_metadata()`
            only to generate the metadata from a property object, and similarly for an action and event.
        """
        if self._thing_id is None:
            raise AttributeError("Metadata bound to unknown Thing (property, action or event's owner unknown).")
        return self._thing_id

    @property
    def thing_cls(self) -> ThingMeta:
        """
        `Thing` class owning the interaction.

        Raises
        ------
        AttributeError
            If the metadata is not bound to any `Thing` class. This usually happens
            when the metadata is not generated from a `Thing` class, but created manually or from a
            different source. Use `thing.properties.descriptors[<property>].to_metadata()` or `Thing.properties.descriptors[<property>].to_metadata()` only method to generate the metadata from a property object, and similarly for action and event.
            only method to generate the metadata from a property object, and similarly for action and event.
        """
        if self._thing_cls is None:
            raise AttributeError("Metadata bound to unknown Thing class (property, action or event's owner unknown).")
        return self._thing_cls

    def build(self) -> None:
        """Populate the fields of the metadata for the specific interaction."""
        raise NotImplementedError("build must be implemented in subclass of InteractionMetadata")

    @classmethod
    def from_descriptor(
        cls,
        interaction: Property | Action | Event,
        owner: Thing | ThingMeta,
    ) -> Self:
        """
        Instantitate and build the metadata for the specific interaction.

        Use the `json()` method to get the JSON representation of the metadata.

        Note that this method is different from `build()` method as its supposed to be used as a classmethod
        to create an instance. Although, it internally calls `build()`, and some additional steps can be included.

        Parameters
        ----------
        interaction: Property | Action | Event
            interaction object for which the metadata is to be built
        owner: Thing | ThingMeta
            owner of the interaction

        Returns
        -------
        PropertyMetadata | ActionMetadata | EventMetadata
            Instance of this class with the metadata fields populated.
        """
        raise NotImplementedError("from_descriptor() must be implemented in subclass of InteractionMetadata")

    @classmethod
    def from_metadata(cls, name: str, metadata: dict[str, Any], strict: bool = True) -> Self:
        """
        Populate the metadata from the provided JSON and return it as an instance of this class.

        It is assumed that the interaction is a key in the provided JSON, so one needs to supply the name.

        Parameters
        ----------
        name: str
            name of the interaction used as key in the metadata
        metadata: JSON
            metadata JSON dictionary (the entire one, not just the component of the interaction)
        strict: bool, default True
            Unknown keys will raise an error if True, default True

        Returns
        -------
        Self
            Instance of this class.

        Raises
        ------
        ValueError
            If the interaction type cannot be determined from the metadata.
        """
        raise NotImplementedError

    def to_descriptor(self, *args: Any, **kwargs: Any) -> Property | Action | Event:
        """
        Convert the metadata back to a `Property`, `Action` or `Event` descriptor object.

        Each kind of interaction takes its own arguments, such as the handlers implementing it.

        Returns
        -------
        Property | Action | Event
            The corresponding descriptor object of the interaction.

        Raises
        ------
        NotImplementedError
            If the method is not implemented in the subclass, or if the metadata cannot be converted to any of the descriptor objects.
        """
        raise NotImplementedError("to_descriptor() must be implemented in subclass of InteractionMetadata")

    @classmethod
    def register_descriptor(
        cls,
        descriptor: Property | Action | Event,
        metadata_generator: type[InteractionMetadata],
    ) -> None:
        """
        Register a custom metadata generator for a descriptor.

        Parameters
        ----------
        descriptor: Property | Action | Event
            The descriptor class
        metadata_generator: type[InteractionMetadata]
            `InteractionMetadata` subclass that implements the custom metadata generation logic for the descriptor.
            Either override the `from_descriptor()` method or the `build()` method.

        Raises
        ------
        TypeError
            If the descriptor is not an instance of `Property`, `Action` or `Event`, or if the metadata generator is not an
            instance of `InteractionMetadata`.
        """
        raise NotImplementedError

    def build_non_compliant_metadata(self) -> None:
        """If there is additional non standard metadata to be added, they can be added here."""

    def override_defaults(self, **kwargs):
        """
        Override default values with provided keyword arguments, especially thing_id, owner name, object name etc.

        Any logic to trigger side effects while setting those values should be handled here, either by
        reimplementing the method in the subclass or calling the super().override_defaults(**kwargs).
        """
        for key, value in kwargs.items():
            if key == "name":
                self._name = value
            elif key == "thing_id":
                self._thing_id = value
            elif key == "owner":
                self._owner = value
            elif key == "thing_cls":
                self._thing_cls = value
            elif hasattr(self, key) or key in self.model_fields:
                setattr(self, key, value)

    def __hash__(self):
        return hash(self.thing_id or ("" + self.thing_cls.__name__ if self.thing_cls else "" + self.name))

    def __str__(self):
        if self.thing_cls:
            return f"{self.__class__.__name__}({self.thing_cls.__name__}({self.thing_id}).{self.name})"
        return f"{self.__class__.__name__}({self.name} of {self.thing_id})"

    def __eq__(self, value):
        if not isinstance(value, self.__class__):
            return False
        if self.thing_id is None or value.thing_id is None:
            if self.owner is None or value.owner is None:
                # cannot determine anymore
                return False
            # basically you need to have an owner for the interaction affordance
            # and a name to determine its equality. We should never check the owner
            # by the name, but by the object, otherwise the equality cannot be gauranteed
            if (self.owner == value.owner or self.thing_cls == value.thing_cls) and self.name == value.name:
                return True
            return False
        return self.thing_id == value.thing_id and self.name == value.name

    def __deepcopy__(self, memo):  # ty: ignore[invalid-method-override]
        raise NotImplementedError("Implement in subclass")

    def __getstate__(self):
        state = self.__dict__.copy()
        # Remove possibly unpicklable entries
        if "_owner" in state:
            del state["_owner"]
        if "_thing_cls" in state:
            del state["_thing_cls"]
        if "_objekt" in state:
            del state["_objekt"]
        return state

    def json(self) -> dict[str, Any]:  # ty: ignore[invalid-method-override]
        """Return the JSON representation."""
        raise NotImplementedError("json() must be implemented in subclass of InteractionMetadata")


class PropertyMetadata(InteractionMetadata):
    """Generate property metadata from `Property` descriptor object."""

    @property
    def what(self) -> Enum:  # noqa: D102
        return ResourceTypes.PROPERTY

    @classmethod
    def from_descriptor(cls, property: Property, owner: Thing | ThingMeta) -> PropertyMetadata:  # noqa: D102 # ty: ignore[invalid-method-override]
        raise NotImplementedError

    @property
    def has_starting_value(self) -> bool:
        """
        Whether a value stored on the `Thing` can be initialised from this metadata.

        Decides if a property produced without an implementation keeps a stored value or waits for a handler.
        """
        raise NotImplementedError("Implement has_starting_value in subclass")


class ActionMetadata(InteractionMetadata):
    """Generate action metadata from `Action` descriptor object."""

    @property
    def what(self) -> Enum:  # noqa: D102
        return ResourceTypes.ACTION

    @classmethod
    def from_descriptor(cls, action: Action, owner: Thing | ThingMeta) -> ActionMetadata:  # noqa: D102 # ty: ignore[invalid-method-override]
        raise NotImplementedError


class EventMetadata(InteractionMetadata):
    """Generate event metadata from `Event` descriptor object."""

    @property
    def what(self) -> Enum:  # noqa: D102
        return ResourceTypes.EVENT

    @classmethod
    def from_descriptor(cls, event: Event, owner: Thing | ThingMeta) -> EventMetadata:  # noqa: D102 # ty: ignore[invalid-method-override]
        raise NotImplementedError


@dataclass
class MetadataFormat:
    """Metadata class for each core component."""

    thing: type[Metadata]
    property: type[PropertyMetadata]
    action: type[ActionMetadata]
    event: type[EventMetadata]
    interaction: type[InteractionMetadata]
