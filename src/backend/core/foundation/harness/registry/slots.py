"""Where the application registers what a lower package calls.

A slot is empty until startup fills it. The callables a slot hands out look the registration up on
every call, so modules can import them before anything is registered. ``accessor()`` gives the slot
itself, for tests that replace a registration.
"""

from __future__ import annotations

from typing import Any, Callable, Optional, Type

_MISSING = object()


def _dispatcher(
    target: Callable[[], Optional[Callable[..., Any]]],
    fallback: Callable[[tuple[Any, ...]], Any],
    *,
    is_async: bool,
    bool_result: bool,
) -> Callable[..., Any]:
    """A callable that runs ``target()``, or ``fallback(args)`` while nothing is registered."""
    if is_async:

        async def _acall(*args: Any, **kwargs: Any) -> Any:
            fn = target()
            if fn is None:
                return fallback(args)
            result = await fn(*args, **kwargs)
            return bool(result) if bool_result else result

        return _acall

    def _call(*args: Any, **kwargs: Any) -> Any:
        fn = target()
        if fn is None:
            return fallback(args)
        result = fn(*args, **kwargs)
        return bool(result) if bool_result else result

    return _call


class SingleSlot:
    """One provider or callable, held in the attribute named ``attr``."""

    def __init__(
        self,
        attr: str = "provider",
        *,
        error: str = "Service is not registered",
        error_type: Type[BaseException] = RuntimeError,
    ) -> None:
        self._attr = attr
        self._error = error
        self._error_type = error_type
        setattr(self, attr, None)

    def accessor(self) -> Callable[[], "SingleSlot"]:
        return lambda: self

    def get(self) -> Any:
        return getattr(self, self._attr)

    def register(self, value: Any) -> None:
        setattr(self, self._attr, value)

    def require(self) -> Any:
        value = self.get()
        if value is None:
            raise self._error_type(self._error)
        return value

    def call_fn(self, *, default: Any = _MISSING) -> Callable[..., Any]:
        """Call the registered callable itself."""

        def _fallback(args: tuple[Any, ...]) -> Any:
            return self.require() if default is _MISSING else default

        return _dispatcher(self.get, _fallback, is_async=False, bool_result=False)

    def forward(
        self,
        method: str,
        *,
        default: Any = _MISSING,
        default_factory: Callable[[], Any] | None = None,
        is_async: bool = False,
        bool_result: bool = False,
        passthrough_first: bool = False,
    ) -> Callable[..., Any]:
        """Call ``method`` of the registered provider; without one, the first given default applies."""

        def _target() -> Optional[Callable[..., Any]]:
            provider = self.get()
            return None if provider is None else getattr(provider, method)

        def _fallback(args: tuple[Any, ...]) -> Any:
            if passthrough_first:
                return args[0] if args else None
            if default_factory is not None:
                return default_factory()
            if default is not _MISSING:
                return default
            return False if bool_result else self.require()

        return _dispatcher(_target, _fallback, is_async=is_async, bool_result=bool_result)


class BundleSlot:
    """Several callables or providers that one owner registers together."""

    def __init__(self, *fields: str) -> None:
        for name in fields:
            setattr(self, name, None)

    def accessor(self) -> Callable[[], "BundleSlot"]:
        return lambda: self

    def set_fields(self, **values: Any) -> None:
        for name, value in values.items():
            setattr(self, name, value)

    def require(self, field: str, message: str) -> Any:
        value = getattr(self, field)
        if value is None:
            raise RuntimeError(message)
        return value

    def call_field(
        self,
        field: str,
        message: str | None = None,
        *,
        default_factory: Callable[[], Any] | None = None,
        is_async: bool = False,
        bool_result: bool = False,
    ) -> Callable[..., Any]:
        """Call the callable registered in ``field``."""

        def _fallback(args: tuple[Any, ...]) -> Any:
            if default_factory is not None:
                return default_factory()
            if bool_result:
                return False
            return self.require(field, message or f"{field} is not registered")

        return _dispatcher(
            lambda: getattr(self, field), _fallback, is_async=is_async, bool_result=bool_result
        )

    def forward_method(self, field: str, method: str, message: str) -> Callable[..., Any]:
        """Call ``method`` of the provider registered in ``field``."""

        def _fwd(*args: Any, **kwargs: Any) -> Any:
            return getattr(self.require(field, message), method)(*args, **kwargs)

        return _fwd


class CollectionState:
    """Named collections that modules add to; each starts as ``factory()``."""

    def __init__(self, **factories: Callable[[], Any]) -> None:
        for name, factory in factories.items():
            setattr(self, name, factory())

    def accessor(self) -> Callable[[], "CollectionState"]:
        return lambda: self
