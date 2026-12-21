"""Build the GraphQL schema an AppSync API is deployed with from registered resolvers.

The schema is only needed to deploy the API; resolving events doesn't use it. Python
annotations map to GraphQL types as follows:

- `str`, `int`, `float` and `bool` map to the built-in scalars, and `Decimal` to
  `Float`.
- `pynamo.types.Id`, `pynamo.types.UUID` and the versioned UUID types, such as
  `pynamo.types.UUID4`, map to `ID`.
- `datetime`, `date` and `time` map to `AWSDateTime`, `AWSDate` and `AWSTime`, and
  `dict` to `AWSJSON`.
- `list`, `set` and `frozenset` map to lists.
- `dict[K, Model]`, for a pydantic model, maps to a list of `<Model>Entry` types, each
  with a `key` and a `value`, as GraphQL has no mapping type. It's only supported in
  results, and models can't be nested any deeper in a `dict`'s values.
- Enums map to enums of their member names.
- Pydantic models map to object types of their fields and their public, annotated
  properties. Used as an argument, a model maps to an input type of its fields, named
  with an `Input` suffix. A generic model is named after its arguments and then itself,
  e.g. `Page[User]` is `UserPage`, and `Page` exposes only its `items` and `token`.
- `X | None` makes a type nullable. Every other type is non-null, though an argument
  with a default is optional.

`PublishedTypes` decides which fields each model exposes, leaving out those hidden with
`Router.type`. The schema and the codec share a router's, so they always agree.

Field and argument names go through the router's name converter; type and enum value
names are kept as they are. Descriptions come from Google-style docstrings: a type's or
field's summary, a model's `Attributes:` entries for its fields, and a resolver's
`Args:` entries for its arguments.

Root fields can be printed with the AppSync directives enforcing their authorisation
modes. For APIs with several modes, every object type a root field reaches, through
nested models and lists, is printed with the directives of every mode that reaches it,
so AppSync lets those callers read its fields.
"""

import annotationlib
import dataclasses
import datetime
import decimal
import enum
import typing
from collections.abc import Callable, Collection, Iterable, Mapping
from types import UnionType
from typing import Annotated, Any, NamedTuple, TypeAliasType

import graphql
import pydantic
from graphql import (
    GraphQLArgument,
    GraphQLBoolean,
    GraphQLEnumType,
    GraphQLEnumValue,
    GraphQLField,
    GraphQLFloat,
    GraphQLID,
    GraphQLInputField,
    GraphQLInputObjectType,
    GraphQLInt,
    GraphQLList,
    GraphQLNonNull,
    GraphQLNullableType,
    GraphQLObjectType,
    GraphQLScalarType,
    GraphQLSchema,
    GraphQLString,
    GraphQLType,
)
from graphql.language import (
    ArgumentNode,
    DirectiveNode,
    ListValueNode,
    NameNode,
    ObjectTypeDefinitionNode,
    ScalarTypeDefinitionNode,
    StringValueNode,
)

from ..models import Page
from ..types import UUID, UUID1, UUID3, UUID4, UUID5, UUID6, UUID7, UUID8, Id
from .auth import AuthDirective, FieldAuth
from .docstrings import parse_docstring
from .exceptions import SchemaError
from .resolvers import Operation, Resolver

type NameConverter = Callable[[str], str]
"""Converts a Python field, argument or resolver name to its GraphQL name."""

_AUTH = "auth"
"""The key of a root field's extensions holding its `FieldAuth`, or None."""

# AppSync defines these scalars itself and rejects schemas that declare them
_AWS_JSON = GraphQLScalarType("AWSJSON")
_AWS_DATE_TIME = GraphQLScalarType("AWSDateTime")
_AWS_DATE = GraphQLScalarType("AWSDate")
_AWS_TIME = GraphQLScalarType("AWSTime")
_AWS_SCALAR_NAMES = frozenset(
    scalar.name for scalar in (_AWS_JSON, _AWS_DATE_TIME, _AWS_DATE, _AWS_TIME)
)

# The scalar each Python type maps to, matched exactly (so `bool` isn't an `int`)
_SCALARS: dict[Any, GraphQLScalarType] = {
    str: GraphQLString,
    int: GraphQLInt,
    float: GraphQLFloat,
    bool: GraphQLBoolean,
    decimal.Decimal: GraphQLFloat,
    dict: _AWS_JSON,
    datetime.datetime: _AWS_DATE_TIME,
    datetime.date: _AWS_DATE,
    datetime.time: _AWS_TIME,
}

type _NamedType = (
    GraphQLScalarType | GraphQLEnumType | GraphQLObjectType | GraphQLInputObjectType
)
"""A named GraphQL type this module creates or uses."""

# The identifier aliases published as `ID`; their `...Default` variants unwrap to these
_IDENTIFIERS = frozenset((Id, UUID, UUID1, UUID3, UUID4, UUID5, UUID6, UUID7, UUID8))

# The only `Page` fields published; `errors` holds raw items and validation errors
_PAGE_FIELDS = ("items", "token")

# The fields of a mapping's entry type, named the same whatever the name converter
ENTRY_KEY = "key"
ENTRY_VALUE = "value"


class ModelField(NamedTuple):
    """A field a model exposes in the schema.

    Attributes:
        annotation: The field's type annotation
        description: The field's description, or None
        required: Whether the field must be given to create the model
    """

    annotation: Any
    description: str | None
    required: bool = False


class PublishedField(NamedTuple):
    """A model field as a router publishes it.

    Attributes:
        python_name: The field's or property's name on the model
        annotation: The field's type annotation
        description: The field's description, or None
    """

    python_name: str
    annotation: Any
    description: str | None


def _description(doc: str | None) -> str | None:
    """Get a docstring's summary, its prose before any section, as a description."""
    docstring = parse_docstring(doc)
    return docstring.summary


def _documented_attributes(model: type[pydantic.BaseModel]) -> dict[str, str]:
    """Get the `Attributes:` entries of a model's docstring and its bases', by name.

    A subclass's entry replaces its base's, so fields can be redescribed.
    """
    attributes: dict[str, str] = {}
    for cls in reversed(model.__mro__):
        if issubclass(cls, pydantic.BaseModel) and cls is not pydantic.BaseModel:
            # Only the class's own docstring, as `__doc__` is inherited
            attributes |= parse_docstring(vars(cls).get("__doc__")).attributes
    return attributes


class Unwrapped(NamedTuple):
    """An annotation with its `Annotated` metadata, type aliases and `None` removed.

    Attributes:
        annotation: The underlying annotation
        nullable: Whether the annotation accepts None
        identifier: Whether the annotation is one of the package's identifier types
    """

    annotation: Any
    nullable: bool
    identifier: bool


def unwrap_annotation(annotation: Any) -> Unwrapped:
    """Strip `Annotated`, type aliases and `None` from an annotation.

    Raises:
        SchemaError: If the annotation is a union of more than one type besides None
    """
    nullable = False
    identifier = False
    while True:
        if typing.get_origin(annotation) is Annotated:
            # Metadata such as pydantic constraints doesn't affect the GraphQL type
            annotation = typing.get_args(annotation)[0]
        elif isinstance(annotation, TypeAliasType):
            identifier = identifier or annotation in _IDENTIFIERS
            annotation = annotation.__value__
        elif typing.get_origin(annotation) is UnionType:
            members = typing.get_args(annotation)
            types = [member for member in members if member is not type(None)]
            if len(types) != 1:
                raise SchemaError(f"union types aren't supported: {annotation}")
            nullable = nullable or len(types) < len(members)
            annotation = types[0]
        else:
            return Unwrapped(annotation, nullable, identifier)


class MappingEntry(NamedTuple):
    """The annotations of a `dict[K, Model]`, which is published as a list of entries."""

    key: Any
    value: Any


def _mentions_model(annotation: Any) -> bool:
    """Check whether an annotation is a pydantic model or has one anywhere within it."""
    pending = [annotation]
    aliases: set[Any] = set()
    while pending:
        current = pending.pop()
        origin = typing.get_origin(current)

        if isinstance(current, type) and issubclass(current, pydantic.BaseModel):
            return True
        if origin is None and hasattr(current, "__value__"):
            # An alias, here or from typing_extensions, may refer to itself, so look once
            if current not in aliases:
                aliases.add(current)
                pending.append(current.__value__)
        elif origin is Annotated:
            pending.append(typing.get_args(current)[0])
        else:
            # The origin may be a generic alias, whose value has types of its own
            pending.extend((*typing.get_args(current), *filter(None, (origin,))))
    return False


def mapping_entry(annotation: Any, *, input: bool) -> MappingEntry | None:
    """Get the entry a `dict[K, V]` is published as, or None if it's `AWSJSON`.

    `AWSJSON` is written without looking at its models' fields, so would show the ones
    a router hides. A model is therefore only allowed as the value itself.

    Args:
        annotation: A parametrised `dict`, already unwrapped
        input: Whether the mapping is used as an input

    Raises:
        SchemaError: If the values hold a model any deeper, or `input` is set and they
            hold a model at all
    """
    key, value = typing.get_args(annotation)
    if not _mentions_model(value):
        return None
    if input:
        raise SchemaError(
            f"a dict holding models can't be used as an input: {annotation}; take a "
            "list of models instead"
        )

    # Lists, dicts and other generics around a model aren't classes
    model = unwrap_annotation(value).annotation
    if isinstance(model, type) and issubclass(model, pydantic.BaseModel):
        return MappingEntry(key, value)
    raise SchemaError(
        f"a dict's values can be models, but can't nest them any deeper: {annotation}"
    )


def _type_name(cls: type) -> str:
    """Get a class's GraphQL type name; generic models are named after their arguments.

    Raises:
        SchemaError: If a generic model's argument isn't a class
    """
    metadata = getattr(cls, "__pydantic_generic_metadata__", None)
    if not metadata or metadata["origin"] is None:
        return cls.__name__

    # E.g. Page[User] is UserPage
    names = []
    for argument in metadata["args"]:
        if not isinstance(argument, type):
            raise SchemaError(f"can't name {cls.__name__}: {argument} isn't a class")
        names.append(_type_name(argument))
    return "".join(names) + metadata["origin"].__name__


def _annotated_properties(model: type[pydantic.BaseModel]) -> dict[str, property]:
    """Get a model's public properties that have a return annotation, by name.

    The annotations aren't resolved, so may reference classes that aren't defined yet.
    """
    properties = {}
    # Visit base classes first so a subclass's property replaces an inherited one
    for cls in reversed(model.__mro__):
        if not issubclass(cls, pydantic.BaseModel) or cls is pydantic.BaseModel:
            continue
        for name, value in vars(cls).items():
            if name.startswith("_") or not isinstance(value, property):
                continue
            if value.fget is None:
                continue
            # Unannotated properties are treated as internal and left out
            annotations = annotationlib.get_annotations(
                value.fget, format=annotationlib.Format.FORWARDREF
            )
            if "return" in annotations:
                properties[name] = value
    return properties


def _property_fields(model: type[pydantic.BaseModel]) -> dict[str, ModelField]:
    """Get a model's public properties that have a return annotation, as fields.

    Raises:
        SchemaError: If a property's return annotation can't be resolved
    """
    fields = {}
    for name, value in _annotated_properties(model).items():
        try:
            hints = typing.get_type_hints(value.fget, include_extras=True)
        except NameError as error:
            raise SchemaError(
                f"{model.__name__}.{name} has an annotation that can't be resolved: "
                f"{error}"
            ) from error
        fields[name] = ModelField(hints["return"], _description(value.__doc__))
    return fields


def model_fields(
    model: type[pydantic.BaseModel], *, input: bool
) -> dict[str, ModelField]:
    """Get the fields a model can expose in the schema, by Python name.

    Args:
        model: The model to describe
        input: Whether the model is used as an input, which leaves out properties

    Raises:
        SchemaError: If the model or a property has annotations that can't be resolved
    """
    # Models referencing classes defined after them are completed on first use
    if not model.__pydantic_complete__:
        try:
            model.model_rebuild()
        except pydantic.PydanticUndefinedAnnotation as error:
            raise SchemaError(
                f"{model.__name__} has an annotation that can't be resolved: {error}"
            ) from error

    # A field's own description wins over its docstring entry
    attributes = _documented_attributes(model)
    fields = {
        name: ModelField(
            info.annotation,
            info.description or attributes.get(name),
            info.is_required(),
        )
        for name, info in model.model_fields.items()
    }
    if not input:
        fields |= _property_fields(model)

    # A page is published as its items and the token to continue from
    if issubclass(model, Page):
        fields = {name: fields[name] for name in _PAGE_FIELDS}
    return fields


def graphql_names(
    names: Iterable[str], converter: NameConverter, owner: str
) -> dict[str, str]:
    """Convert Python names to GraphQL names, checking that none collide.

    Args:
        names: The Python names of a type's fields or a resolver's arguments
        converter: The router's name converter
        owner: What the names belong to, for the error message

    Returns:
        Each GraphQL name by its Python name

    Raises:
        SchemaError: If two names convert to the same GraphQL name
    """
    converted: dict[str, str] = {}
    for name in names:
        graphql_name = converter(name)
        if graphql_name in converted.values():
            raise SchemaError(f"{owner} has more than one field named {graphql_name!r}")
        converted[name] = graphql_name
    return converted


class PublishedTypes:
    """How a router publishes pydantic models: each one's fields and their names.

    Each router has its own, which builds its schema and converts its arguments and
    results, so a field hidden from one is hidden from all of them.

    Attributes:
        converter: Converts Python field, argument and resolver names to GraphQL names
        excluded: The Python names hidden from each model registered with `exclude`
        _fields: The fields of each model used so far, by whether it's an input
    """

    def __init__(self, converter: NameConverter) -> None:
        """Publish every field of every model, named with `converter`."""
        self.converter = converter
        self.excluded: dict[type[pydantic.BaseModel], frozenset[str]] = {}
        self._fields: dict[
            tuple[type[pydantic.BaseModel], bool], dict[str, PublishedField]
        ] = {}

    def _hidden(self, model: type[pydantic.BaseModel]) -> set[str]:
        """Get the Python names hidden from a model, by its settings and its bases'."""
        hidden: set[str] = set()
        for cls in model.__mro__:
            hidden |= self.excluded.get(cls, frozenset())
        return hidden

    def exclude(self, model: type[pydantic.BaseModel], names: Collection[str]) -> None:
        """Hide fields or properties of a model and its subclasses.

        Args:
            model: The model to hide them from
            names: The Python names of its fields or public annotated properties

        Raises:
            SchemaError: If `model` isn't a pydantic model or is already registered, or
                `names` is a string or names something the model doesn't publish
        """
        if not isinstance(model, type) or not issubclass(model, pydantic.BaseModel):
            raise SchemaError(f"only pydantic models can be registered, not {model!r}")
        # A string is a collection of its letters, so would fail confusingly
        if isinstance(names, str):
            raise SchemaError(
                f"exclude must be a collection of names, such as [{names!r}], not a "
                "string"
            )
        if model in self.excluded:
            raise SchemaError(f"{model.__name__} is already registered as a type")

        # Only names are read, as the model may reference classes not defined yet
        published = (
            _PAGE_FIELDS
            if issubclass(model, Page)
            else (*model.model_fields, *_annotated_properties(model))
        )
        unknown = [name for name in names if name not in published]
        if unknown:
            raise SchemaError(
                f"{model.__name__} publishes no field or property named "
                f"{', '.join(map(repr, unknown))}"
            )

        # Subclasses' fields change too, so drop them all
        self.excluded[model] = frozenset(names)
        self._fields.clear()

    def fields(
        self, model: type[pydantic.BaseModel], *, input: bool
    ) -> dict[str, PublishedField]:
        """Get the fields published for a model, by GraphQL name.

        Args:
            model: The model to describe
            input: Whether the model is used as an input, which leaves out properties

        Raises:
            SchemaError: If the model has annotations that can't be resolved, two fields
                convert to the same name, or `input` is set and a hidden field is
                required
        """
        if (model, input) in self._fields:
            return self._fields[model, input]

        exposed = model_fields(model, input=input)
        for name in sorted(self._hidden(model) & exposed.keys()):
            field = exposed.pop(name)
            # Clients could never create the model without the field
            if input and field.required:
                raise SchemaError(
                    f"{model.__name__}.{name} is required but excluded, so "
                    f"{model.__name__} can't be used as an input type"
                )

        names = graphql_names(exposed, self.converter, model.__name__)
        published = {
            names[name]: PublishedField(name, field.annotation, field.description)
            for name, field in exposed.items()
        }
        self._fields[model, input] = published
        return published


class _TypeMapper:
    """Maps annotations to GraphQL types, creating each named type only once.

    Attributes:
        _published: The fields the router publishes for each model
        _types: Each named type created, by its class and whether it's an input
        _entries: Each mapping's entry type created, by the mapping it's for, written
            with GraphQL types, e.g. `dict[ID!, User!]`
        _owners: What each GraphQL type name was created for: a class and input flag,
            or a mapping as in `_entries`
    """

    def __init__(self, published: PublishedTypes) -> None:
        """Create a mapper publishing models as `published` describes."""
        self._published = published
        self._types: dict[tuple[type, bool], _NamedType] = {}
        self._entries: dict[str, GraphQLObjectType] = {}
        self._owners: dict[str, tuple[type, bool] | str] = {}

    def _claim(self, name: str, owner: tuple[type, bool] | str) -> str:
        """Reserve a GraphQL type name for a class or a mapping.

        Raises:
            SchemaError: If another class or mapping already maps to the name
        """
        claimed = self._owners.setdefault(name, owner)
        if claimed != owner:
            first, second = (
                item if isinstance(item, str) else item[0].__qualname__
                for item in (owner, claimed)
            )
            raise SchemaError(
                f"{first} and {second} both map to the GraphQL type {name!r}"
            )
        return name

    def _enum_type(self, cls: type[enum.Enum]) -> GraphQLEnumType:
        """Create an enum type whose values are the enum's member names."""
        name = self._claim(cls.__name__, (cls, False))
        values = {member.name: GraphQLEnumValue(member) for member in cls}
        return GraphQLEnumType(name, values, description=_description(cls.__doc__))

    def _model_type(
        self, model: type[pydantic.BaseModel], input: bool
    ) -> GraphQLObjectType | GraphQLInputObjectType:
        """Create an object type, or an input type if `input`, for a model.

        Raises:
            SchemaError: If one of the model's fields has an unsupported type
        """
        name = _type_name(model) + ("Input" if input else "")
        self._claim(name, (model, input))
        description = _description(model.__doc__)

        # Cache the type before mapping its fields, so models can reference themselves
        fields: dict[str, Any] = {}
        if input:
            model_type = GraphQLInputObjectType(name, lambda: fields, description)
        else:
            model_type = GraphQLObjectType(
                name, lambda: fields, description=description
            )
        self._types[(model, input)] = model_type

        # Map each field, saying which field is at fault if one can't be
        for graphql_name, field in self._published.fields(model, input=input).items():
            try:
                field_type = self.graphql_type(field.annotation, input=input)
            except SchemaError as error:
                raise SchemaError(
                    f"{model.__name__}.{field.python_name}: {error}"
                ) from error
            if input:
                fields[graphql_name] = GraphQLInputField(
                    graphql.assert_input_type(field_type),
                    description=field.description,
                )
            else:
                fields[graphql_name] = GraphQLField(
                    graphql.assert_output_type(field_type),
                    description=field.description,
                )
        return model_type

    def _named_type(self, cls: Any, input: bool) -> _NamedType:
        """Get the scalar, enum or model type for an unwrapped annotation.

        Raises:
            SchemaError: If the annotation isn't a supported type
        """
        if cls in _SCALARS:
            return _SCALARS[cls]
        if not isinstance(cls, type):
            raise SchemaError(f"unsupported type: {cls}")

        # Enums are the same as inputs and outputs, so are only created once
        if issubclass(cls, enum.Enum):
            if (cls, False) not in self._types:
                self._types[(cls, False)] = self._enum_type(cls)
            return self._types[(cls, False)]

        if issubclass(cls, pydantic.BaseModel):
            if (cls, input) not in self._types:
                self._model_type(cls, input)
            return self._types[(cls, input)]

        raise SchemaError(f"unsupported type: {cls.__qualname__}")

    def _entry_type(self, entry: MappingEntry) -> GraphQLObjectType:
        """Get the type of a mapping's entries, shared by mappings of the same types.

        Raises:
            SchemaError: If the key's type isn't supported, or the name is taken, such
                as by a mapping of the same model with another type of key
        """
        key = graphql.assert_output_type(self.graphql_type(entry.key, input=False))
        value = graphql.assert_output_type(self.graphql_type(entry.value, input=False))
        mapping = f"dict[{key}, {value}]"
        if mapping in self._entries:
            return self._entries[mapping]

        model_name = graphql.get_named_type(value).name
        entry_type = GraphQLObjectType(
            self._claim(f"{model_name}Entry", mapping),
            {
                ENTRY_KEY: GraphQLField(key, description="The entry's key"),
                ENTRY_VALUE: GraphQLField(value, description="The entry's value"),
            },
            description=f"An entry of a mapping holding {model_name} values.",
        )
        self._entries[mapping] = entry_type
        return entry_type

    def graphql_type(
        self, annotation: Any, *, input: bool, optional: bool = False
    ) -> GraphQLType:
        """Map an annotation to a GraphQL type.

        Args:
            annotation: A field, argument or return type annotation
            input: Whether the type is used as an input, mapping models to input types
            optional: Make the type nullable even if the annotation doesn't accept None

        Raises:
            SchemaError: If the annotation, or a type within it, isn't supported
        """
        annotation, nullable, identifier = unwrap_annotation(annotation)
        origin = typing.get_origin(annotation)

        # Collections become lists, as do dicts of models; other generics are unsupported
        if origin in (list, set, frozenset):
            (item,) = typing.get_args(annotation)
            mapped: GraphQLNullableType = GraphQLList(
                self.graphql_type(item, input=input)
            )
        elif origin is dict:
            entry = mapping_entry(annotation, input=input)
            if entry is not None:
                mapped = GraphQLList(GraphQLNonNull(self._entry_type(entry)))
            else:
                mapped = _AWS_JSON
        elif origin is not None:
            raise SchemaError(f"unsupported type: {annotation}")
        elif identifier:
            # The package's identifier types are text, published as the ID scalar
            mapped = GraphQLID
        else:
            mapped = self._named_type(annotation, input)

        if nullable or optional:
            return mapped
        return GraphQLNonNull(mapped)


def _root_field(
    mapper: _TypeMapper,
    resolver: Resolver,
    published: PublishedTypes,
    default_auth: FieldAuth | None,
) -> GraphQLField:
    """Create the `Query` or `Mutation` field for a resolver.

    Args:
        mapper: Maps the resolver's annotations to GraphQL types
        resolver: The resolver the field is for
        published: Holds the converter of Python argument names to GraphQL names
        default_auth: The authorisation modes of resolvers without their own

    Raises:
        SchemaError: If an argument or the return type isn't supported
    """
    arguments = resolver.arguments
    names = graphql_names(arguments, published.converter, f"Resolver {resolver.name!r}")

    graphql_arguments = {}
    for python_name, argument in arguments.items():
        try:
            # An argument with a default can be left out, whatever its type
            argument_type = mapper.graphql_type(
                argument.annotation, input=True, optional=argument.has_default
            )
        except SchemaError as error:
            raise SchemaError(
                f"Resolver {resolver.name!r} argument {python_name!r}: {error}"
            ) from error
        graphql_arguments[names[python_name]] = GraphQLArgument(
            graphql.assert_input_type(argument_type),
            description=resolver.docstring.args.get(python_name),
        )

    try:
        return_type = mapper.graphql_type(resolver.return_annotation, input=False)
    except SchemaError as error:
        raise SchemaError(f"Resolver {resolver.name!r} return type: {error}") from error

    # Keep the field's authorisation modes on it, for printing its directives
    return GraphQLField(
        graphql.assert_output_type(return_type),
        args=graphql_arguments,
        description=resolver.description or resolver.docstring.summary,
        deprecation_reason=resolver.deprecation_reason,
        extensions={_AUTH: resolver.auth or default_auth},
    )


def build_schema(
    resolvers: Iterable[Resolver],
    published: PublishedTypes,
    default_auth: FieldAuth | None = None,
) -> GraphQLSchema:
    """Build the schema whose `Query` and `Mutation` fields are the given resolvers.

    Args:
        resolvers: The resolvers, each with its GraphQL name
        published: The router's name converter and the fields it publishes
        default_auth: The authorisation modes of resolvers without their own

    Raises:
        SchemaError: If there are no queries, two resolvers share a name, a type isn't
            supported, or the result isn't a valid GraphQL schema
    """
    mapper = _TypeMapper(published)

    # Collect each resolver's field under its root type
    roots: Mapping[Operation, dict[str, GraphQLField]] = {"Query": {}, "Mutation": {}}
    for resolver in resolvers:
        fields = roots[resolver.operation]
        if resolver.name in fields:
            raise SchemaError(
                f"More than one resolver is named {resolver.name!r} on {resolver.operation}"
            )
        fields[resolver.name] = _root_field(mapper, resolver, published, default_auth)

    # GraphQL, and so AppSync, requires a Query type with at least one field
    if not roots["Query"]:
        raise SchemaError("A schema must have at least one query")

    schema = GraphQLSchema(
        query=GraphQLObjectType("Query", roots["Query"]),
        mutation=GraphQLObjectType("Mutation", roots["Mutation"])
        if roots["Mutation"]
        else None,
    )

    # Catch what the mapping can't, such as a converter producing invalid names
    errors = graphql.validate_schema(schema)
    if errors:
        raise SchemaError("\n".join(error.message for error in errors))
    return schema


def _root_fields(schema: GraphQLSchema) -> Iterable[tuple[str, str, GraphQLField]]:
    """List the schema's `Query` and `Mutation` fields with their type's name."""
    for root in (schema.query_type, schema.mutation_type):
        if root is not None:
            for name, field in root.fields.items():
                yield root.name, name, field


def _field_directives(
    schema: GraphQLSchema, multi_auth: bool
) -> dict[tuple[str, str], list[AuthDirective]]:
    """Get the directives of each root field, by type name and field name.

    Raises:
        SchemaError: If `multi_auth` is set and a field has no authorisation modes, or
            a field uses a mode the API's authorisation can't express
    """
    directives = {}
    for type_name, name, field in _root_fields(schema):
        auth: FieldAuth | None = field.extensions.get(_AUTH)
        if auth is not None:
            directives[type_name, name] = auth.field_directives(multi_auth)
        # With several modes, a field without directives would fall back to the default
        elif multi_auth:
            raise SchemaError(
                f"{type_name}.{name} has no authorisation modes; give it auth= or set "
                "the router's default_auth"
            )
    return directives


def _type_directives(schema: GraphQLSchema) -> dict[str, set[str]]:
    """Get the directives each object type needs, from the root fields reaching it.

    A type reached by a field, directly, through nested types or in a list, needs the
    directive of every mode allowed to call that field.

    Returns:
        The directive names each object type needs, by type name
    """
    reached: dict[str, set[str]] = {}
    for _, _, field in _root_fields(schema):
        auth: FieldAuth | None = field.extensions.get(_AUTH)
        names = auth.type_directives if auth is not None else frozenset()
        pending = [graphql.get_named_type(field.type)]
        while pending:
            named = pending.pop()
            if isinstance(named, GraphQLObjectType):
                current = reached.setdefault(named.name, set())
                # Revisit a type only when it gains directives, so cycles end
                if not names <= current:
                    current |= names
                    pending.extend(
                        graphql.get_named_type(child.type)
                        for child in named.fields.values()
                    )
    return reached


def _directive_nodes(directives: Iterable[AuthDirective]) -> tuple[DirectiveNode, ...]:
    """Create the AST nodes printing the directives."""
    nodes = []
    for directive in directives:
        arguments: tuple[ArgumentNode, ...] = ()
        if directive.groups is not None:
            groups = tuple(StringValueNode(value=group) for group in directive.groups)
            arguments = (
                ArgumentNode(
                    name=NameNode(value="cognito_groups"),
                    value=ListValueNode(values=groups),
                ),
            )
        nodes.append(
            DirectiveNode(name=NameNode(value=directive.name), arguments=arguments)
        )
    return tuple(nodes)


def _with_directives(
    definition: ObjectTypeDefinitionNode,
    field_directives: Mapping[tuple[str, str], list[AuthDirective]],
    type_directives: Mapping[str, set[str]],
) -> ObjectTypeDefinitionNode:
    """Copy an object type's definition, adding its directives and its fields'."""
    type_name = definition.name.value
    fields = []
    for field in definition.fields or ():
        added = field_directives.get((type_name, field.name.value), [])
        fields.append(
            dataclasses.replace(
                field,
                directives=(*(field.directives or ()), *_directive_nodes(added)),
            )
        )
    # Sorted, so a type's directives are printed in the same order every time
    names = sorted(type_directives.get(type_name, ()))
    own = _directive_nodes(AuthDirective(name) for name in names)
    return dataclasses.replace(
        definition,
        fields=tuple(fields),
        directives=(*(definition.directives or ()), *own),
    )


def print_sdl(schema: GraphQLSchema, multi_auth: bool | None = None) -> str:
    """Print a schema as SDL that AppSync accepts, leaving out AppSync's own scalars.

    Args:
        schema: The schema to print
        multi_auth: Whether the API has several authorisation modes, which prints every
            mode's directive on root fields and the types they reach; False prints only
            `@aws_auth` for fields limited to groups, and None prints no directives

    Raises:
        SchemaError: If a field's authorisation modes can't be printed for the API
    """
    field_directives = (
        _field_directives(schema, multi_auth) if multi_auth is not None else {}
    )
    type_directives = _type_directives(schema) if multi_auth else {}

    # Edit the printed schema's syntax tree, as graphql-core doesn't print directives
    document = graphql.parse(graphql.print_schema(schema), no_location=True)
    definitions = []
    for definition in document.definitions:
        # AppSync defines its own scalars and rejects schemas that declare them
        if (
            isinstance(definition, ScalarTypeDefinitionNode)
            and definition.name.value in _AWS_SCALAR_NAMES
        ):
            continue
        if isinstance(definition, ObjectTypeDefinitionNode):
            definition = _with_directives(definition, field_directives, type_directives)
        definitions.append(definition)
    return graphql.print_ast(
        dataclasses.replace(document, definitions=tuple(definitions))
    )
