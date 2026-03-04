import logging
import asyncio
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from livekit.agents import get_job_context
from livekit import api
from agents.shared.user_data import UserData
from agents.core_flow.transfer_permission.prompts import (
    AFTER_HOURS_MESSAGE,
    TRANSFER_CONNECTING_MESSAGE,
    TRANSFER_FAILED_MESSAGE,
    NO_SESSION_MANAGER_MESSAGE,
)

logger = logging.getLogger("mutual-qualifier")

RunContext_T = RunContext[UserData]

@function_tool()
async def initiate_warm_transfer(context: RunContext_T):
    """Transfer approved - start warm transfer process"""
    userdata = context.userdata
    session = context.session

    logger.info("Transfer permission granted - initiating warm transfer")
    job_ctx = get_job_context()
    if job_ctx and hasattr(job_ctx, 'monitor_task') and job_ctx.monitor_task:
        logger.info("Cancelling silence monitor for warm transfer")
        job_ctx.monitor_task.cancel()  # Synchronous call, no await
        job_ctx.monitor_task = None
    else:
        logger.warning("Could not find monitor_task to cancel")

    # Import business hours check function FIRST
    from qual_agent import is_within_business_hours, SUPERVISOR_PHONE_NUMBER

    # Check business hours BEFORE playing any transfer message
    is_open, hours_message = is_within_business_hours()

    logger.info(f"is_open: {is_open}")
    logger.info(f"hours_message: {hours_message}")

    # Set business hours flag
    userdata.business_hours = is_open

    if not is_open:
        # Outside business hours - Set transfer flags and post lead data
        userdata.transfer_customer_service=True
        userdata.transfer_attempted = False
        userdata.transfer_successful = False
        userdata.business_hours = False
        userdata.call_ending_reason = "Transfer approved - agent callback scheduled (after hours)"

        # Call finish_call to post lead data (response ignored since no transfer)
        job_ctx = get_job_context()
        logger.info("Calling finish_call for outside business hours scenario...")
        if hasattr(job_ctx, 'finish_call_func') and job_ctx.finish_call_func:
            try:
                await job_ctx.finish_call_func()
            except Exception as e:
                logger.error(f"Error calling finish_call: {e}")

        # Provide after-hours callback message (NO pre-transfer message played)
        await session.say(
            AFTER_HOURS_MESSAGE,
            allow_interruptions=False
        )

        # End the call
        try:
            if job_ctx and job_ctx.room:
                await asyncio.sleep(2.0)
                await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                    room=job_ctx.room.name
                ))
        except Exception as e:
            logger.error(f"Failed to delete room: {e}")
        return ""

    # Within business hours - Set flags and play transfer message
    userdata.transfer_customer_service=True
    userdata.transfer_attempted = True
    userdata.transfer_successful = True

    # Play transfer message ONLY when within business hours
    speech_handle = await session.say(
        TRANSFER_CONNECTING_MESSAGE,
        allow_interruptions=False
    )
    await speech_handle

    # Within business hours - Call finish_call to get DID number and post initial lead data
    logger.info("Within business hours - calling finish_call to get DID number...")
    job_ctx = get_job_context()
    supervisor_number = None

    if hasattr(job_ctx, 'finish_call_func') and job_ctx.finish_call_func:
        try:
            response = await job_ctx.finish_call_func()
            logger.info(f"finish_call response: {response}")
            

            # Extract DID number from response
            if "result" in response:
                result = response["result"]
                did_number = result.get("did")
                if did_number:
                    supervisor_number = did_number
                    logger.info(f"✅ Extracted supervisor DID from API: {supervisor_number}")
                else:
                    logger.warning(f"DID is None or not present in API response. Result: {result}")
            else:
                logger.warning("No valid response from finish_call, will use env variable fallback")
        except Exception as e:
            logger.error(f"Error calling finish_call to get DID: {e}")

    # Fallback to environment variable if DID not obtained
    if not supervisor_number:
        supervisor_number = SUPERVISOR_PHONE_NUMBER
        logger.warning(f"Using fallback supervisor number from env: {supervisor_number}")

    # Within business hours - build summary and attempt transfer
    # Build comprehensive summary for licensed agent
    summary_lines = []

    # Customer identity
    name = f"{userdata.customer_first_name or ''} {userdata.customer_last_name or ''}".strip()
    if name:
        summary_lines.append(f"Customer: {name}")

    # Contact info
    phone = userdata.customer_phone or userdata.customer_ani or "Not provided"
    summary_lines.append(f"Phone: {phone}")

    # Location
    if userdata.customer_zip:
        location = f"ZIP {userdata.customer_zip}"
        if userdata.customer_state:
            location += f", {userdata.customer_state}"
            if userdata.customer_state_valid is False:
                location += " (not serviceable)"
        summary_lines.append(f"Location: {location}")

    # Customer needs
    if userdata.need_choice:
        interest_map = {
            "lower_costs": "lower healthcare costs",
            "allowances": "allowances/flex spending",
            "coverage": "dental/vision coverage",
            "multiple": "multiple benefits"
        }
        interest = interest_map.get(userdata.need_choice, userdata.need_choice)
        summary_lines.append(f"Interested in: {interest}")

    # Medicare status
    summary_lines.append("Medicare A & B: eligible")

    # Consents
    summary_lines.append(f"SOA consent: {'yes' if userdata.customer_recording_consent else 'no'}")
    summary_lines.append(f"TCPA consent: {'yes' if userdata.customer_tcpa_consent else 'no'}")

    # Campaign tracking
    if userdata.client_campaign:
        summary_lines.append(f"Campaign: {userdata.client_campaign}")

    summary = ". ".join(summary_lines) + "."
    logger.info(f"Transfer summary: {summary}")

    # Store transfer context
    session.transfer_context = {
        'is_auto_transfer': True,
        'summary': summary
    }

    # Set call ending reason
    userdata.call_ending_reason = "Call finished successfully - warm transfer initiated"

    # Trigger warm transfer if session manager is available
    if hasattr(session, 'session_manager') and session.session_manager:
        try:
            # Update SessionManager with dynamic supervisor number
            logger.info(f"Updating SessionManager supervisor_contact to: {supervisor_number}")
            session.session_manager.supervisor_contact = supervisor_number

            await session.session_manager.start_transfer(conversation_summary=summary)
            return "Initiating warm transfer to licensed agent"
        except Exception as e:
            logger.error(f"Warm transfer failed: {e}")
            # Fallback to callback message (script line 186-192)
            
            await session.say(
                TRANSFER_FAILED_MESSAGE,
                allow_interruptions=False
            )
            userdata.call_ending_reason = "Transfer attempted - licensed agent unavailable"
            job_ctx = get_job_context()
            try:
                if job_ctx and job_ctx.room:
                    await asyncio.sleep(2.0)
                    await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                        room=job_ctx.room.name
                    ))
            except Exception as e:
                logger.error(f"Failed to delete room: {e}")
            return ""
    else:
        logger.warning("SessionManager not available for warm transfer")

        userdata.transfer_customer_service=True
        userdata.transfer_attempted = True
        userdata.transfer_successful = True
        logger.info("Transfer initiated - no session manager ")

        await session.say(
            NO_SESSION_MANAGER_MESSAGE,
            allow_interruptions=False
        )
        userdata.call_ending_reason = "Transfer requested - no session manager available"
        job_ctx = get_job_context()
        try:
            if job_ctx and job_ctx.room:
                await asyncio.sleep(2.0)
                await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                    room=job_ctx.room.name
                ))
        except Exception as e:
            logger.error(f"Failed to delete room: {e}")
        return ""

@function_tool()
async def on_transfer_declined(context: RunContext_T):
    """Transfer declined - go to courtesy close"""
    logger.info("Transfer permission declined")
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("courtesyclose")