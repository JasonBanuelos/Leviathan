#!/usr/bin/env python3
# ==============================================================
# MANUAL HARNESS, not part of the offline suite. Requires a live
# Matrix connection and credentials, so CI cannot run it and its
# filename's test_ -like shape is misleading -- the suite globs
# test_*.py and never picks this up. Run by hand when verifying
# Matrix file delivery.
# Census: docs/audit/LIVE_DEAD_CENSUS.md
# ==============================================================
"""
Complete Matrix file test - create file, send to Jason, poll for confirmation.
"""
import os
import sys
import time
import hashlib
import uuid
from datetime import datetime
from pathlib import Path

# Add current directory to path
sys.path.insert(0, '/home/j23/leviathan_v2.3')

from matrix_client import SimpleMatrixClient

# Configuration — room comes from the environment like every other
# Matrix parameter (set MINI_MATRIX_ROOM_ID or source .env first).
ROOM_ID = os.environ.get("MINI_MATRIX_ROOM_ID", "")
if not ROOM_ID:
    sys.exit("MINI_MATRIX_ROOM_ID not set — source .env first")
TEST_FILENAME = 'matrix_file_test.txt'
POLL_DURATION = 300  # 5 minutes
POLL_INTERVAL = 12   # seconds between polls

# Create test file with unique identifier
timestamp = datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S UTC')
unique_id = str(uuid.uuid4())[:8]
file_content = f"""Matrix File Sending Test
========================
Test ID: {unique_id}
Timestamp: {timestamp}
Purpose: Testing Matrix file sending capability

This is a test file to verify that file uploads and delivery via Matrix work correctly.

Please reply to confirm you received this file.
Confirmation keywords: "received", "got it", "confirmed", "works"

-- End of test file --
"""

# Write the test file
file_path = Path('/home/j23/leviathan_v2.3') / TEST_FILENAME
with open(file_path, 'w') as f:
    f.write(file_content)

# Calculate file hash
file_hash = hashlib.sha256(file_content.encode()).hexdigest()[:16]
file_size = file_path.stat().st_size

print(f"=" * 60)
print(f"MATRIX FILE TEST - {timestamp}")
print(f"=" * 60)
print(f"File created: {TEST_FILENAME}")
print(f"File size: {file_size} bytes")
print(f"Content hash (SHA256): {file_hash}")
print(f"Unique ID: {unique_id}")
print(f"Room ID: {ROOM_ID}")
print(f"=" * 60)

# Check environment variables
required_vars = ['MINI_MATRIX_HOMESERVER', 'MINI_MATRIX_USERNAME', 'MINI_MATRIX_PASSWORD']
missing = [v for v in required_vars if not os.environ.get(v)]
if missing:
    print(f"ERROR: Missing environment variables: {missing}")
    sys.exit(1)

print(f"Environment variables OK")
print(f"Homeserver: {os.environ.get('MINI_MATRIX_HOMESERVER')}")
print(f"Username: {os.environ.get('MINI_MATRIX_USERNAME')}")

# Initialize the REAL SimpleMatrixClient (not mock)
print(f"\n[1/4] Initializing SimpleMatrixClient...")
client = SimpleMatrixClient(
    room_id=ROOM_ID,
    store_path='/home/j23/leviathan_v2.3/matrix_store'
)

# Login
print(f"[2/4] Logging in...")
client.login()
print(f"✅ Logged in successfully")

# Upload file to get MXC URI
print(f"\n[3/4] Uploading file to Matrix content repository...")
mxc_uri = client._run_async(client.upload_file(str(file_path)))
print(f"✅ File uploaded successfully")
print(f"   MXC URI: {mxc_uri}")

# Send the file message
print(f"\n[4/4] Sending file message to room...")
file_sent = client.send_file(str(file_path))
if file_sent:
    print(f"✅ File message sent successfully")
else:
    print(f"❌ Failed to send file message")

# Send text notification
notification_text = f"""📎 Test file sent: {TEST_FILENAME}

Test ID: {unique_id}
File size: {file_size} bytes

Jason - Please reply to confirm you received this file.
Looking for confirmation keywords: received, got it, confirmed, works

This is testing the Matrix file sending capability."""

print(f"\n[5/4] Sending text notification...")
msg_sent = client.send_message(notification_text)
if msg_sent:
    print(f"✅ Notification message sent successfully")
else:
    print(f"❌ Failed to send notification")

# Save evidence
with open('/home/j23/leviathan_v2.3/file_send_evidence.txt', 'w') as f:
    f.write(f"Matrix File Test Evidence\n")
    f.write(f"========================\n")
    f.write(f"Timestamp: {timestamp}\n")
    f.write(f"Test ID: {unique_id}\n")
    f.write(f"File: {TEST_FILENAME}\n")
    f.write(f"File size: {file_size} bytes\n")
    f.write(f"Content hash: {file_hash}\n")
    f.write(f"MXC URI: {mxc_uri}\n")
    f.write(f"Room ID: {ROOM_ID}\n")
    f.write(f"File sent: {file_sent}\n")
    f.write(f"Notification sent: {msg_sent}\n")

print(f"\n" + "=" * 60)
print(f"POLLING FOR JASON'S RESPONSE")
print(f"Duration: {POLL_DURATION} seconds ({POLL_DURATION//60} minutes)")
print(f"Interval: {POLL_INTERVAL} seconds")
print(f"=" * 60)

# Poll for Jason's response
confirmation_keywords = ['received', 'got it', 'confirmed', 'works', 'got', 'yes', 'ok', 'okay']
jason_response = None
poll_start = time.time()
poll_count = 0

while time.time() - poll_start < POLL_DURATION:
    poll_count += 1
    elapsed = int(time.time() - poll_start)
    remaining = POLL_DURATION - elapsed
    
    print(f"\n[Poll #{poll_count}] Elapsed: {elapsed}s, Remaining: {remaining}s")
    
    # Get new messages
    messages = client.get_new_messages(timeout_ms=5000)
    
    if messages:
        print(f"   Received {len(messages)} message(s)")
        for msg in messages:
            sender = msg.get('sender', 'unknown')
            content = msg.get('content', '')
            event_id = msg.get('event_id', 'unknown')
            timestamp_msg = msg.get('timestamp', 0)
            
            print(f"   From: {sender}")
            print(f"   Content: {content[:100]}...")
            
            # Check if it's from Jason and contains confirmation
            if 'jason' in sender.lower() or '@jason' in sender.lower():
                content_lower = content.lower()
                if any(kw in content_lower for kw in confirmation_keywords):
                    jason_response = {
                        'sender': sender,
                        'content': content,
                        'event_id': event_id,
                        'timestamp': timestamp_msg,
                        'poll_count': poll_count,
                        'elapsed_seconds': elapsed
                    }
                    print(f"\n🎉 JASON'S CONFIRMATION RECEIVED!")
                    print(f"   Event ID: {event_id}")
                    print(f"   Content: {content}")
                    break
    else:
        print(f"   No new messages")
    
    if jason_response:
        break
    
    # Wait before next poll
    time.sleep(POLL_INTERVAL)

# Close client
client.close()

# Final report
print(f"\n" + "=" * 60)
print(f"FINAL REPORT")
print(f"=" * 60)
print(f"Test ID: {unique_id}")
print(f"File: {TEST_FILENAME} ({file_size} bytes)")
print(f"Content hash: {file_hash}")
print(f"MXC URI: {mxc_uri}")
print(f"File sent successfully: {file_sent}")
print(f"Notification sent: {msg_sent}")
print(f"Polling duration: {int(time.time() - poll_start)} seconds")
print(f"Poll count: {poll_count}")
print(f"Poll interval: {POLL_INTERVAL} seconds")

if jason_response:
    print(f"\n✅ JASON'S CONFIRMATION RECEIVED!")
    print(f"   Response time: {jason_response['elapsed_seconds']} seconds")
    print(f"   Event ID: {jason_response['event_id']}")
    print(f"   Full message: {jason_response['content']}")
else:
    print(f"\n⏱️  TIMEOUT: No confirmation received within {POLL_DURATION} seconds")
    print(f"   Technical file sending succeeded, but no human confirmation received.")

# Save final report
with open('/home/j23/leviathan_v2.3/test_final_report.txt', 'w') as f:
    f.write(f"Matrix File Test - Final Report\n")
    f.write(f"================================\n\n")
    f.write(f"Test ID: {unique_id}\n")
    f.write(f"Timestamp: {timestamp}\n")
    f.write(f"File: {TEST_FILENAME}\n")
    f.write(f"File size: {file_size} bytes\n")
    f.write(f"Content hash (SHA256): {file_hash}\n")
    f.write(f"MXC URI: {mxc_uri}\n")
    f.write(f"Room ID: {ROOM_ID}\n\n")
    f.write(f"Results:\n")
    f.write(f"  File uploaded: YES\n")
    f.write(f"  File message sent: {file_sent}\n")
    f.write(f"  Notification sent: {msg_sent}\n")
    f.write(f"  Polling duration: {int(time.time() - poll_start)} seconds\n")
    f.write(f"  Poll count: {poll_count}\n")
    f.write(f"  Poll interval: {POLL_INTERVAL} seconds\n\n")
    if jason_response:
        f.write(f"Jason's Confirmation:\n")
        f.write(f"  Status: RECEIVED\n")
        f.write(f"  Response time: {jason_response['elapsed_seconds']} seconds\n")
        f.write(f"  Event ID: {jason_response['event_id']}\n")
        f.write(f"  Sender: {jason_response['sender']}\n")
        f.write(f"  Message: {jason_response['content']}\n")
    else:
        f.write(f"Jason's Confirmation: NOT RECEIVED (timeout after {POLL_DURATION}s)\n")

print(f"\nReport saved to: test_final_report.txt")
print(f"=" * 60)
