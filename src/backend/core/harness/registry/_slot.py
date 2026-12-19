"""Compact singleton slot and bundle helpers for optional host registries."""

from __future__ import annotations

from typing import Any, Callable, Type

_MISSING = object()


class SingleSlot:
    """Mutable singleton holding one named optional provider/callable attribute."""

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
        def _get() -> SingleSlot:
            return self

        _get.cache_clear = lambda: setattr(self, self._attr, None)  # type: ignore[attr-defined]
        return _get

    def get(self) -> Any:
        return getattr(self, self._attr)

    def register(self, value: Any) -> None:
        setattr(self, self._attr, value)

    def require(
        self,
        message: str | None = None,
        error_type: Type[BaseException] | None = None,
    ) -> Any:
        value = getattr(self, self._attr)
        if value is None:
            raise (error_type or self._error_type)(message or self._error)
        return value

    def call_fn(
        self,
        message: str | None = None,
        *,
        error_type: Type[BaseException] | None = None,
        default: Any = _MISSING,
        is_async: bool = False,
    ) -> Callable[..., Any]:
        if is_async:
            async def _acall(*args: Any, **kwargs: Any) -> Any:
                fn = getattr(self, self._attr)
                if fn is None:
                    if default is not _MISSING:
                        return default
                    raise (error_type or self._error_type)(message or self._error)
                return await fn(*args, **kwargs)

            return _acall

        def _call(*args: Any, **kwargs: Any) -> Any:
            fn = getattr(self, self._attr)
            if fn is None:
                if default is not _MISSING:
                    return default
                raise (error_type or self._error_type)(message or self._error)
            return fn(*args, **kwargs)

        return _call

    def forward(
        self,
        method: str,
        *,
        default: Any = _MISSING,
        default_factory: Callable[[], Any] | None = None,
        error: str | None = None,
        error_type: Type[BaseException] | None = None,
        is_async: bool = False,
        bool_result: bool = False,
        passthrough_first: bool = False,
    ) -> Callable[..., Any]:
        def _fallback(args: tuple[Any, ...]) -> Any:
            if passthrough_first:
                return args[0] if args else None
            if default_factory is not None:
                return default_factory()
            if default is not _MISSING:
                return default
            if bool_result:
                return False
            raise (error_type or self._error_type)(error or self._error)

        if is_async:
            async def _afwd(*args: Any, **kwargs: Any) -> Any:
                obj = getattr(self, self._attr)
                if obj is None:
                    return _fallback(args)
                result = await getattr(obj, method)(*args, **kwargs)
                return bool(result) if bool_result else result

            return _afwd

        def _fwd(*args: Any, **kwargs: Any) -> Any:
            obj = getattr(self, self._attr)
            if obj is None:
                return _fallback(args)
            result = getattr(obj, method)(*args, **kwargs)
            return bool(result) if bool_result else result

        return _fwd


class BundleSlot:
    """Mutable singleton holding multiple named optional callables/providers."""

    def __init__(self, *fields: str) -> None:
        self._fields = fields
        for name in fields:
            setattr(self, name, None)

    def accessor(self) -> Callable[[], "BundleSlot"]:
        def _get() -> BundleSlot:
            return self

        def _clear() -> None:
            for name in self._fields:
                setattr(self, name, None)

        _get.cache_clear = _clear  # type: ignore[attr-defined]
        return _get

    def set_fields(self, **values: Any) -> None:
        for name, value in values.items():
            setattr(self, name, value)

    def require(
        self,
        field: str,
        message: str,
        error_type: Type[BaseException] = RuntimeError,
    ) -> Any:
        value = getattr(self, field)
        if value is None:
            raise error_type(message)
        return value

    def call_field(
        self,
        field: str,
        message: str | None = None,
        *,
        default: Any = _MISSING,
        default_factory: Callable[[], Any] | None = None,
        is_async: bool = False,
        bool_result: bool = False,
    ) -> Callable[..., Any]:
        def _fallback() -> Any:
            if default_factory is not None:
                return default_factory()
            if default is not _MISSING:
                return default
            if bool_result:
                return False
            raise RuntimeError(message or f"{field} is not registered")

        if is_async:
            async def _acall(*args: Any, **kwargs: Any) -> Any:
                fn = getattr(self, field)
                if fn is None:
                    return _fallback()
                res = await fn(*args, **kwargs)
                return bool(res) if bool_result else res

            return _acall

        def _call(*args: Any, **kwargs: Any) -> Any:
            fn = getattr(self, field)
            if fn is None:
                return _fallback()
            res = fn(*args, **kwargs)
            return bool(res) if bool_result else res

        return _call

    def forward_method(
        self,
        field: str,
        method: str,
        message: str,
        error_type: Type[BaseException] = RuntimeError,
    ) -> Callable[..., Any]:
        def _fwd(*args: Any, **kwargs: Any) -> Any:
            return getattr(self.require(field, message, error_type), method)(*args, **kwargs)

        return _fwd


class CollectionState:
    """Mutable singleton holding collection fields initialized via factories."""

    def __init__(self, **factories: Callable[[], Any]) -> None:
        self._factories = factories
        for name, factory in factories.items():
            setattr(self, name, factory())

    def accessor(self) -> Callable[[], "CollectionState"]:
        def _get() -> CollectionState:
            return self

        def _clear() -> None:
            for name, factory in self._factories.items():
                setattr(self, name, factory())

        _get.cache_clear = _clear  # type: ignore[attr-defined]
        return _get
