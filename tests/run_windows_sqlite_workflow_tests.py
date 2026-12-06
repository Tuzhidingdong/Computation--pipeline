"""Diagnose native-Windows SQLite and interpreter-exit cleanup after pytest."""
from __future__ import annotations

import atexit
import sys
import traceback
from pathlib import Path

_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(_REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPOSITORY_ROOT))


def _finalization_marker():
    print("WINDOWS_SQLITE_FINALIZATION_MARKER=executed", flush=True)


# Register this first so it runs after all callbacks registered during imports/tests.
atexit.register(_finalization_marker)
_callbacks_registered: list[str] = []
_original_atexit_register = atexit.register


def _tracked_atexit_register(function, *args, **kwargs):
    name = f"{getattr(function, '__module__', '?')}.{getattr(function, '__qualname__', repr(function))}"
    _callbacks_registered.append(name)

    def _invoke(*callback_args, **callback_kwargs):
        print(
            f"ATEXIT_CALLBACK_START={name}; finalizing={sys.is_finalizing()}",
            flush=True,
        )
        try:
            value = function(*callback_args, **callback_kwargs)
        except BaseException as exc:
            print(
                f"ATEXIT_CALLBACK_EXCEPTION={name}: {type(exc).__name__}: {exc}",
                flush=True,
            )
            traceback.print_exc()
            raise
        print(f"ATEXIT_CALLBACK_FINISHED={name}", flush=True)
        return value

    _original_atexit_register(_invoke, *args, **kwargs)
    return function


# Capture callbacks used by weakref.finalize/logging/pytest during their imports.
atexit.register = _tracked_atexit_register  # type: ignore[assignment]

import gc
import sqlite3
import weakref

_original_connect = sqlite3.connect
_connections = []


def _tracked_connect(*args, **kwargs):
    connection = _original_connect(*args, **kwargs)
    _connections.append(connection)
    return connection


sqlite3.connect = _tracked_connect  # type: ignore[assignment]

_previous_unraisable_hook = sys.unraisablehook


def _unraisable_hook(unraisable):
    print(
        "WINDOWS_SQLITE_UNRAISABLE="
        f"{type(unraisable.exc_value).__name__}: {unraisable.exc_value}",
        flush=True,
    )
    _previous_unraisable_hook(unraisable)


sys.unraisablehook = _unraisable_hook


def _active_finalizers():
    registry = getattr(weakref.finalize, "_registry", {})
    rows = []
    for finalizer in list(registry.values()):
        if not finalizer.alive:
            continue
        _obj, func, args, kwargs = finalizer.peek()
        rows.append({
            "function": f"{getattr(func, '__module__', '?')}.{getattr(func, '__qualname__', repr(func))}",
            "args": repr(args)[:600],
            "kwargs": repr(kwargs)[:300],
            "atexit": bool(finalizer.atexit),
        })
    return rows


def main() -> int:
    import pytest

    result = pytest.main(["-q", "--full-trace", "tests/test_workflow.py"])
    gc.collect()

    open_connections = []
    close_errors = []
    for index, connection in enumerate(_connections):
        try:
            cursor = connection.execute("PRAGMA database_list")
            databases = cursor.fetchall()
            cursor.close()
            open_connections.append({
                "connection_index": index,
                "database_paths": [row[2] for row in databases],
            })
        except sqlite3.ProgrammingError:
            continue
        except Exception as exc:  # pragma: no cover - diagnostic fallback
            open_connections.append({
                "connection_index": index,
                "diagnostic_error": f"{type(exc).__name__}: {exc}",
            })
        finally:
            try:
                connection.close()
            except Exception as exc:  # pragma: no cover - diagnostic fallback
                close_errors.append(f"{type(exc).__name__}: {exc}")

    finalizers = _active_finalizers()
    print(f"PYTEST_MAIN_RETURN={int(result)}", flush=True)
    print(f"WINDOWS_SQLITE_CONNECTIONS_CREATED={len(_connections)}", flush=True)
    print(f"WINDOWS_SQLITE_CONNECTIONS_STILL_OPEN={len(open_connections)}", flush=True)
    if open_connections:
        print(f"WINDOWS_SQLITE_OPEN_CONNECTION_DETAILS={open_connections!r}", flush=True)
    if close_errors:
        print(f"WINDOWS_SQLITE_CLOSE_ERRORS={close_errors!r}", flush=True)
    print(f"WEAKREF_FINALIZER_COUNT_AFTER_GC={len(finalizers)}", flush=True)
    if finalizers:
        print(f"WEAKREF_FINALIZER_DETAILS={finalizers!r}", flush=True)
    print(f"ATEXIT_CALLBACKS_REGISTERED={_callbacks_registered!r}", flush=True)
    print(f"ATEXIT_CALLBACK_COUNT={atexit._ncallbacks()}", flush=True)
    return 1 if open_connections or close_errors or result != pytest.ExitCode.OK else 0


if __name__ == "__main__":
    raise SystemExit(main())
