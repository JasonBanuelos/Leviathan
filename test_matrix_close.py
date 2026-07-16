"""Offline tests for Matrix client shutdown (2026-07-16 fix).

A Ctrl-C on the foreground pipeline never closed the Matrix client, so
nio's aiohttp session/connector warned "unclosed client session" at
interpreter teardown. The fix: run_cognitive's entry point closes the
client in a finally (covering KeyboardInterrupt and every sys.exit
path), and SimpleMatrixClient.close() first cancels any half-run task
left on the persistent loop by the interrupt — otherwise loop.close()
trades the unclosed-session warning for "Task was destroyed but it is
pending!".

Run: python3 test_matrix_close.py
"""
import asyncio
import shutil
import tempfile

from matrix_client import SimpleMatrixClient, MockMatrixClient

_passed = 0
_failed = 0


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  ✅ {name}")
    else:
        _failed += 1
        print(f"  ❌ {name}")


def make_client(store_dir):
    return SimpleMatrixClient(
        homeserver_url="https://example.org",
        username="@leviathan:example.org",
        password="unused-offline",
        room_id="!room:example.org",
        store_path=store_dir,
    )


class StubAsyncClient:
    """Stands in for nio's AsyncClient; records whether close() ran."""

    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


def test_close_with_interrupted_task_pending():
    print("close() with a half-run task on the loop (the Ctrl-C shape):")
    store_dir = tempfile.mkdtemp()
    c = make_client(store_dir)
    try:
        stub = StubAsyncClient()
        c._client = stub

        async def hang():
            await asyncio.sleep(3600)

        straggler = c._loop.create_task(hang())
        loop = c._loop
        c.close()

        check("pending task was cancelled", straggler.cancelled())
        check("client close() still ran", stub.closed)
        check("event loop closed", loop.is_closed())
        check("client reference cleared", c._client is None)
        check("loop reference cleared", c._loop is None)
    finally:
        shutil.rmtree(store_dir, ignore_errors=True)


def test_close_idempotent_and_clean():
    print("close() is idempotent and works with nothing to do:")
    store_dir = tempfile.mkdtemp()
    c = make_client(store_dir)
    try:
        loop = c._loop
        c.close()
        check("clean close closes the loop", loop.is_closed())
        try:
            c.close()
            check("second close() is a no-op", True)
        except Exception as e:
            check(f"second close() is a no-op (raised {e!r})", False)
    finally:
        shutil.rmtree(store_dir, ignore_errors=True)


def test_mock_client_close():
    print("MockMatrixClient matches the shutdown interface:")
    m = MockMatrixClient()
    try:
        m.close()
        check("mock close() exists and is callable", True)
    except Exception as e:
        check(f"mock close() exists and is callable (raised {e!r})", False)


def test_entry_point_closes_matrix():
    print("run_cognitive shutdown wiring:")
    import inspect

    import run_cognitive

    check("shutdown holder exists",
          hasattr(run_cognitive, "_MATRIX_FOR_SHUTDOWN"))
    src = inspect.getsource(run_cognitive)
    check("main() parks the client in the holder",
          "_MATRIX_FOR_SHUTDOWN = matrix" in src)
    check("entry point closes it in a finally",
          "_MATRIX_FOR_SHUTDOWN.close()" in src)


if __name__ == "__main__":
    test_close_with_interrupted_task_pending()
    test_close_idempotent_and_clean()
    test_mock_client_close()
    test_entry_point_closes_matrix()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
