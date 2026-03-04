"""
Quick test script to verify LiveKit API credentials and SIP permissions.
Run with: python debug/test_livekit_sip.py
"""
import asyncio
import os
from livekit import api

# Load .env file from parent directory
env_path = os.path.join(os.path.dirname(__file__), '..', '.env')
if os.path.exists(env_path):
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                key, value = line.split('=', 1)
                os.environ[key.strip()] = value.strip()

async def test_livekit_connection():
    print("=" * 50)
    print("LiveKit SIP Transfer Test")
    print("=" * 50)

    # Check environment variables
    url = os.getenv("LIVEKIT_URL")
    api_key = os.getenv("LIVEKIT_API_KEY")
    api_secret = os.getenv("LIVEKIT_API_SECRET")

    print(f"\n1. Environment Variables:")
    print(f"   LIVEKIT_URL: {url or 'NOT SET'}")
    print(f"   LIVEKIT_API_KEY: {api_key[:10] + '...' if api_key else 'NOT SET'}")
    print(f"   LIVEKIT_API_SECRET: {'***' if api_secret else 'NOT SET'}")

    if not all([url, api_key, api_secret]):
        print("\n[FAIL] Missing environment variables!")
        return

    lkapi = api.LiveKitAPI()

    # Show available SIP methods
    print(f"\n2. Available SIP API methods:")
    sip_methods = [m for m in dir(lkapi.sip) if not m.startswith('_')]
    for method in sip_methods:
        print(f"   - {method}")

    try:
        # Test basic API connection
        print(f"\n3. Testing basic API connection...")
        try:
            rooms = await lkapi.room.list_rooms(api.ListRoomsRequest())
            print(f"   [OK] API connection works! Found {len(rooms.rooms)} active rooms.")

            if rooms.rooms:
                print(f"   Active rooms: {[r.name for r in rooms.rooms]}")
        except Exception as e:
            print(f"   [FAIL] API connection failed: {e}")
            return

        # Test SIP - try transfer directly to see the actual error
        print(f"\n4. Testing SIP transfer (dry run with fake data)...")
        print(f"   This will fail but show us the real error...")
        try:
            # Try a transfer to a non-existent room to see if we have SIP permissions
            await lkapi.sip.transfer_sip_participant(
                api.TransferSIPParticipantRequest(
                    room_name="test-room-does-not-exist",
                    participant_identity="test-participant",
                    transfer_to="tel:+15551234567",
                    play_dialtone=False
                )
            )
        except Exception as e:
            error_str = str(e)
            print(f"   Error: {error_str}")
            if "permission" in error_str.lower():
                print(f"\n   [FAIL] This is a PERMISSION error - SIP not enabled on your project")
            elif "not found" in error_str.lower() or "room" in error_str.lower():
                print(f"\n   [OK] SIP permissions are fine! Error is just 'room not found'")
            else:
                print(f"\n   [INFO] Unknown error type - check the message above")

        print("\n" + "=" * 50)
    finally:
        await lkapi.aclose()

if __name__ == "__main__":
    asyncio.run(test_livekit_connection())
