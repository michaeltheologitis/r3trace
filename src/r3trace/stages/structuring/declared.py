"""Schema code read, not run: the classes :func:`r3trace.stages.structuring.parsing.
check_schema` builds from a proposed schema while ``settings.RUN_MODEL_CODE`` is off,
as the app's public mode has it.

The code is parsed with :mod:`ast` and never executed. Of its syntax tree only a
declarative subset is read, and its classes are built with
:func:`pydantic.create_model` and the Enum functional API. Every name resolves in a
namespace fixed here, the types a schema uses, ``BaseModel``, ``Field`` and the Enum
bases, or to a class declared above it in the same source; nothing is looked up as an
attribute but ``Enum.MEMBER``, a member that source declares, and only ``Field(...)``
is called, with the keywords listed here and constant arguments. Anything else is
refused, saying how to write it instead.
"""

from __future__ import annotations

import ast
import builtins
import datetime
import decimal
import enum
import functools
import math
import operator
import types
import typing
from collections.abc import Callable, Sequence
from typing import Any

import pydantic
from pydantic import BaseModel

# How long a schema may be, how many classes it declares, how deep its types and
# values nest, and how many items a Literal or a container holds: a schema needs few,
# and each bounds what reading and building one costs.
MAX_SOURCE_CHARS = 50_000
MAX_CLASSES = 50
MAX_DEPTH = 8
MAX_ITEMS = 100
MAX_CONSTANT_CHARS = 1_000
# The integers a constant may be: what a request's JSON takes.
_INT64 = range(-(2**63), 2**63)

_TYPES: dict[str, Any] = {
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "Any": Any,
    "date": datetime.date,
    "datetime": datetime.datetime,
    "time": datetime.time,
    "timedelta": datetime.timedelta,
    "Decimal": decimal.Decimal,
}
_CONTAINERS: dict[str, type] = {
    "list": list,
    "List": list,
    "set": set,
    "Set": set,
    "frozenset": frozenset,
    "FrozenSet": frozenset,
    "tuple": tuple,
    "Tuple": tuple,
    "dict": dict,
    "Dict": dict,
}
_FORMS: dict[str, Any] = {
    "Optional": typing.Optional,
    "Union": typing.Union,
    "Literal": typing.Literal,
}
# A class's bases, by name, that make it an Enum, and how to make it.
_ENUM_BASES: dict[tuple[str, ...], Callable[..., Any]] = {
    ("Enum",): enum.Enum,
    ("str", "Enum"): functools.partial(enum.Enum, type=str),
    ("int", "Enum"): functools.partial(enum.Enum, type=int),
    ("StrEnum",): enum.StrEnum,
    ("IntEnum",): enum.IntEnum,
}
_IMPORTABLE: dict[str, frozenset[str]] = {
    "pydantic": frozenset({"BaseModel", "Field"}),
    "typing": frozenset(
        {"Any", "Optional", "Union", "Literal", "List", "Dict", "Set", "FrozenSet"}
        | {"Tuple"}
    ),
    "datetime": frozenset({"date", "datetime", "time", "timedelta"}),
    "decimal": frozenset({"Decimal"}),
    "enum": frozenset({"Enum", "StrEnum", "IntEnum"}),
}
FIELD_KEYWORDS = frozenset(
    {"default", "default_factory", "description", "title", "examples", "alias"}
    | {"ge", "gt", "le", "lt", "multiple_of", "min_length", "max_length", "pattern"}
)
# Field's keywords that apply only to numbers, or to text: pydantic takes them on any
# field, and fails on any other only as it validates a reply.
_NUMBER_KEYWORDS = frozenset({"ge", "gt", "le", "lt", "multiple_of"})
_NUMBERS = (int, float, decimal.Decimal)
_FACTORIES: dict[str, type] = {"list": list, "dict": dict, "set": set}
# The names a class may not take: the schema uses them.
_TAKEN = frozenset(
    {*_TYPES, *_CONTAINERS, *_FORMS, "Annotated", "BaseModel", "Field"}
    | {"Enum", "StrEnum", "IntEnum", *dir(builtins)}
)
# The names a field may not take: pydantic reads a model's Config as its config, and
# the rest are BaseModel's own.
_NOT_FIELD_NAMES = frozenset({"Config", *dir(BaseModel)})

# Each refusal says how to write the schema instead.
NOT_PARSED = "it doesn't parse: send only the Python source of its classes"
TOO_BIG = f"a schema is at most {MAX_SOURCE_CHARS:,} characters"
TOO_MANY_CLASSES = f"a schema declares at most {MAX_CLASSES} classes"
ONLY_DECLARATIONS = (
    "write only imports, classes, their fields and enum members, and docstrings"
)
NO_MODULE_ASSIGNMENTS = (
    "no module-level assignments: write each Literal[...] or other type in the field "
    "that uses it"
)
IMPORTS = (
    "import only, under their own names, BaseModel and Field from pydantic; Any, "
    "Optional, Union, Literal, List, Dict, Set, FrozenSet and Tuple from typing; date, "
    "datetime, time and timedelta from datetime; Decimal from decimal; and Enum, "
    "StrEnum and IntEnum from enum, each with from <module> import <name>"
)
CLASS_FORM = "a class takes no keywords or decorators"
CLASS_NAME = (
    "give each class a new name, not one the schema uses or a class above it has, "
    "nor one starting with _"
)
CLASS_BASE = (
    "a class's base is BaseModel, Enum, StrEnum, IntEnum, str and Enum, int and Enum, "
    "or a model declared above it whose own base is BaseModel"
)
NESTED_CLASS = "declare each class at the top level, above the classes that use it"
METHOD = (
    "methods don't run here: express each rule as a field's type or a Field(...) "
    "argument, for example Field(ge=0) or Literal[...]"
)
FIELD_FORM = "write each field as name: type, or name: type = default"
FIELD_NAME = (
    "a field's name may not start with _ or model_, nor be Config or a name BaseModel "
    "has, such as json, dict, copy or schema"
)
MEMBER_FORM = "write each enum member as NAME = constant"
MEMBER_NAME = "an enum member's name may not start with _"
QUOTED = (
    "write types without quotes, declaring each class above the classes that use it"
)
ANNOTATED = "put constraints in Field(...), not Annotated[...]"
UNKNOWN_TYPE = (
    "isn't a type a schema may use: use str, int, float, bool, date, datetime, "
    "Decimal, Any, list[...], dict[...], Optional[...], Literal[...] or a class "
    "declared above"
)
NOT_GENERIC = "takes no [...]"
MODELS_UNIONED = (
    "a union holds at most one model, besides None and other types: declare one model "
    "whose fields cover each alternative, made optional"
)
DOTTED = (
    "write types and values by name, without a module or class before them, but for "
    "an enum member declared above, as Enum.MEMBER"
)
ONLY_FIELD = "the only call a schema makes is Field(...)"
FIELD_ARGUMENTS = (
    "Field takes at most one default before its keywords, and of keywords only "
    + ", ".join(sorted(FIELD_KEYWORDS))
)
FACTORY = "a default_factory is list, dict or set"
NUMBERS_ONLY = (
    "Field's ge, gt, le, lt and multiple_of apply only to an int, float or Decimal "
    "field, or an Optional one"
)
TEXT_ONLY = "Field's pattern applies only to a str field, or an Optional one"
CONSTANT = "a constant is text, a finite number within 64 bits, True, False or None"
NOT_BUILT = "pydantic can't build it"
TOO_DEEP = f"types and values nest at most {MAX_DEPTH} deep"
TOO_MANY = f"a Literal, a union or a container holds at most {MAX_ITEMS} items"
TOO_LONG = f"a string is at most {MAX_CONSTANT_CHARS:,} characters"


class Undeclarable(ValueError):
    """Schema code that holds more than declarations, saying what to change, and at
    which line, if a class's statement says it."""

    def __init__(self, message: str, line: int | None = None) -> None:
        super().__init__(message)
        self.line = line


def declared_classes(schema_code: str) -> dict[str, Any]:
    """The classes ``schema_code`` declares, by name, built without running any of it.

    Raises:
        Undeclarable: for code that doesn't parse, or each statement that holds more
            than declarations, as ``line <n>: <how to write it>``.
    """
    if len(schema_code) > MAX_SOURCE_CHARS:
        raise Undeclarable(TOO_BIG)
    try:
        tree = ast.parse(schema_code)
    # The parser says MemoryError, RecursionError or ValueError of some code it can't.
    except (SyntaxError, MemoryError, RecursionError, ValueError) as error:
        raise Undeclarable(f"{NOT_PARSED} ({type(error).__name__})") from None
    if sum(isinstance(node, ast.ClassDef) for node in tree.body) > MAX_CLASSES:
        raise Undeclarable(TOO_MANY_CLASSES)
    built: dict[str, Any] = {}
    problems: list[str] = []
    for node in tree.body:
        try:
            _declare(node, built)
        except Exception as problem:  # noqa: BLE001 — refused below, saying what it was
            line = getattr(problem, "line", None) or node.lineno
            problems.append(f"line {line}: {_said_of(problem)}")
    if problems:
        raise Undeclarable("; ".join(problems))
    return built


def _said_of(problem: Exception) -> str:
    """What a refusal says of ``problem``: an :class:`Undeclarable`'s own words, or,
    for what pydantic, typing or Enum raised building a class, its class and message,
    on one line."""
    if isinstance(problem, Undeclarable):
        return str(problem)
    said = " ".join(str(problem).split())[:MAX_CONSTANT_CHARS]
    return f"{NOT_BUILT}: {type(problem).__name__}: {said}"


def _declare(node: ast.stmt, built: dict[str, Any]) -> None:
    """Add the class ``node`` declares, if any, to ``built``; refused for a statement
    but an allowed import, a docstring or a class."""
    match node:
        case ast.ImportFrom(module=str(module), names=aliases, level=0) if all(
            _importable(module, alias) for alias in aliases
        ):
            pass
        case ast.ClassDef(name=name):
            built[name] = _class(node, built)
        case ast.Import() | ast.ImportFrom():
            raise Undeclarable(IMPORTS)
        case ast.Assign() | ast.AnnAssign() | ast.AugAssign():
            raise Undeclarable(NO_MODULE_ASSIGNMENTS)
        case _ if not _said(node):
            raise Undeclarable(ONLY_DECLARATIONS)


def _importable(module: str, alias: ast.alias) -> bool:
    return not alias.asname and alias.name in _IMPORTABLE.get(module, frozenset())


def _said(node: ast.stmt) -> bool:
    """Whether ``node`` is a docstring or ``pass``, which declare nothing."""
    match node:
        case ast.Expr(value=ast.Constant(value=str())) | ast.Pass():
            return True
    return False


def _class(node: ast.ClassDef, built: dict[str, Any]) -> Any:
    if node.keywords or node.decorator_list:
        raise Undeclarable(CLASS_FORM)
    if node.name in _TAKEN or node.name in built or node.name.startswith("_"):
        raise Undeclarable(CLASS_NAME)
    bases = tuple(base.id if isinstance(base, ast.Name) else "" for base in node.bases)
    docstring = ast.get_docstring(node, clean=False)
    body = [statement for statement in node.body if not _said(statement)]
    if bases in _ENUM_BASES:
        return _enum(node.name, _ENUM_BASES[bases], body, docstring, built)
    match bases:
        case ("BaseModel",):
            base = BaseModel
        case (name,) if _is_model(built.get(name)) and _is_first(built[name]):
            base = built[name]
        case _:
            raise Undeclarable(CLASS_BASE)
    fields: dict[str, Any] = dict(
        _at_its_line(functools.partial(_field, built=built), line) for line in body
    )
    return pydantic.create_model(node.name, __base__=base, __doc__=docstring, **fields)


def _is_model(declared: Any) -> bool:
    return isinstance(declared, type) and issubclass(declared, BaseModel)


def _is_first(model: type) -> bool:
    """Whether ``model`` is based on BaseModel itself: a model's base may be no deeper,
    as each level costs more to build."""
    return model.__bases__ == (BaseModel,)


def _enum(
    name: str,
    make: Callable[..., Any],
    body: list[ast.stmt],
    docstring: str | None,
    built: dict[str, Any],
) -> Any:
    declared = make(name, [_at_its_line(_member, line) for line in body])
    if docstring is not None:
        declared.__doc__ = docstring
    return declared


def _at_its_line(
    read: Callable[[ast.stmt], tuple[str, Any]], node: ast.stmt
) -> tuple[str, Any]:
    """``read(node)``, a class's statement; refused at that statement's line."""
    try:
        return read(node)
    except Exception as problem:  # noqa: BLE001 — refused, saying what it was
        raise Undeclarable(_said_of(problem), node.lineno) from None


def _member(node: ast.stmt) -> tuple[str, Any]:
    """An enum member, as the Enum functional API takes it: its name and its value.
    Members never become names, so any name will do but a private one."""
    match node:
        case ast.Assign(targets=[ast.Name(id=name)]) if name.startswith("_"):
            raise Undeclarable(MEMBER_NAME)
        case ast.Assign(targets=[ast.Name(id=name)], value=value):
            return name, _constant(value)
        case ast.FunctionDef() | ast.AsyncFunctionDef():
            raise Undeclarable(METHOD)
    raise Undeclarable(MEMBER_FORM)


def _field(node: ast.stmt, built: dict[str, Any]) -> tuple[str, tuple[Any, Any]]:
    """A model's field, as :func:`pydantic.create_model` takes it: its name, and its
    type with its default or ``Field``."""
    match node:
        case ast.AnnAssign(target=ast.Name(id=name)) if not _field_name(name):
            raise Undeclarable(FIELD_NAME)
        case ast.AnnAssign(
            target=ast.Name(id=name), annotation=annotation, value=value
        ):
            declared = _type(annotation, built, 0)
            return name, (declared, _default(value, built, _bare(declared)))
        case ast.FunctionDef() | ast.AsyncFunctionDef():
            raise Undeclarable(METHOD)
        case ast.ClassDef():
            raise Undeclarable(NESTED_CLASS)
    raise Undeclarable(FIELD_FORM)


def _bare(declared: Any) -> Any:
    """``declared``, or the one type it makes optional."""
    others = [arg for arg in typing.get_args(declared) if arg is not type(None)]
    union = typing.get_origin(declared) in (typing.Union, types.UnionType)
    return others[0] if union and len(others) == 1 else declared


def _field_name(name: str) -> bool:
    return not name.startswith(("_", "model_")) and name not in _NOT_FIELD_NAMES


def _type(node: ast.expr, built: dict[str, Any], depth: int) -> Any:
    if depth > MAX_DEPTH:
        raise Undeclarable(TOO_DEEP)
    match node:
        case ast.Constant(value=None):
            return None
        case ast.Constant(value=builtins.Ellipsis):
            return ...
        case ast.Constant(value=str()):
            raise Undeclarable(QUOTED)
        case ast.Name(id=name):
            return _named_type(name, built)
        case ast.BinOp(op=ast.BitOr()):
            parts = _few_models(
                [_type(part, built, depth + 1) for part in _union(node)]
            )
            return functools.reduce(operator.or_, parts)
        case ast.Subscript(value=ast.Name(id=name), slice=inside):
            return _subscripted(name, inside, built, depth)
        case ast.Attribute() | ast.Subscript():
            raise Undeclarable(DOTTED)
    raise Undeclarable(f"that {UNKNOWN_TYPE}")


def _union(node: ast.BinOp) -> list[ast.expr]:
    """The types ``a | b | ...`` joins, in order: read in a loop, as a long one nests
    deep."""
    parts: list[ast.expr] = []
    left: ast.expr = node
    while isinstance(left, ast.BinOp) and isinstance(left.op, ast.BitOr):
        parts.insert(0, left.right)
        left = left.left
    return _few([left, *parts])


def _few_models(alternatives: Sequence[Any]) -> Sequence[Any]:
    """``alternatives``, a union's types; refused if more than one is or holds a model:
    pydantic would try a reply against each, at every level they nest."""
    if sum(_holds_model(alternative) for alternative in alternatives) > 1:
        raise Undeclarable(MODELS_UNIONED)
    return alternatives


def _holds_model(declared: Any) -> bool:
    return _is_model(declared) or any(map(_holds_model, typing.get_args(declared)))


def _named_type(name: str, built: dict[str, Any]) -> Any:
    for known in (_TYPES, _CONTAINERS, built):
        if name in known:
            return known[name]
    raise Undeclarable(f"{name} {UNKNOWN_TYPE}")


def _subscripted(name: str, inside: ast.expr, built: dict[str, Any], depth: int) -> Any:
    """The type ``name[inside]``."""
    parts = _few(inside.elts if isinstance(inside, ast.Tuple) else [inside])
    if name == "Literal":
        return _FORMS["Literal"][tuple(_constant(part) for part in parts)]
    if name == "Annotated":
        raise Undeclarable(ANNOTATED)
    args = tuple(_type(part, built, depth + 1) for part in parts)
    if name in _FORMS:
        return _FORMS[name][args[0] if len(args) == 1 else tuple(_few_models(args))]
    if name in _CONTAINERS:
        return types.GenericAlias(_CONTAINERS[name], args)
    raise Undeclarable(f"{name} {NOT_GENERIC}")


def _default(node: ast.expr | None, built: dict[str, Any], bare: Any) -> Any:
    """A field's default, or its ``Field``; ``...``, required, if it has none. ``bare``
    is the field's type, or the one it makes optional."""
    match node:
        case None:
            return ...
        case ast.Call(func=ast.Name(id="Field"), args=args, keywords=keywords):
            return _field_info(args, keywords, built, bare)
        case ast.Call():
            raise Undeclarable(ONLY_FIELD)
    return _value(node, built, 0)


def _field_info(
    args: list[ast.expr], keywords: list[ast.keyword], built: dict[str, Any], bare: Any
) -> Any:
    given = {str(keyword.arg): keyword.value for keyword in keywords}
    twice = args and "default" in given
    if len(args) > 1 or twice or not given.keys() <= FIELD_KEYWORDS:
        raise Undeclarable(FIELD_ARGUMENTS)
    if given.keys() & _NUMBER_KEYWORDS and bare not in _NUMBERS:
        raise Undeclarable(NUMBERS_ONLY)
    if "pattern" in given and bare is not str:
        raise Undeclarable(TEXT_ONLY)
    if args:
        given["default"] = args[0]
    factory = given.pop("default_factory", None)
    arguments = {name: _value(node, built, 0) for name, node in given.items()}
    if factory is not None:
        arguments["default_factory"] = _factory(factory)
    return pydantic.Field(**arguments)


def _factory(node: ast.expr) -> type:
    match node:
        case ast.Name(id=name) if name in _FACTORIES:
            return _FACTORIES[name]
    raise Undeclarable(FACTORY)


def _value(node: ast.expr, built: dict[str, Any], depth: int) -> Any:
    """A constant, a container of them, or an enum member declared above."""
    if depth > MAX_DEPTH:
        raise Undeclarable(TOO_DEEP)
    match node:
        case ast.Constant(value=builtins.Ellipsis):
            return ...
        case ast.Attribute(value=ast.Name(id=owner), attr=member):
            return _enum_member(owner, member, built)
        case ast.List(elts=items):
            return [_value(item, built, depth + 1) for item in _few(items)]
        case ast.Tuple(elts=items):
            return tuple(_value(item, built, depth + 1) for item in _few(items))
        case ast.Set(elts=items):
            return {_value(item, built, depth + 1) for item in _few(items)}
        case ast.Dict(keys=keys, values=values) if all(keys):
            pairs = _few(list(zip(keys, values, strict=True)))
            return {
                _value(key, built, depth + 1): _value(value, built, depth + 1)
                for key, value in pairs
            }
    return _constant(node)


def _enum_member(owner: str, member: str, built: dict[str, Any]) -> Any:
    declared = built.get(owner)
    if isinstance(declared, enum.EnumMeta) and member in declared.__members__:
        return declared.__members__[member]
    raise Undeclarable(DOTTED)


def _constant(node: ast.expr) -> Any:
    match node:
        case ast.Constant(value=str(text)) if len(text) > MAX_CONSTANT_CHARS:
            raise Undeclarable(TOO_LONG)
        case ast.Constant(value=(None | bool() | str()) as value):
            return value
        case ast.Constant(value=(int() | float()) as number):
            return _number(number)
        case ast.UnaryOp(
            op=ast.USub(), operand=ast.Constant(value=(int() | float()) as number)
        ):
            return _number(-number)
    raise Undeclarable(CONSTANT)


def _number(number: float) -> float:
    """``number``; refused unless finite and, an integer, within 64 bits."""
    if number in _INT64 if isinstance(number, int) else math.isfinite(number):
        return number
    raise Undeclarable(CONSTANT)


def _few(items: Sequence[Any]) -> list[Any]:
    if len(items) > MAX_ITEMS:
        raise Undeclarable(TOO_MANY)
    return list(items)
