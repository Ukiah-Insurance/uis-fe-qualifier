"""
Live SIP Transfer Test
Run this while an actual call is active in your system.

Usage: python debug/test_live_sip_transfer.py [transfer_to_number]
Example: python debug/test_live_sip_transfer.py +18001234567
"""
import asyncio
import os
import sys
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


async def find_sip_participants(lkapi):
    """Find all active rooms and their SIP participants."""
    rooms = await lkapi.room.list_rooms(api.ListRoomsRequest())

    sip_participants = []

    for room in rooms.rooms:
        participants = await lkapi.room.list_participants(
            api.ListParticipantsRequest(room=room.name)
        )

        for p in participants.participants:
            # SIP participants typically have identities starting with 'sip_'
            # or have specific metadata indicating they're SIP
            is_sip = (
                p.identity.startswith('sip_') or
                'sip' in p.identity.lower() or
                'phone' in p.identity.lower() or
                p.kind == 2  # PARTICIPANT_KIND_SIP = 2
            )

            sip_participants.append({
                'room': room.name,
                'identity': p.identity,
                'name': p.name,
                'is_sip': is_sip,
                'kind': p.kind,
                'joined_at': p.joined_at
            })

    return sip_participants


async def transfer_participant(lkapi, room_name, participant_identity, transfer_to):
    """Execute the SIP transfer."""
    print(f"\n>>> Transferring {participant_identity} to {transfer_to}...")

    request = api.TransferSIPParticipantRequest(
        room_name=room_name,
        participant_identity=participant_identity,
        transfer_to=transfer_to,
        play_dialtone=True
    )

    response = await lkapi.sip.transfer_sip_participant(request)
    return response


async def main():
    print("=" * 60)
    print("Live SIP Transfer Test")
    print("=" * 60)

    # Get transfer destination from args or prompt
    transfer_to = None
    if len(sys.argv) > 1:
        transfer_to = sys.argv[1]

    lkapi = api.LiveKitAPI()

    try:
        # Step 1: Find active rooms and participants
        print("\n[1] Searching for active rooms and participants...")
        participants = await find_sip_participants(lkapi)

        if not participants:
            print("\n    No active participants found!")
            print("    Make sure you have an active call before running this test.")
            return

        # Step 2: Display found participants
        print(f"\n[2] Found {len(participants)} participant(s):\n")
        print(f"    {'#':<3} {'Room':<30} {'Identity':<25} {'SIP?':<6} {'Kind'}")
        print("    " + "-" * 80)

        for i, p in enumerate(participants):
            sip_marker = "YES" if p['is_sip'] else "no"
            print(f"    {i+1:<3} {p['room']:<30} {p['identity']:<25} {sip_marker:<6} {p['kind']}")

        # Step 3: Select participant
        print("\n[3] Select participant to transfer:")

        # Filter to show only likely SIP participants first
        sip_only = [p for p in participants if p['is_sip']]
        if sip_only:
            print(f"    (Found {len(sip_only)} likely SIP participant(s))")

        while True:
            try:
                choice = input("\n    Enter participant number (or 'q' to quit): ").strip()
                if choice.lower() == 'q':
                    print("    Cancelled.")
                    return

                idx = int(choice) - 1
                if 0 <= idx < len(participants):
                    selected = participants[idx]
                    break
                else:
                    print(f"    Invalid selection. Enter 1-{len(participants)}")
            except ValueError:
                print("    Please enter a number.")

        print(f"\n    Selected: {selected['identity']} in room {selected['room']}")

        # Step 4: Get transfer destination if not provided
        if not transfer_to:
            transfer_to = input("\n[4] Enter transfer destination (e.g., +18001234567): ").strip()
        else:
            print(f"\n[4] Transfer destination: {transfer_to}")

        if not transfer_to:
            print("    No destination provided. Cancelled.")
            return

        # Ensure proper format
        if not transfer_to.startswith('tel:') and not transfer_to.startswith('sip:'):
            transfer_to = f"tel:{transfer_to}"

        # Step 5: Confirm and execute
        print(f"\n[5] Ready to transfer:")
        print(f"    From: {selected['identity']} (room: {selected['room']})")
        print(f"    To:   {transfer_to}")

        confirm = input("\n    Proceed with transfer? (yes/no): ").strip().lower()
        if confirm != 'yes':
            print("    Cancelled.")
            return

        # Execute transfer
        print("\n[6] Executing transfer...")
        try:
            response = await transfer_participant(
                lkapi,
                selected['room'],
                selected['identity'],
                transfer_to
            )
            print(f"\n    [SUCCESS] Transfer initiated!")
            print(f"    Response: {response}")
        except Exception as e:
            print(f"\n    [FAILED] Transfer error: {e}")

    finally:
        await lkapi.aclose()

    print("\n" + "=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
