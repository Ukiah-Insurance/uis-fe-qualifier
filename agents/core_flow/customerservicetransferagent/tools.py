import logging
import asyncio
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from livekit.agents import get_job_context
from livekit import api, rtc
from agents.shared.user_data import UserData
from .prompts import CS_COURTESY_CLOSE_MESSAGE, PROMPT_MESSAGE

logger = logging.getLogger("mutual-qualifier")

RunContext_T = RunContext[UserData]


def _format_e164(phone_number: str) -> str:
    """Format a phone number to E.164 format."""
    if not phone_number:
        return ""
    if phone_number.startswith('+'):
        return phone_number
    if len(phone_number) == 10:
        return f"+1{phone_number}"
    if not phone_number.startswith('1'):
        return f"+{phone_number}"
    return f"+{phone_number}"


async def _end_call(delay: float = 1.0):
    """Helper to gracefully end a call by disconnecting and deleting the room."""
    job_ctx = get_job_context()
    try:
        if job_ctx and job_ctx.room:
            room_name = job_ctx.room.name
            await asyncio.sleep(delay)
            await job_ctx.room.disconnect()
            await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                room=room_name
            ))
            logger.info(f"Successfully deleted room: {room_name}")
    except Exception as e:
        logger.error(f"Failed to delete room: {e}")


@function_tool()
async def request_customer_service(context: RunContext_T) -> str:
    """Called when the customer needs to be transferred to customer service.
    This initiates a cold transfer to customer service.
    """
    logger.info("Initiating customer service transfer")
    
    userdata = context.userdata
    session = context.session
    
    # Disable session manager for cold transfer
    if hasattr(session, "session_manager"):
        session.session_manager = None
    
    userdata.transfer_customer_service = True
    userdata.call_ending_reason = "Customer service transfer initiated"
    
    # Import business hours check function
    from qual_agent import is_within_business_hours, COLD_TRANSFER_NUMBER
    
    # Check business hours
    is_open, hours_message = is_within_business_hours()
    
    logger.info(f"is_open: {is_open}")
    logger.info(f"hours_message: {hours_message}")
    
    # Set business hours flag
    userdata.business_hours = is_open
    
    if not is_open:
        # Outside business hours - schedule callback
        userdata.transfer_customer_service = False
        userdata.call_ending_reason = "Customer service transfer - after hours callback scheduled"
        
        await session.say(
            f"I understand you'd like to speak with customer service. {hours_message} "
            "A representative will contact you during business hours at the phone number you provided. "
            "Thank you for your patience.",
            allow_interruptions=False
        )
        
        # Post lead data for callback
        job_ctx = get_job_context()
        if hasattr(job_ctx, 'finish_call_func') and job_ctx.finish_call_func:
            try:
                await job_ctx.finish_call_func()
            except Exception as e:
                logger.error(f"Error calling finish_call: {e}")
        
        # End call after hours
        await _end_call(delay=2.0)

        return "Transfer scheduled for business hours"
    
    # Within business hours - initiate cold transfer
    await session.say(
        "I will connect you now. Thank you for calling.",
        allow_interruptions=False
    )
    
    # Add small delay to ensure message completes
    await asyncio.sleep(1.0)
    
    # Perform cold transfer
    await perform_cold_transfer(context, COLD_TRANSFER_NUMBER)
    
    return "Initiating cold transfer to customer service"


async def perform_cold_transfer(context: RunContext_T, supervisor_number: str):
    """Perform a cold transfer to customer service using SIP REFER.
    
    Cold transfer means:
    1. AI assistant informs customer
    2. AI uses TransferSIPParticipant API to forward the call
    3. Customer is directly connected to customer service
    4. AI disconnects from the call
    """
    userdata = context.userdata
    session = context.session
    job_ctx = get_job_context()
    
    try:
        # Get customer information for logging
        customer_number = _format_e164(userdata.customer_phone or userdata.customer_ani or "")
        customer_zipcode = userdata.customer_zip or ""

        # Extract CallSid from room name for logging
        call_id = job_ctx.room.name.split("_")[1] if "_" in job_ctx.room.name else job_ctx.room.name

        logger.info(f"Cold transfer - CallSid: {call_id}")
        logger.info(f"Cold transfer - Customer number: {customer_number}")
        logger.info(f"Cold transfer - Customer zipcode: {customer_zipcode}")
        logger.info(f"Cold transfer - Destination: {supervisor_number}")
        logger.info(f"Cold transfer - Room name: {job_ctx.room.name}")

        # Post lead data before transfer
        if hasattr(job_ctx, 'finish_call_func') and job_ctx.finish_call_func:
            try:
                await job_ctx.finish_call_func()
                logger.info("Lead data posted successfully before transfer")
            except Exception as e:
                logger.error(f"Error posting lead data before cold transfer: {e}")
        
        # Get LiveKit API instance
        lkapi = api.LiveKitAPI()
        
        # Get the SIP participant identity
        # Find the SIP participant in the room
        sip_participant_identity = None
        sip_participant = None
        
        logger.info(f"Searching for SIP participant in room with {len(job_ctx.room.remote_participants)} participants")
        
        for participant in job_ctx.room.remote_participants.values():
            # Safely log participant info
            try:
                state = getattr(participant, 'connection_quality', 'unknown')
            except Exception:
                state = 'unknown'
            
            logger.info(f"Participant: {participant.identity}, Kind: {participant.kind}, State: {state}")
            if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP:
                sip_participant_identity = participant.identity
                sip_participant = participant
                break
        
        if not sip_participant_identity:
            logger.error("No SIP participant found in room")
            logger.error(f"Available participants: {[p.identity for p in job_ctx.room.remote_participants.values()]}")
            raise Exception("No SIP participant found")
        
        logger.info(f"Found SIP participant: {sip_participant_identity}")
        
        # Safely log participant state
        try:
            state = getattr(sip_participant, 'connection_quality', 'unknown')
            logger.info(f"SIP participant state: {state}")
        except Exception:
            logger.info("SIP participant state: unable to determine")
        
        # Ensure supervisor number is in E.164 format
        supervisor_number = _format_e164(supervisor_number)
        logger.info(f"Formatted supervisor number: {supervisor_number}")
        
        # Prepare transfer destination (customer service number)
        # Format: tel:+15105550100
        transfer_to = f"tel:{supervisor_number}"
        
        logger.info(f"Transfer destination URI: {transfer_to}")
        logger.info(f"Initiating SIP transfer via TransferSIPParticipant API...")
        
        # Perform the cold transfer using TransferSIPParticipant API
        transfer_response = await lkapi.sip.transfer_sip_participant(
            api.TransferSIPParticipantRequest(
                room_name=job_ctx.room.name,
                participant_identity=sip_participant_identity,
                transfer_to=transfer_to,
                play_dialtone=False  # Don't play dialtone during transfer
            )
        )
        
        logger.info(f"Cold transfer API call completed. Response: {transfer_response}")
        logger.info("Cold transfer initiated successfully via SIP REFER")
        

        userdata.call_ending_reason = "Cold transfer to customer service completed"
        
        # Give the transfer a moment to complete
        await asyncio.sleep(2.0)
        
        # The SIP participant will be automatically disconnected from LiveKit
        # and connected to the new destination by the SIP provider
        
        logger.info("Cold transfer completed - caller forwarded to customer service")
        
    except Exception as e:
        logger.error(f"Cold transfer failed with exception: {type(e).__name__}: {str(e)}")
        logger.exception("Full traceback:")
        
        userdata.call_ending_reason = f"Customer service transfer failed: {str(e)}"
        
        # Inform customer of failure
        await session.say(
            "I apologize, but I'm unable to complete the transfer right now. "
            "You can reach customer service directly by calling 877-719-8561. "
            "Have a great day.",
            allow_interruptions=False
        )
        
        # End call
        await _end_call(delay=2.0)


# ---------------------------------------------------------
# TOOL – Customer asked to repeat CS information
# ---------------------------------------------------------
@function_tool()
async def customer_service_repeat(context: RunContext_T):
    """
    Triggered when caller asks to repeat the customer service information.
    Repeats the phone number and hours, then asks again about transfer.
    """
    logger.info("Caller asked to repeat customer service information")
    await context.session.say(
        "Sure, no problem. " + PROMPT_MESSAGE,
        allow_interruptions=True
    )
    return None


# ---------------------------------------------------------
# TOOL – Caller declined transfer to customer service
# ---------------------------------------------------------
@function_tool()
async def customer_service_no_close(context: RunContext_T):
    """
    Caller declined transfer to customer service.
    Routes to CourtesyClose agent to end call politely.

    Triggered when caller says:
      - "No"
      - "No thanks"
      - "I'll call them myself"
      - "Not right now"
      - "I don't want to transfer"
    """
    logger.info("Caller declined customer service transfer")
    userdata = context.userdata
    userdata.call_ending_reason = "Customer declined transfer to customer service"

    await context.session.say(
        CS_COURTESY_CLOSE_MESSAGE,
        allow_interruptions=False
    )

    await _end_call(delay=2.0)
    return None