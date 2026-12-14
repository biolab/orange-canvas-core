import pickle
import importlib
from types import FunctionType
from typing import IO, Collection, TypeVar

T = TypeVar("T", bound=type | FunctionType)


class UnsafeUnpicklingError(pickle.UnpicklingError):
    """Raised when an unpickling attempt uses a disallowed class.

    Attributes
    ----------
    name : str
        The fully-qualified name of the disallowed class (``module:ClassName``).
    """

    name: str

    def __init__(self, name: str):
        super().__init__(f"'{name}' not allowed for unpickling")
        self.name = name


class RestrictedUnpickler(pickle.Unpickler):
    """A :class:`pickle.Unpickler` subclass that restricts unpickling to a whitelist.

    This class prevents arbitrary code execution during unpickling by only
    allowing classes explicitly listed in the ``allowed`` set (or the class-level
    :attr:`EXTRA` list). It is used for safely loading workflow files that may
    have been created or modified by untrusted sources.

    Parameters
    ----------
    file : IO[bytes]
        A binary file-like object to read pickled data from.
    allowed : Collection[str]
        Additional fully-qualified type names to permit beyond the
        class-level :attr:`EXTRA` and :attr:`BUILTINS` lists. Each entry
        must be in the form ``"module:ClassName"``.
    **kwargs
        Additional keyword arguments forwarded to :class:`pickle.Unpickler`.
    """
    #: Default allowed list
    BUILTINS = (
        "builtins:float",
        "builtins:bool",
        "builtins:bytearray",
        "builtins:bytes",
        "builtins:set",
        "builtins:tuple",
        "builtins:dict",
        "builtins:list",
        "builtins:str",
        "builtins:int",
        "builtins:frozenset",
        "builtins:complex",
        "builtins:range",
        "decimal:Decimal",
        "fractions:Fraction",
        "datetime:date",
        "datetime:datetime",
        "datetime:timedelta",
        "collections:deque",
        "collections:defaultdict",
        "collections:OrderedDict",
        "types:SimpleNamespace",
        # abc:ABCMeta is required for Fraction etc.
        "abc:ABCMeta",
    )
    #: Additional types registered via :meth:`register_pickle_safe`
    EXTRA: list[str] = []

    def __init__(self, file: IO[bytes], allowed: Collection[str] | None = None, **kwargs):
        super().__init__(file, **kwargs)
        if allowed is None:
            allowed = set()
        allowed = set(allowed) if allowed else set()
        allowed.update(self.BUILTINS)
        allowed.update(self.EXTRA)
        self.allowed = set(allowed)

    def find_class(self, module: str, qualname: str) -> type:
        """Resolve and return the class identified by `module` and `qualname`.

        Only classes whose fully-qualified name (``"{module}:{qualname}"``) is
        present in the allowed set are returned. All other classes raise
        :exc:`UnsafeUnpicklingError`.

        The resolution follows dotted qualnames (e.g. ``"mypackage.submodule.Class"``)
        by importing the top-level module and then walking attributes via
        :func:`getattr`.

        Parameters
        ----------
        module : str
            The module where the class is defined.
        qualname : str
            The qualified name of the class within the module. May contain
            dots for nested classes (e.g. ``"OuterClass.InnerClass"``).

        Returns
        -------
        type
            The resolved class object.

        Raises
        ------
        UnsafeUnpicklingError
            If the class is not in the allowed set.
        """
        fullname = f"{module}:{qualname}"
        if fullname not in self.allowed:
            raise UnsafeUnpicklingError(fullname)

        mod = importlib.import_module(module)
        # Walk the dotted path to resolve nested classes / attributes.
        obj: object = mod
        for part in qualname.split("."):
            obj = getattr(obj, part)

        return obj

    @classmethod
    def register_pickle_safe(cls, klass: T) -> T:
        """Register `klass` as a pickle-safe type on the class-level ``EXTRA``
        list.

        This is a convenience method for adding custom classes to the whitelist
        so that they can be unpickled without needing to pass them through the
        ``allowed`` parameter at construction time.

        Parameters
        ----------
        klass : type | FunctionType
            The class to register.

        Returns
        -------
        klass: type | FunctionType
            The original `klass` (for decorator-style usage).
        """
        full_name = qualname(klass)
        if full_name not in cls.EXTRA:
            cls.EXTRA.append(full_name)
        return klass


def qualname(obj: type | FunctionType) -> str:
    """Return the fully-qualified name of `obj` in ``"{module}:{name}"`` format.

    Parameters
    ----------
    obj : type | FunctionType
        A class or function object.

    Returns
    -------
    str
        The fully-qualified name, e.g. ``"my_package.mymodule:MyClass"``.
    """
    return f"{obj.__module__}:{obj.__qualname__}"
