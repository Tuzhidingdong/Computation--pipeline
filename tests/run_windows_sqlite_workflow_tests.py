"""Diagnose native-Windows SQLite/temporary-directory teardown after pytest."""
from __future__ import annotations

import atexit
import sys
from pathlib import Path

# Executing a script under tests/ sets sys.path[0] to tests/, not the repo root.
# Ensure the repository package is importable exactly as it is for pytest -m.
_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(_REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPOSITORY_ROOT))


def _finalization_marker():
    print("WINDOWS_SQLITE_FINALIZATION_MARKER=executed", flush=True)


# Register before importing pytest/weakref so this marker runs after their atexit hooks.
atexit.register(_finalization_marker)

import gc
import sqlite3
import sys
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
    print(f"ATEXIT_CALLBACK_COUNT={atexit._ncallbacks()}", flush=True)

    return 1 if open_connections or close_errors or result != pytest.ExitCode.OK else 0


if __name__ == "__main__":
    raise SystemExit(main())
