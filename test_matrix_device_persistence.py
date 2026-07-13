"""Offline tests for matrix_client device persistence (2026-07-13 fix).

The old _login_async `await`ed load_store() — a plain sync method in
matrix-nio, so `await None` raised TypeError into the except branch and
"no existing encryption store" printed on every boot. Worse, password
login presented no device_id, so the homeserver minted a NEW device each
boot and the encryption store (keyed by user_id+device_id) could never
persist. The fix persists the device_id to store_path/credentials.json
and presents it at login.

These tests cover the persistence helpers and guard the await regression;
the live login flow needs a homeserver and is exercised at deploy.

Run: python3 test_matrix_device_persistence.py
"""
import inspect
import json
import os
import shutil
import tempfile

from matrix_client import SimpleMatrixClient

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


def test_credentials_roundtrip():
    print("device credentials roundtrip:")
    store_dir = tempfile.mkdtemp()
    c = make_client(store_dir)
    try:
        check("fresh store has no saved device",
              c._load_saved_device_id() is None)

        c._user_id = "@leviathan:example.org"
        c._device_id = "DEV12345"
        c._save_credentials()
        check("credentials file written",
              (c._credentials_path).exists())
        mode = os.stat(c._credentials_path).st_mode & 0o777
        check("credentials file is 0600", mode == 0o600)
        check("same client reads it back",
              c._load_saved_device_id() == "DEV12345")

        c2 = make_client(store_dir)
        check("new boot (new client) reuses the device",
              c2._load_saved_device_id() == "DEV12345")
        c2._loop.close()

        # localpart-only username must still match the saved full mxid
        c3 = SimpleMatrixClient(
            homeserver_url="https://example.org",
            username="leviathan",
            password="unused-offline",
            room_id="!room:example.org",
            store_path=store_dir,
        )
        check("localpart username matches saved mxid",
              c3._load_saved_device_id() == "DEV12345")
        c3._loop.close()
    finally:
        c._loop.close()
        shutil.rmtree(store_dir, ignore_errors=True)


def test_foreign_and_corrupt_credentials_ignored():
    print("foreign/corrupt credentials are ignored, not fatal:")
    store_dir = tempfile.mkdtemp()
    c = make_client(store_dir)
    try:
        with open(c._credentials_path, "w") as f:
            json.dump({"user_id": "@somebody-else:example.org",
                       "device_id": "OTHERDEV"}, f)
        check("device saved for a different account is ignored",
              c._load_saved_device_id() is None)

        with open(c._credentials_path, "w") as f:
            f.write("not json {")
        check("corrupt credentials file returns None (no raise)",
              c._load_saved_device_id() is None)

        with open(c._credentials_path, "w") as f:
            json.dump({"user_id": "@leviathan:example.org"}, f)
        check("missing device_id returns None",
              c._load_saved_device_id() is None)
    finally:
        c._loop.close()
        shutil.rmtree(store_dir, ignore_errors=True)


def test_load_store_not_awaited():
    print("load_store regression guard:")
    import matrix_client as mc
    src = inspect.getsource(mc)
    check("load_store is never awaited in matrix_client",
          "await self._client.load_store" not in src)
    from nio import Client
    check("nio load_store is (still) a sync method",
          not inspect.iscoroutinefunction(Client.load_store))
    login_src = inspect.getsource(SimpleMatrixClient._login_async)
    check("login constructs the client with a device_id",
          "device_id=" in login_src)


if __name__ == "__main__":
    test_credentials_roundtrip()
    test_foreign_and_corrupt_credentials_ignored()
    test_load_store_not_awaited()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
