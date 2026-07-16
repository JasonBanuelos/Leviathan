"""
Matrix client for the cognitive pipeline with end-to-end encryption (E2EE).

Uses matrix-nio library for encrypted messaging via the Matrix protocol.
All credentials loaded from environment variables — never hardcoded.

Required env vars:
  MINI_MATRIX_HOMESERVER  (e.g., https://matrix.org)
  MINI_MATRIX_USERNAME
  MINI_MATRIX_PASSWORD
  MINI_MATRIX_ROOM_ID

Encryption keys are stored persistently in matrix_store/ directory.
"""

import os
import json
import mimetypes
import time
import asyncio
import logging
from typing import Optional
from pathlib import Path

from nio import (
    AsyncClient,
    LoginResponse,
    SyncResponse,
    RoomSendResponse,
    RoomMessageText,
    MegolmEvent,
    KeysQueryResponse,
    KeysUploadResponse,
    ToDeviceResponse,
    JoinResponse,
    JoinError,
    RoomGetStateResponse,
    RoomGetStateError,
    RoomPutStateResponse,
    RoomPutStateError,
)


class _NioSessionNoiseFilter(logging.Filter):
    """Deprecated shim — the real filter now lives in nio_log_filter.py, which
    fixes the import-time-only attachment that let the noise leak (see that
    module's docstring and briefing §36). Kept only so any external reference
    does not break; new code should use nio_log_filter.install_nio_log_filter.
    """

    _PATTERNS = (
        "no olm session",
        "missing olm session",
        "no megolm session",
        "missing megolm session",
        "no inbound session",
        "missing inbound session",
    )

    def filter(self, record):
        try:
            msg = record.getMessage().lower()
        except Exception:
            return True
        return not any(p in msg for p in self._PATTERNS)


from nio_log_filter import install_nio_log_filter as _install_nio_log_filter


_install_nio_log_filter()


class SimpleMatrixClient:
    """
    Synchronous Matrix client with end-to-end encryption support.
    
    Uses matrix-nio's AsyncClient internally with persistent encryption state.
    All async operations are wrapped to provide a synchronous interface.
    """

    def __init__(
        self,
        homeserver_url: str = None,
        username: str = None,
        password: str = None,
        room_id: str = None,
        store_path: str = "matrix_store",
    ):
        self.homeserver = homeserver_url or os.environ.get("MINI_MATRIX_HOMESERVER")
        self.username = username or os.environ.get("MINI_MATRIX_USERNAME")
        self.password = password or os.environ.get("MINI_MATRIX_PASSWORD")
        self.room_id = room_id or os.environ.get("MINI_MATRIX_ROOM_ID")
        self.store_path = Path(store_path)
        
        self._client: Optional[AsyncClient] = None
        self._user_id: Optional[str] = None
        self._access_token: Optional[str] = None
        self._device_id: Optional[str] = None
        self._sync_token: Optional[str] = None
        self._room_encrypted: bool = False

        missing = []
        if not self.homeserver:
            missing.append("MINI_MATRIX_HOMESERVER")
        if not self.username:
            missing.append("MINI_MATRIX_USERNAME")
        if not self.password:
            missing.append("MINI_MATRIX_PASSWORD")
        if not self.room_id:
            missing.append("MINI_MATRIX_ROOM_ID")
        if missing:
            raise EnvironmentError(
                f"Missing Matrix credentials. Set these env vars: {', '.join(missing)}"
            )

        # Ensure store directory exists
        self.store_path.mkdir(parents=True, exist_ok=True)
        self._credentials_path = self.store_path / "credentials.json"

        # Persistent event loop — created once, reused for all async calls.
        # asyncio.run() creates and destroys a loop each time, which kills
        # the AsyncClient's internal state (including encryption sessions).
        self._loop = asyncio.new_event_loop()

    def _run_async(self, coro):
        """Run an async coroutine on the persistent event loop."""
        return self._loop.run_until_complete(coro)

    # --- Device persistence ------------------------------------------------
    # nio keys its encryption store by (user_id, device_id). A password login
    # that presents no device_id makes the homeserver mint a NEW device every
    # boot — new store file, new olm account, new device keys — so encryption
    # state never actually persisted and Jason's client saw an endless parade
    # of unverified devices. Persist the device_id after the first login and
    # present it on every later one: the server re-attaches the session to
    # the same device, and nio's login handler loads the existing store.
    # (The old code also `await`ed load_store(), which is a plain sync method
    # in nio — `await None` raised TypeError into the except branch, so the
    # "no existing encryption store" line printed on every single boot.)

    @staticmethod
    def _localpart(user: str) -> str:
        return user.split(":")[0].lstrip("@")

    def _load_saved_device_id(self) -> Optional[str]:
        """Return the persisted device_id for this account, if any."""
        try:
            with open(self._credentials_path) as f:
                creds = json.load(f)
        except FileNotFoundError:
            return None
        except Exception as e:
            print(f"⚠️  Unreadable {self._credentials_path}: {e}")
            return None
        if not creds.get("device_id") or not creds.get("user_id"):
            return None
        # Ignore a device minted for a different account (env change).
        if self._localpart(creds["user_id"]) != self._localpart(self.username):
            print(f"ℹ️  Saved device belongs to {creds['user_id']}, not "
                  f"{self.username} — ignoring it.")
            return None
        return creds["device_id"]

    def _save_credentials(self) -> None:
        """Persist (user_id, device_id) so the next boot reuses the device."""
        try:
            tmp = self._credentials_path.with_suffix(".tmp")
            with open(tmp, "w") as f:
                json.dump({"user_id": self._user_id,
                           "device_id": self._device_id}, f)
            os.chmod(tmp, 0o600)
            tmp.replace(self._credentials_path)
        except Exception as e:
            print(f"⚠️  Could not persist device credentials: {e}")

    async def _login_async(self) -> bool:
        """Async login with encryption setup."""
        saved_device_id = self._load_saved_device_id()
        self._client = AsyncClient(
            homeserver=self.homeserver,
            user=self.username,
            device_id=saved_device_id or "",
            store_path=str(self.store_path),
        )

        # Attempt login first. With device_id set above, nio sends it in the
        # login request and the homeserver reuses the existing device instead
        # of creating one; nio's own login handler then calls load_store()
        # (sync) for (user_id, device_id), restoring the olm account.
        response = await self._client.login(self.password)

        if isinstance(response, LoginResponse):
            self._user_id = response.user_id
            self._access_token = response.access_token
            self._device_id = response.device_id
            reused = " (reused)" if saved_device_id == response.device_id \
                else " (NEW device)"
            print(f"🔐 Logged in as {self._user_id} "
                  f"(device: {self._device_id}{reused})")
            self._save_credentials()

            # Ensure the store is loaded. load_store() is synchronous — do
            # NOT await it — and is a no-op when nio's login handler already
            # loaded it; it raises if encryption deps (olm) are missing.
            try:
                self._client.load_store()
                print("✅ Encryption store loaded")
            except Exception as e:
                print(f"⚠️  Encryption store failed to load — E2EE state "
                      f"will not persist: {e}")

            # Upload encryption keys if needed
            if self._client.should_upload_keys:
                print("📤 Uploading device encryption keys...")
                keys_response = await self._client.keys_upload()
                if isinstance(keys_response, KeysUploadResponse):
                    print(f"✅ Encryption keys uploaded successfully")
                    print(f"   - Keys uploaded for device: {self._device_id}")
                else:
                    print(f"⚠️  Keys upload issue: {keys_response}")
            else:
                print("✅ Encryption keys already uploaded")
            
            # Perform initial sync to establish encryption sessions
            print("🔄 Performing initial sync...")
            sync_response = await self._client.sync(timeout=30000)
            if isinstance(sync_response, SyncResponse):
                self._sync_token = sync_response.next_batch
                print(f"✅ Initial sync complete (token: {self._sync_token[:20]}...)")
            
            # Join the room if not already joined
            await self._join_room_if_needed()
            
            # Check if room has encryption enabled
            await self._check_room_encryption()
            
            # Query keys for users in the room to establish sessions
            await self._ensure_encryption_session()
            
            return True
        else:
            print(f"❌ Login failed: {response}")
            return False

    async def _join_room_if_needed(self):
        """Join the configured room if not already a member."""
        try:
            # Check if we're already in the room
            if self.room_id in self._client.rooms:
                print(f"✅ Already in room {self.room_id}")
                return
            
            print(f"🚪 Joining room {self.room_id}...")
            join_response = await self._client.join(self.room_id)
            
            if isinstance(join_response, JoinResponse):
                print(f"✅ Successfully joined room {self.room_id}")
            elif isinstance(join_response, JoinError):
                print(f"⚠️  Could not join room: {join_response.message}")
            else:
                print(f"⚠️  Unexpected join response: {join_response}")
        except Exception as e:
            print(f"⚠️  Room join error: {e}")

    async def _enable_room_encryption_async(self) -> bool:
        """
        Attempt to enable room encryption programmatically.
        
        Sends an m.room.encryption state event to enable end-to-end encryption.
        Requires the bot to have sufficient power level in the room.
        
        Returns:
            True if encryption was successfully enabled, False otherwise.
        """
        try:
            print("🔧 Attempting to enable room encryption programmatically...")
            
            response = await self._client.room_put_state(
                room_id=self.room_id,
                event_type="m.room.encryption",
                content={"algorithm": "m.megolm.v1.aes-sha2"}
            )
            
            if isinstance(response, RoomPutStateResponse):
                print(f"✅ Successfully enabled room encryption!")
                print(f"   - Event ID: {response.event_id}")
                self._room_encrypted = True
                return True
            elif isinstance(response, RoomPutStateError):
                print(f"❌ Failed to enable encryption: {response.message}")
                if "M_FORBIDDEN" in str(response.message) or "403" in str(response.message):
                    print("   - Reason: Bot does not have permission to enable encryption")
                return False
            else:
                print(f"⚠️  Unexpected response when enabling encryption: {response}")
                return False
                
        except Exception as e:
            print(f"❌ Error enabling room encryption: {e}")
            if "forbidden" in str(e).lower() or "permission" in str(e).lower():
                print("   - Reason: Bot lacks permission to modify room state")
            return False

    async def _check_room_encryption(self):
        """Check if the room has encryption enabled, and try to enable it if not."""
        try:
            state_response = await self._client.room_get_state(self.room_id)
            if isinstance(state_response, RoomGetStateResponse):
                encryption_event = None
                for event in state_response.events:
                    if event.get("type") == "m.room.encryption":
                        encryption_event = event
                        break
                
                if encryption_event:
                    self._room_encrypted = True
                    algo = encryption_event.get("content", {}).get("algorithm", "unknown")
                    print(f"🔒 Room encryption is ENABLED (algorithm: {algo})")
                else:
                    # Room not encrypted - try to enable it programmatically
                    print("⚠️  Room does NOT have encryption enabled.")
                    print("   Attempting to enable encryption automatically...")
                    
                    enabled = await self._enable_room_encryption_async()
                    
                    if not enabled:
                        # Programmatic enable failed - show manual instructions
                        self._room_encrypted = False
                        print("")
                        print("=" * 70)
                        print("🔴 ENCRYPTION NOT ENABLED - MANUAL ACTION REQUIRED")
                        print("=" * 70)
                        print("")
                        print("The bot tried to enable encryption automatically but doesn't have")
                        print("sufficient permissions. Jason, please enable encryption manually:")
                        print("")
                        print("📱 IN ELEMENT X (mobile app):")
                        print("   1. Open this room")
                        print("   2. Tap the room name at the top")
                        print("   3. Go to 'Settings' → 'Security and Privacy'")
                        print("   4. Toggle 'End-to-end encryption' ON")
                        print("")
                        print("💻 IN ELEMENT WEB (browser):")
                        print("   1. Open this room")
                        print("   2. Click the room name at the top")
                        print("   3. Go to 'Settings' → 'Security & Privacy'")
                        print("   4. Enable 'End-to-end encryption'")
                        print("")
                        print("⚠️  Until encryption is enabled, messages will be sent as PLAIN TEXT")
                        print("=" * 70)
                        print("")
                        
                        # Also send instructions to the room via Matrix (as plain text)
                        instructions_text = """🚨 ENCRYPTION NOT ENABLED - MANUAL ACTION REQUIRED

The bot tried to enable encryption automatically but doesn't have sufficient permissions. Jason, please enable encryption manually:

📱 IN ELEMENT X (mobile app):
   1. Open this room
   2. Tap the room name at the top
   3. Go to 'Settings' → 'Security and Privacy'
   4. Toggle 'End-to-end encryption' ON

💻 IN ELEMENT WEB (browser):
   1. Open this room
   2. Click the room name at the top
   3. Go to 'Settings' → 'Security & Privacy'
   4. Enable 'End-to-end encryption'

⚠️ Until encryption is enabled, messages will be sent as PLAIN TEXT"""
                        
                        try:
                            print("📤 Sending encryption instructions to room...")
                            response = await self._client.room_send(
                                room_id=self.room_id,
                                message_type="m.room.message",
                                content={
                                    "msgtype": "m.text",
                                    "body": instructions_text,
                                },
                            )
                            if isinstance(response, RoomSendResponse):
                                print(f"✅ Instructions sent to room (event_id: {response.event_id})")
                            else:
                                print(f"⚠️  Failed to send instructions: {response}")
                        except Exception as e:
                            print(f"⚠️  Error sending instructions to room: {e}")
            elif isinstance(state_response, RoomGetStateError):
                print(f"⚠️  Could not check room encryption: {state_response.message}")
            else:
                print(f"⚠️  Unexpected state response: {state_response}")
        except Exception as e:
            print(f"⚠️  Room encryption check failed: {e}")

    async def _ensure_encryption_session(self):
        """Ensure we have encryption sessions for room members."""
        try:
            # Get room members and query their keys
            room = self._client.rooms.get(self.room_id)
            if room:
                user_ids = list(room.users.keys())
                if user_ids:
                    print(f"🔍 Querying device keys for {len(user_ids)} users...")
                    # Query keys for all users in the room
                    user_keys_dict = {uid: [] for uid in user_ids}
                    try:
                        query_response = await self._client.keys_query(
                            user_keys=user_keys_dict
                        )
                    except TypeError:
                        # Fallback for different matrix-nio versions
                        query_response = await self._client.keys_query()
                    if isinstance(query_response, KeysQueryResponse):
                        device_count = sum(len(devices) for devices in query_response.device_keys.values())
                        print(f"✅ Keys queried: {len(query_response.device_keys)} users, {device_count} devices")
                        
                        # Log a device sample for debugging. Rooms with
                        # long-lived matrix.org accounts carry hundreds of
                        # stale devices; enumerating all of them printed
                        # 300+ lines at boot (2026-07 relaunch smoke).
                        _shown = 0
                        for user_id, devices in query_response.device_keys.items():
                            for device_id, device_info in devices.items():
                                if _shown < 10:
                                    print(f"   - {user_id}:{device_id}")
                                _shown += 1
                        if _shown > 10:
                            print(f"   … and {_shown - 10} more devices (list capped at 10)")
                    else:
                        print(f"⚠️  Keys query response: {query_response}")
                    
                    # Share group session for the room if encrypted
                    if self._room_encrypted:
                        print(f"🔑 Establishing outbound group session for room...")
                        try:
                            await self._client.share_group_session(
                                self.room_id,
                                ignore_unverified_devices=True,
                            )
                            print(f"✅ Group session established")
                        except Exception as e:
                            print(f"⚠️  Group session setup warning: {e}")
                            print(f"   Messages will still be sent with ignore_unverified_devices=True")
                else:
                    print("⚠️  No users found in room (this is unusual)")
            else:
                print(f"⚠️  Room {self.room_id} not found in client rooms list")
        except Exception as e:
            print(f"⚠️  Encryption session setup error: {e}")

    def login(self) -> bool:
        """
        Authenticate and establish encryption sessions.
        
        Returns:
            True on successful login and sync.
        """
        result = self._run_async(self._login_async())
        # nio's crypto loggers are created lazily during login/first sync, so
        # re-attach the noise filter now that they exist (idempotent).
        try:
            _install_nio_log_filter()
        except Exception:
            pass
        return result

    async def _send_message_async(self, text: str) -> bool:
        """Async message send with encryption."""
        if not self._client or not self._client.access_token:
            raise Exception("Not logged in. Call login() first.")
        
        # Ensure encryption session is established for this room
        await self._ensure_encryption_session()
        
        if self._room_encrypted:
            # Send encrypted message using matrix-nio's encrypted send
            print(f"🔒 Sending encrypted message...")
            try:
                response = await self._client.room_send(
                    room_id=self.room_id,
                    message_type="m.room.message",
                    content={
                        "msgtype": "m.text",
                        "body": text,
                    },
                    ignore_unverified_devices=True,  # For Element X compatibility
                )
                
                if isinstance(response, RoomSendResponse):
                    print(f"✅ Encrypted message sent (event_id: {response.event_id})")
                    return True
                else:
                    print(f"⚠️  Send failed: {response}")
                    return False
            except Exception as e:
                print(f"❌ Error sending encrypted message: {e}")
                return False
        else:
            # Room not encrypted, send plain text with warning
            print(f"⚠️  Sending PLAIN TEXT message (room not encrypted)...")
            response = await self._client.room_send(
                room_id=self.room_id,
                message_type="m.room.message",
                content={
                    "msgtype": "m.text",
                    "body": text,
                },
            )
            
            if isinstance(response, RoomSendResponse):
                print(f"✅ Plain text message sent (event_id: {response.event_id})")
                return True
            else:
                print(f"⚠️  Send failed: {response}")
                return False

    def send_message(self, text: str) -> bool:
        """
        Send an encrypted message to the configured room.
        
        Args:
            text: The message text to send.
            
        Returns:
            True if message was sent successfully.
        """
        if not self._client:
            self.login()
        return self._run_async(self._send_message_async(text))

    async def upload_file(self, filepath: str) -> str:
        """
        Upload a file to the Matrix content repository.
        
        Args:
            filepath: Path to the file to upload.
            
        Returns:
            MXC URI of the uploaded file.
        """
        if not self._client:
            await self._login_async()
        
        path = Path(filepath)
        if not path.exists():
            raise FileNotFoundError(f"File not found: {filepath}")
        
        # Guess MIME type
        mime_type, _ = mimetypes.guess_type(str(path))
        if not mime_type:
            mime_type = "application/octet-stream"
        
        # Get file size for upload
        file_size = path.stat().st_size
        
        # Upload via AsyncClient - pass file handle directly with filesize
        with open(path, "rb") as f:
            response = await self._client.upload(
                data_provider=f,
                content_type=mime_type,
                filename=path.name,
                filesize=file_size,
            )
        
        # Handle tuple response (UploadResponse, None)
        if isinstance(response, tuple):
            response = response[0]
        if hasattr(response, "content_uri"):
            print(f"✅ File uploaded: {response.content_uri}")
            return response.content_uri
        else:
            raise Exception(f"Upload failed: {response}")

    async def _send_file_async(self, filepath: str, filename: str = None, msgtype: str = "m.file") -> bool:
        """
        Async method to send a file to the configured room.
        
        Args:
            filepath: Path to the file to send.
            filename: Optional custom filename (defaults to file basename).
            msgtype: Matrix message type (default "m.file").
            
        Returns:
            True if file was sent successfully.
        """
        if not self._client:
            await self._login_async()
        
        # Upload file and get MXC URI
        mxc_uri = await self.upload_file(filepath)
        
        # Determine filename
        if not filename:
            filename = Path(filepath).name
        
        # Guess MIME type for info
        mime_type, _ = mimetypes.guess_type(filepath)
        if not mime_type:
            mime_type = "application/octet-stream"
        
        # Get file size
        file_size = Path(filepath).stat().st_size
        
        # Build m.file content dict
        content = {
            "msgtype": msgtype,
            "body": filename,
            "url": mxc_uri,
            "info": {
                "mimetype": mime_type,
                "size": file_size,
            },
        }
        
        # Send via room_send
        response = await self._client.room_send(
            room_id=self.room_id,
            message_type="m.room.message",
            content=content,
        )
        
        if isinstance(response, RoomSendResponse):
            print(f"✅ File sent (event_id: {response.event_id})")
            return True
        else:
            print(f"⚠️  Send failed: {response}")
            return False

    def send_file(self, filepath: str, filename: str = None, msgtype: str = "m.file") -> bool:
        """
        Send a file to the configured room.
        
        Args:
            filepath: Path to the file to send.
            filename: Optional custom filename (defaults to file basename).
            msgtype: Matrix message type (default "m.file").
            
        Returns:
            True if file was sent successfully.
        """
        if not self._client:
            self.login()
        return self._run_async(self._send_file_async(filepath, filename, msgtype))


    async def _get_new_messages_async(self, timeout_ms: int) -> list[dict]:
        """Async message poll with decryption."""
        if not self._client or not self._client.access_token:
            raise Exception("Not logged in. Call login() first.")
        
        new_messages = []
        
        # Sync to get new events
        sync_response = await self._client.sync(
            timeout=timeout_ms,
            sync_filter=None,
            since=self._sync_token,
        )
        
        if isinstance(sync_response, SyncResponse):
            self._sync_token = sync_response.next_batch
            
            # Process room events
            room_info = sync_response.rooms.join.get(self.room_id)
            if room_info:
                for event in room_info.timeline.events:
                    # Handle decrypted text messages
                    if isinstance(event, RoomMessageText):
                        if event.sender != self._user_id:
                            new_messages.append({
                                "event_id": event.event_id,
                                "sender": event.sender,
                                "content": event.body,
                                "timestamp": event.server_timestamp,
                                "encrypted": False,
                            })
                    # Handle encrypted events (Megolm)
                    elif isinstance(event, MegolmEvent):
                        # Attempt to decrypt
                        try:
                            decrypted = await self._client.decrypt(event)
                            if isinstance(decrypted, RoomMessageText):
                                if decrypted.sender != self._user_id:
                                    new_messages.append({
                                        "event_id": decrypted.event_id,
                                        "sender": decrypted.sender,
                                        "content": decrypted.body,
                                        "timestamp": decrypted.server_timestamp,
                                        "encrypted": True,
                                    })
                                    print(f"🔓 Decrypted message from {decrypted.sender}")
                        except Exception as e:
                            print(f"⚠️  Failed to decrypt message: {e}")
        
        return new_messages

    def get_new_messages(self, timeout_ms: int = 10000) -> list[dict]:
        """
        Poll for new encrypted messages and decrypt them.
        
        Args:
            timeout_ms: Long-polling timeout in milliseconds (default 10s)
            
        Returns:
            List of dicts with 'sender', 'content', 'timestamp', 'encrypted' keys.
        """
        if not self._client:
            self.login()
        return self._run_async(self._get_new_messages_async(timeout_ms))

    def close(self):
        """Close the client connection and event loop.

        A Ctrl-C usually lands inside run_until_complete (the long-poll
        sync), leaving that half-run task on the persistent loop — cancel
        such stragglers before closing, or loop.close() trades the
        "unclosed client session" warning for "Task was destroyed but it
        is pending!".
        """
        if self._loop and not self._loop.is_closed():
            try:
                pending = [t for t in asyncio.all_tasks(self._loop)
                           if not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    self._loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            if self._client:
                try:
                    self._loop.run_until_complete(self._client.close())
                except Exception:
                    pass
            self._loop.close()
        self._client = None
        self._loop = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


class MockMatrixClient:
    """
    Fake Matrix client for testing without a real server.
    Queues messages manually and returns them on get_new_messages().
    """

    def __init__(self):
        self._inbox = []
        self._sent = []

    def login(self):
        return True

    def send_message(self, text: str) -> bool:
        self._sent.append(text)
        print(f"📤 [MockMatrix] System → Jason: {text}")
        return True

    def send_file(self, filepath: str, filename: str = None, msgtype: str = "m.file") -> bool:
        """Mock file send - prints [FILE: name] and returns True."""
        name = filename if filename else filepath.split("/")[-1].split("\\")[-1]
        print(f"📎 [MockMatrix] System → Jason [FILE: {name}]")
        return True


    def get_new_messages(self, timeout_ms: int = 0) -> list[dict]:
        msgs = self._inbox.copy()
        self._inbox.clear()
        return msgs

    def inject_message(self, content: str, sender: str = "jason"):
        """Simulate an incoming message for testing."""
        self._inbox.append({
            "sender": sender,
            "content": content,
            "timestamp": int(time.time() * 1000),
        })

    def close(self):
        """No-op; matches SimpleMatrixClient's shutdown interface."""
        pass
