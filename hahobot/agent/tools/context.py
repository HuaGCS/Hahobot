"""Scope task-local tool bindings to a turn or a nested command."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any, TypeVar

_T = TypeVar("_T")
# A spawned task inherits its originating chat. Nested direct calls rebind this inside
# tool_context_scope so a private call cannot change its parent group's permissions.
group_memory_session: ContextVar[str | None] = ContextVar("group_memory_session", default=None)
_bindings: ContextVar[dict[ContextVar[Any], Token[Any]] | None] = ContextVar(
    "tool_binding_tokens", default=None
)


def bind_tool_context(variable: ContextVar[_T], value: _T) -> None:
    """Remember the pre-scope value even when hooks rebind a tool repeatedly."""
    token = variable.set(value)
    bindings = _bindings.get()
    if bindings is not None and variable not in bindings:
        # Child tasks inherit these bindings but must never add tokens to a parent's map.
        _bindings.set({**bindings, variable: token})


@contextmanager
def tool_context_scope() -> Iterator[None]:
    scope = _bindings.set({})
    try:
        yield
    finally:
        for var, token in (_bindings.get() or {}).items():
            var.reset(token)
        _bindings.reset(scope)
