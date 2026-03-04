import logging
import asyncio
import time
from dataclasses import dataclass, field
from typing import Annotated, Optional
from uuid import uuid4
import yaml
from dotenv import load_dotenv
from pydantic import Field
from livekit import agents,rtc
from livekit.agents import JobContext, WorkerOptions, cli, llm, get_job_context
from livekit.agents.llm import function_tool
from livekit.agents.voice import Agent, AgentSession, RunContext
from livekit.agents.voice.room_io import RoomInputOptions
from livekit.plugins import cartesia, deepgram, openai, silero,noise_cancellation,azure
from livekit import api
import pgeocode
import aiohttp  # For making async HTTP requests  
from datetime import datetime
import json
import os
from livekit.agents import ConversationItemAddedEvent, UserStateChangedEvent, UserInputTranscribedEvent, AgentStateChangedEvent
# from livekit.plugins.turn_detector.multilingual import MultilingualModel
from livekit.agents.voice.events import  ErrorEvent
from pathlib import Path
from llama_index.core import (
    SimpleDirectoryReader,
    StorageContext,
    VectorStoreIndex,
    load_index_from_storage
   
)
from livekit.api.room_service import CreateRoomRequest
from livekit.agents import llm, stt, tts
from livekit.agents.stt.fallback_adapter import AvailabilityChangedEvent
from livekit.agents.tts.fallback_adapter import AvailabilityChangedEvent
from livekit.agents.voice import MetricsCollectedEvent
from livekit.agents import metrics
from livekit.agents import BackgroundAudioPlayer, AudioConfig, BuiltinAudioClip
import pandas as pd
import phonenumbers
from phonenumbers import PhoneNumberMatcher, PhoneNumberFormat, Leniency
import re
import pytz
from datetime import datetime, timezone

# from livekit.plugins import noise_cancellation

logger = logging.getLogger("mutual-qualifier")
logger.setLevel(logging.INFO)

# Only load .env file in non-production environments
ENV = os.getenv("ENVIRONMENT", "development").lower()
if ENV != "production":
    load_dotenv(override=True)
    logger.info(f"Loaded environment variables from .env file (ENVIRONMENT={ENV})")
else:
    logger.info("Running in production mode, using container environment variables")

COLD_TRANSFER_TRUNK = os.getenv("COLD_TRANSFER_TRUNK")
COLD_TRANSFER_NUMBER = os.getenv("COLD_TRANSFER_NUMBER")

# Warm transfer configuration
SIP_TRUNK_ID = os.getenv("LIVEKIT_SIP_OUTBOUND_TRUNK")  # SIP trunk for outbound calls
SUPERVISOR_PHONE_NUMBER = os.getenv("LIVEKIT_SUPERVISOR_PHONE_NUMBER")  # Supervisor phone number
AGENT_ANSWER_TIMEOUT = int(os.getenv("AGENT_ANSWER_TIMEOUT", "28"))  # Timeout in seconds for agent to answer
_supervisor_identity = "supervisor-sip"

# Status enums for warm transfer
from typing import Literal
SupervisorStatus = Literal["inactive", "summarizing", "merged", "failed"]
CustomerStatus = Literal["active", "escalated", "passive"]

def is_within_business_hours() -> tuple[bool, str]:
    """
    Check if current time is within business hours.
    Returns: (is_open, message)
    """
    try:
        # Get business hours configuration from environment
        working_start = int(os.getenv("WORKING_HOURS_START", "9"))
        working_end = int(os.getenv("WORKING_HOURS_END", "21"))
        working_timezone = os.getenv("WORKING_TIMEZONE", "US/Eastern")

        logger.info(f"working start time: {working_start}")
        logger.info(f"working end time: {working_end}")

        # Get current time in the working timezone
        tz = pytz.timezone(working_timezone)
        logger.info(f"working timezone: {tz}")
        current_time = datetime.now(tz)
        logger.info(f"current time: {current_time}")
        current_hour = current_time.hour
        logger.info(f"current hour: {current_hour}")

        # Helper function to convert 24-hour to 12-hour format
        def format_12hour(hour_24):
            if hour_24 == 0:
                return "12:00 AM"
            elif hour_24 < 12:
                return f"{hour_24}:00 AM"
            elif hour_24 == 12:
                return "12:00 PM"
            else:
                return f"{hour_24 - 12}:00 PM"
            
        start_12h = format_12hour(working_start)
        end_12h = format_12hour(working_end)

        # Check if within working hours
        if working_start <= current_hour < working_end:
            return True, f"within business hours ({start_12h} - {end_12h} {working_timezone})"
        else:
            # Format the message about when agents are available
            return False, f"Our licensed agents are available from {start_12h} to {end_12h} {working_timezone}. "

    except Exception as e:
        logger.error(f"Error checking business hours: {e}")
        # Default to allowing transfer if there's an error
        return True, "business hours check unavailable"

def check_retry(userdata, field_name: str, max_retries: int = 3) -> bool:
    if userdata.retry_field != field_name:
        userdata.retry_field = field_name
        userdata.retry_count = 0
    
    if userdata.retry_count >= max_retries:
        userdata.retry_count = 0
        userdata.retry_field = None
        return True  # Give up
    return False  # Keep trying

@dataclass
class UserData:
    customer_first_name: Optional[str] = None
    customer_last_name: Optional[str] = None
  
    customer_phone: Optional[str] = None
    customer_transcript_phone: Optional[str] = None
    customer_update_phone_number: Optional[bool] = None
    customer_update_address : Optional[bool] = None
    customer_update_email : Optional[bool] = None
    customer_update_gender: Optional[bool] = None
    customer_update_dob: Optional[bool] = None

    customer_intent_savecall_flow: Optional[bool] = None

    customer_ani: Optional[str] = None
    customer_zip: Optional[str] = None
    customer_update_zipcode: Optional[str] = None

    customer_state:Optional[str] = None
    customer_state_valid: Optional[bool] = None
    customer_recording_consent: Optional[bool] = None
    customer_tcpa_consent: Optional[bool] = None
    customer_valid_age: Optional[bool] = None
    customer_intent: Optional[bool] = None
    client_tfn: Optional[str] = None
    client_campaign: Optional[str] = None

    customer_update_name_flow: Optional[bool] = None

    need_choice: Optional[str] = None
    # pending: Optional[str] = None
    customer_recording_revocation_flow: Optional[bool] = None
    
    agents: dict[str, Agent] = field(default_factory=dict)
    prev_agent: Optional[Agent] = None
    transfer_attempted: Optional[bool] = False
    transfer_successful: Optional[bool] = False
    business_hours: Optional[bool] = None
    genesys_conversation_id: Optional[str] = None
    afid: Optional[str] = None
    call_date: Optional[str] = None
    customer_soa_consent: Optional[bool] = None   
    customer_medicare_eligibility: Optional[bool] = None 
    customer_date_of_birth: Optional[str] = None  # Format: YYYY-MM-DD
    customer_gender: Optional[str] = None  # M/F/U
    customer_street_address: Optional[str] = None
    customer_city: Optional[str] = None
    customer_email: Optional[str] = None
    invoca_call_id: Optional[str] = None  # From SIP headers
    environment: Optional[str] = None  # From SIP headers (PROD/QA/etc)
    call_ending_reason: Optional[str] = None
    call_end_stage: Optional[str] = None
    transfer_customer_service: Optional[bool] = False
    language: Optional[str] = None  # english / spanish
    customer_calling_for_self: Optional[bool] = None
    retry_count: int = 0
    retry_field: str = None
    zip_retry_count: Optional[int] = 0
    dob_retry_count: Optional[int] = 0
    customer_name_refusal_count: Optional[int] = 0
    customer_name_invalid_count: Optional[int] = 0
    zip_incorrect_count: Optional[int] = 0
    twilio_call_sid: Optional[str] = None
    ai_number: Optional[str] = None
    ai_name: Optional[str] = "COL Qualifier"
    customer_tcpa_authorization: Optional[bool] = None
    pending_offtrack_confirmation : Optional[bool] = None
    zip_confirmed: Optional[bool] = None


    

    

    def summarize(self) -> str:
        """Updated summarize method to include all new fields"""
        data = {
            # Customer Identity
            "customer_first_name": self.customer_first_name or "unknown",
            "customer_last_name": self.customer_last_name or "unknown",
            "customer_phone": self.customer_phone or "unknown",
            # "customer_transcript_phone": self.customer_transcript_phone or "unknown",
            "customer_ani": self.customer_ani or "unknown",
            
            # Customer Location
            "customer_zip": self.customer_zip or "unknown",
            "customer_state": self.customer_state or "unknown",
            "customer_street_address": self.customer_street_address or "unknown",
            "customer_city": self.customer_city or "unknown",
            
            # Customer Details - NEW FIELDS
            "customer_date_of_birth": self.customer_date_of_birth or "unknown",
            "customer_gender": self.customer_gender,
            "customer_email": self.customer_email or "unknown",
            
            # Validation Flags
            "customer_state_valid": self.customer_state_valid if self.customer_state_valid is not None else None,
            "customer_valid_age": self.customer_valid_age if self.customer_valid_age is not None else None,
             # Calculated field
            
            # Consent Flags
            "customer_recording_consent": self.customer_recording_consent or False,
            "customer_tcpa_consent": self.customer_tcpa_consent if self.customer_tcpa_consent is not None else None,
            # "customer_soa_consent": self.customer_soa_consent or False,
            # "customer_medicare_eligibility": self.customer_medicare_eligibility or False,
            
            # Customer Intent
            # "customer_intent": self.customer_intent or False,
            
            # Campaign Tracking
            "client_tfn": self.client_tfn or "unknown",
            "client_campaign": self.client_campaign or "COL",
            "genesys_conversation_id": self.genesys_conversation_id or "unknown",
            "invoca_call_id": self.invoca_call_id or "unknown",  # NEW
            "afid": self.afid or "unknown",
            "environment": self.environment or "unknown",  # NEW
            
            # Call Metadata
            "call_date": self.call_date or "unknown",
            "call_ending_reason": self.call_ending_reason or "unknown",  # NEW
            "call_end_stage": self.call_end_stage or "unknown",  # NEW
            
            # Transfer Status
            "transfer_attempted": self.transfer_attempted or False,
           
            "transfer_customer_service": self.transfer_customer_service or False,  # NEW
            "business_hours": self.business_hours if self.business_hours is not None else False,
            "customer_calling_for_self": self.customer_calling_for_self,

            "twilio_call_sid": self.twilio_call_sid or "unknown",
            "ai_number": self.ai_number or "unknown",
            "ai_name": self.ai_name or "COL Qualifier",
            "customer_tcpa_authorization": self.customer_tcpa_authorization if self.customer_tcpa_authorization is not None else None

        }
        
        return json.dumps(data)



RunContext_T = RunContext[UserData]

# Import shared tools that are needed by BaseAgent
from agents.shared.tools.common_tools import (
    other_language_detected, 
    update_contact_information,
    revoke_recording_consent, 
    reenter_contact_name_details,
    query_rag,
    get_faq_instructions,
    update_zip,
    update_date_of_birth, 
    update_gender,
    update_address,
    update_email
)

class SessionManager:
    """
    Helper class to orchestrate the warm transfer session flow
    """

    def __init__(
        self,
        *,
        ctx: JobContext,
        customer_room: rtc.Room,
        customer_session: AgentSession,
        supervisor_contact: str,
        lkapi: api.LiveKitAPI,
    ):
        self.ctx = ctx
        self.customer_session = customer_session
        self.customer_room = customer_room
        self.background_audio = BackgroundAudioPlayer()
        self.hold_audio_handle = None

        self.supervisor_session = None
        self.supervisor_room = None
        self.supervisor_contact = supervisor_contact
        self.lkapi = lkapi

        self.customer_status: CustomerStatus = "active"
        self.supervisor_status: SupervisorStatus = "inactive"

    async def start(self) -> None:
        await self.background_audio.start(
            room=self.customer_room, agent_session=self.customer_session
        )

    async def start_transfer(self, conversation_summary: str = None):
        if self.customer_status != "active":
            return

        self.customer_status = "escalated"

        # Stop the silence monitor to prevent call termination during transfer
        if hasattr(self.ctx, 'monitor_task') and self.ctx.monitor_task:
            logger.info("Cancelling silence monitor for warm transfer")
            self.ctx.monitor_task.cancel()
            self.ctx.monitor_task = None

        # Put customer on hold with music
        self.start_hold()

        try:
            # Create a new room for supervisor
            supervisor_room_name = self.customer_room.name + "-supervisor-warm_transfer"
            self.supervisor_room = rtc.Room()
            token = (
                api.AccessToken()
                .with_identity("summary-agent")
                .with_grants(
                    api.VideoGrants(
                        room_join=True,
                        room=supervisor_room_name,
                        can_update_own_metadata=True,
                        can_publish=True,
                        can_subscribe=True,
                    )
                )
            )

            logger.info(f"Connecting to supervisor room {supervisor_room_name}")

            await self.supervisor_room.connect(os.getenv("LIVEKIT_URL"), token.to_jwt())
            self.supervisor_room.on("disconnected", self.on_supervisor_room_close)

            # Create supervisor session with same TTS/STT/LLM providers
            # Use fallback adapter for STT to match main session
            supervisor_stt = stt.FallbackAdapter([
                deepgram.STT(
                    model="nova-3",
                    language="multi",
                    profanity_filter=True,
                    mip_opt_out=True,
                    interim_results=True,
                    smart_format=True,
                    punctuate=True,
                    numerals=True,
                    endpointing_ms=500,
                ),
                azure.STT()
            ])

            supervisor_tts = tts.FallbackAdapter([
                deepgram.TTS(
                    model="aura-2-thalia-en",
                    mip_opt_out=True,
                ),
                azure.TTS(
                    speech_region="eastus2"
                ),
            ])

            self.supervisor_session = AgentSession(
                vad=silero.VAD.load(),
                llm=openai.LLM.with_azure(
                    model="gpt-4o",
                    azure_deployment="gpt-4o/",
                    api_version="2025-01-01-preview",
                    temperature=0.3,
                    tool_choice="auto"
                ),
                stt=supervisor_stt,
                tts=supervisor_tts,
            )

            # Create supervisor agent with conversation history
            supervisor_agent = SupervisorAgent(
                prev_ctx=self.customer_session.history,
                userdata=self.customer_session.userdata,
                summary=conversation_summary
            )
            supervisor_agent.session_manager = self

            await self.supervisor_session.start(
                agent=supervisor_agent,
                room=self.supervisor_room,
                room_input_options=RoomInputOptions(
                    close_on_disconnect=True,
                ),
                record=False,  # Disable LiveKit recording for supervisor session
            )

            # Dial the supervisor with customer's number as Caller ID (ANI)
            # This is CRITICAL: Send customer's phone number AS the caller ID so
            # the client's system can recognize and auto-pull lead data
            userdata = self.customer_session.userdata
            customer_number = userdata.customer_phone or userdata.customer_ani or ""
            customer_zipcode = userdata.customer_zip or userdata.customer_update_zipcode or ""
            # Get conversation ID and Invoca CRI ID for transfer metadata
            conversation_id = userdata.genesys_conversation_id or ""
            invoca_crid = userdata.invoca_call_id or ""

            # Ensure customer number is in E.164 format (required by SIP trunk)
            # If it's a 10-digit US number, add +1 prefix
            if customer_number and not customer_number.startswith('+'):
                if len(customer_number) == 10:
                    customer_number = f"+1{customer_number}"
                else:
                    # Assume it's a US number if no country code
                    customer_number = f"+{customer_number}"

            logger.info(f"Dialing supervisor with customer number as Caller ID: {customer_number}")
            logger.info(f"Supervisor destination: {self.supervisor_contact}")
            logger.info(f"Customer zipcode for SIP header: {customer_zipcode}")
            logger.info(f"Conversation ID for SIP header: {conversation_id}")
            logger.info(f"Invoca CRID for SIP header: {invoca_crid}")

            # DATA-15127: Single x-User-to-User header with ASCII encoding
            # Removed User-to-User (hex) and x-User-to-User-ASCII headers per requirement
            # Always send the header, even if zipcode is empty
            sip_headers = {
                "x-User-to-User": f"zipcode:{customer_zipcode}^conversationid:{conversation_id}^invocacrid:{invoca_crid};encoding=ascii"
            }

            logger.info(f"SIP headers for transfer: {sip_headers}") 
            # Dial the supervisor
            # sip_call_to = destination phone number (supervisor)
            # sip_number = caller ID (customer's number - will show on agent's phone)
            await self.lkapi.sip.create_sip_participant(
                api.CreateSIPParticipantRequest(
                    sip_trunk_id=SIP_TRUNK_ID,
                    sip_call_to=self.supervisor_contact,  # Destination: supervisor's phone
                    sip_number=customer_number,  # Caller ID: customer's phone number
                    room_name=supervisor_room_name,
                    participant_identity=_supervisor_identity,
                    wait_until_answered=True,
                    headers=sip_headers,  # Pass zipcode in User-To-User header for Genesys
                )
            )
            self.supervisor_status = "summarizing"

            # Start timeout monitor for agent answer detection
            # If no human agent answers within configured timeout, fail the transfer
            # Store the task so it can be cancelled when agent is detected
            self.timeout_task = asyncio.create_task(self._monitor_agent_answer_timeout())

        except Exception as e:
            logger.exception(f"Could not start transfer: {e}")
            self.customer_status = "active"
            await self.set_supervisor_failed()

    async def _monitor_agent_answer_timeout(self):
        """Monitor for agent answer timeout if no human agent answers.

        Per client requirements:
        - Wait for configured timeout period (default 28 seconds) for human agent to answer
        - If SupervisorAgent doesn't detect human agent within timeout, fail the transfer
        - Post lead data with transfer_attempted=True, transfer_successful=True
        """
        try:
            logger.info(f"Starting {AGENT_ANSWER_TIMEOUT}-second agent answer timeout monitor")

            await asyncio.sleep(AGENT_ANSWER_TIMEOUT)

            # Check if agent was detected during timeout period
            if self.supervisor_status == "summarizing":
                # Still in summarizing state means no agent detected (merge would change status)
                logger.warning(f"⏰ AGENT ANSWER TIMEOUT - No human agent answered within {AGENT_ANSWER_TIMEOUT} seconds")
           
                # Mark transfer as attempted but unsuccessful
                userdata = self.customer_session.userdata
                userdata.transfer_customer_service=True
                userdata.transfer_attempted = True
                userdata.transfer_successful = True
                userdata.business_hours = True

                # Call finish_call to post lead data with timeout status
                job_ctx = get_job_context()
                logger.info("Calling finish_call for failed transfer (timeout)...")
                if hasattr(job_ctx, 'finish_call_func') and job_ctx.finish_call_func:
                    try:
                        await job_ctx.finish_call_func()
                    except Exception as e:
                        logger.error(f"Error calling finish_call on timeout: {e}")

                # Fail the transfer
                await self.set_supervisor_failed()

        except asyncio.CancelledError:
            logger.info("Agent answer timeout monitor cancelled (agent answered in time)")
        except Exception as e:
            logger.error(f"Error in agent answer timeout monitor: {e}")

    def on_supervisor_room_close(self, reason: rtc.DisconnectReason):
        asyncio.create_task(self.set_supervisor_failed())

    def on_customer_participant_disconnected(self, participant: rtc.RemoteParticipant):
        # Skip if it's an agent disconnecting (like the bot itself)
        if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
            logger.debug(f"Agent disconnected (ignoring): {participant.identity}")
            return

        # After warm transfer is complete and bot has left, we have 2 human participants
        # If EITHER disconnects, the call should end
        logger.info(f"Human participant disconnected after warm transfer: {participant.identity}")
        logger.info(f"Participant type: {participant.kind}, Identity: {participant.identity}")

        # Identify who disconnected
        if participant.identity == _supervisor_identity:
            logger.info("Supervisor hung up - ending call for customer")
        else:
            logger.info("Customer hung up - ending call for supervisor")

        # Remove the event listener immediately to prevent duplicate triggers
        # This is important because both participants disconnecting quickly could trigger this twice
        try:
            self.customer_room.off(
                "participant_disconnected", self.on_customer_participant_disconnected
            )
        except Exception as e:
            logger.warning(f"Error removing disconnect listener: {e}")

        # Delete the room to end the call for all remaining participants
        logger.info("Deleting room to disconnect all participants and end call")
        try:
            # Use asyncio to ensure proper cleanup
            asyncio.create_task(self._async_delete_room())
        except Exception as e:
            logger.error(f"Error creating room deletion task: {e}")
            # Fallback to synchronous deletion
            self.ctx.delete_room()

    async def _async_delete_room(self):
        """Async helper to delete room with proper error handling"""
        try:
            await asyncio.sleep(0.5)  # Small delay to allow final audio to transmit
            self.ctx.delete_room()
            logger.info("Room successfully deleted, call ended")
        except Exception as e:
            logger.error(f"Error deleting room: {e}")

    async def _monitor_room_after_transfer(self):
        """Monitor room after bot disconnects to ensure cleanup when either party hangs up"""
        try:
            logger.info("Starting room monitor for post-transfer cleanup")

            # Wait for bot to disconnect first
            await asyncio.sleep(3.0)  # Give time for bot to disconnect

            # Now use the API to monitor room status
            while True:
                try:
                    # Check room participants via API
                    participants = await self.lkapi.room.list_participants(
                        api.ListParticipantsRequest(room=self.customer_room.name)
                    )

                    # Count human participants (non-agents)
                    # Note: API uses 'AGENT' for participant kind enum
                    human_count = sum(1 for p in participants.participants
                                    if p.kind != api.ParticipantInfo.Kind.AGENT)

                    logger.debug(f"Room monitor: {human_count} human participants in room")

                    # If less than 2 humans, someone disconnected - delete room
                    if human_count < 2:
                        logger.info(f"Only {human_count} human(s) left in room - deleting room")
                        await self.lkapi.room.delete_room(
                            api.DeleteRoomRequest(room=self.customer_room.name)
                        )
                        logger.info("Room deleted after participant disconnection")
                        break

                except Exception as e:
                    # Room might already be deleted
                    logger.info(f"Room monitor: Room may be deleted already: {e}")
                    break

                # Check every 2 seconds
                await asyncio.sleep(2.0)

        except Exception as e:
            logger.error(f"Error in room monitor: {e}")

    async def set_supervisor_failed(self):
        self.supervisor_status = "failed"

        # Mark transfer as attempted but failed
        userdata = self.customer_session.userdata
        userdata.transfer_customer_service=True
        userdata.transfer_attempted = True
        userdata.transfer_successful = False
        userdata.business_hours = True
        userdata.call_ending_reason = "Transfer failed - no agent answer"

        # Call finish_call to post lead data with failed transfer status
        job_ctx = get_job_context()
        logger.info("Calling finish_call for failed transfer (no agent answered or voicemail)...")
        if hasattr(job_ctx, 'finish_call_func') and job_ctx.finish_call_func:
            try:
                await job_ctx.finish_call_func()
            except Exception as e:
                logger.error(f"Error calling finish_call on transfer failure: {e}")

        # Resume customer conversation
        self.stop_hold()

        # Check if this was an auto-transfer or explicit request
        transfer_context = getattr(self.customer_session, 'transfer_context', {})
        is_auto_transfer = transfer_context.get('is_auto_transfer', False)

        # Since we removed mid-call transfers, all transfers are auto-transfers
        # Always end the call on auto-transfer failure
        # Script: "2: No Answer" (lines 186-192)
        await self.customer_session.say(
            "Thanks for your patience. It looks like all agents are with other callers right now. I've forwarded all the information you've provided me, and an agent should be reaching out to you at the contact number provided within one business day. Thank you again for your interest in Colonial Penn Life Insurance. Have a great day!",
            allow_interruptions=False
        )
        # End the call after auto-transfer failure message
        job_ctx = get_job_context()
        if job_ctx:
            userdata = getattr(self.customer_session, 'userdata', None)
            if userdata:
                userdata.call_ending_reason = "Auto-transfer failed - agent callback scheduled"
            try:
                await asyncio.sleep(2.0)  # Give time for message to complete
                logger.error(f"Deleting Supervisor room: {job_ctx.room.name}")
                if job_ctx.room:
                    await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                        room=job_ctx.room.name
                    ))
            except Exception as e:
                logger.error(f"Failed to delete room after auto-transfer failure: {e}")

        if self.supervisor_session:
            await self.supervisor_session.aclose()
            self.supervisor_session = None
            self.ctx.delete_room()
            self.supervisor_session
            try:
                await asyncio.sleep(2.0)  # Give time for message to complete
                logger.error(f"Deleting Supervisor room: {self.supervisor_room.name}")
                if job_ctx.room:
                    await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                        room=self.supervisor_room.name
                    ))
            except Exception as e:
                logger.error(f"Failed to delete room after auto-transfer failure: {e}")

        # logger.info("Deleting Supervisor room to disconnect all participants and end call")
        # try:
        #     # Use asyncio to ensure proper cleanup
        #     asyncio.create_task(self._async_delete_room())
        # except Exception as e:
        #     logger.error(f"Error creating room deletion task: {e}")
        #     # Fallback to synchronous deletion
        #     self.ctx.delete_room()
    # Fix 3: Update merge_calls with better logging and timing
    async def merge_calls(self):
        if self.supervisor_status != "summarizing":
            logger.warning(f"merge_calls called but status is {self.supervisor_status}, not 'summarizing'")
            return

        try:
            logger.info("Starting call merge process")

            # CRITICAL POINT 3: Agent answered successfully - post lead data
            # Mark transfer as successful BEFORE merging calls
            userdata = self.customer_session.userdata
            userdata.transfer_customer_service=True
            userdata.transfer_attempted = True
            userdata.transfer_successful = True
            userdata.business_hours = True

            # Call finish_call to post lead data with successful transfer status
            job_ctx = get_job_context()
            logger.info("Calling finish_call for successful transfer (agent answered)...")
            if hasattr(job_ctx, 'finish_call_func') and job_ctx.finish_call_func:
                try:
                    await job_ctx.finish_call_func()
                except Exception as e:
                    logger.error(f"Error calling finish_call on successful transfer: {e}")

            # Stop caring about supervisor room disconnection
            self.supervisor_room.off("disconnected", self.on_supervisor_room_close)

            # Move supervisor to customer room
            logger.info("Moving supervisor to customer room")
            await self.lkapi.room.move_participant(
                api.MoveParticipantRequest(
                    room=self.supervisor_room.name,
                    identity=_supervisor_identity,
                    destination_room=self.customer_room.name,
                )
            )
            
            logger.info("Supervisor moved - waiting 3 seconds for connection to stabilize")
            # CRITICAL: Wait for supervisor to fully establish in customer room
            # await asyncio.sleep(3.0)

            # Stop hold music
            logger.info("Stopping hold music")
            self.stop_hold()

            # Set up disconnect monitoring
            logger.info("Setting up participant disconnect monitoring")
            self.customer_room.on(
                "participant_disconnected", self.on_customer_participant_disconnected
            )

            # Script lines 179-181: Final message to both parties after merge
            logger.info("Delivering goodbye message to both parties")
            await self.customer_session.say(
                "Great - we should all be in one call now. I will be dropping off now. Thank you",
                allow_interruptions=False
            )

            # Script line 183: Disposition the call - goodbye message delivered
            logger.info("Call merge complete - goodbye message delivered")

            # Disable bot audio
            try:
                logger.info("Disabling bot audio")
                self.customer_session.input.set_audio_enabled(False)
                self.customer_session.output.set_audio_enabled(False)
            except Exception as e:
                logger.warning(f"Error disabling agent session: {e}")

            # # Disconnect bot from room
            # logger.info("Disconnecting bot from customer room")
            # if self.customer_room and self.customer_room.connection_state == rtc.ConnectionState.CONN_CONNECTED:
            #     await self.customer_room.disconnect()
            #     logger.info("Bot successfully disconnected")

            # Close sessions
            logger.info("Closing agent sessions")
            #await self.customer_session.aclose()

            if self.supervisor_session:
                await self.supervisor_session.aclose()
                self.supervisor_session = None

            logger.info("Call merge completed successfully")
            
        except Exception as e:
            logger.exception(f"Error during call merge: {e}")
            await self.set_supervisor_failed()

    def stop_hold(self):
        if self.hold_audio_handle:
            self.hold_audio_handle.stop()
            self.hold_audio_handle = None

        self.customer_session.input.set_audio_enabled(True)
        self.customer_session.output.set_audio_enabled(True)

    def start_hold(self):
        self.customer_session.input.set_audio_enabled(False)
        self.customer_session.output.set_audio_enabled(False)

        # Play hold music if file exists
        try:
            self.hold_audio_handle = self.background_audio.play(
                AudioConfig("hold_music.mp3", volume=0.8),
                loop=True,
            )
        except Exception:
            logger.warning("Hold music file not found, playing silence")



# common functions

# check if storage already exists

# Use a local embedding model instead of OpenAI
#Settings.embed_model = HuggingFaceEmbedding(model_name="BAAI/bge-small-en-v1.5")





@function_tool
async def other_language_detected(query: str,context: RunContext) -> str:
    """Called when a language other than English detected.
    End the Call"""
    logger.info(f"=== other_language_detected function called with query: {query}")
    try:

        # Check if input is too short to reliably detect language
        # Proper names or very short responses should not trigger language detection
        logger.info(f"Language detection input: {query}")
        if len(query.strip().split()) <= 3:
            return "Input too short for reliable language detection. Continuing conversation in English."

        # Call Azure Language Detection API to confirm language
        await context.session.say("Please wait for a minute")
        azure_detected_language = None
        detected_iso_code = None
        confidence = 0.0
        try:
            # Get Azure Language Service credentials from environment
            language_key = os.getenv("AZURE_LANGUAGE_KEY")
            language_endpoint = os.getenv("AZURE_LANGUAGE_ENDPOINT", "https://api.cognitive.microsofttranslator.com")
            logger.info(f"language key: {language_key}")
            logger.info(f"language_endpoint: {language_endpoint}")
            # Prepare request for Azure Language Detection
            headers = {
                "Ocp-Apim-Subscription-Key": language_key,
                "Content-Type": "application/json"
            }

            # Prepare the data payload
            data = {
                "kind": "LanguageDetection",
                "analysisInput": {"documents": [{"id": "1", "text": query}]}
            }

            # Make async request to Azure Language Detection
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"{language_endpoint}/language/:analyze-text?api-version=2024-11-15-preview",
                    headers=headers,
                    json=data
                ) as response:
                    # 1. HTTP status code
                    status_code = response.status
                    print("status_code",status_code)

                    # 2. Parse the JSON payload
                    json_body = await response.json()
                    print("json_body",json_body)

                    # 3. Extract the single document result
                    docs = json_body.get("results", {}).get("documents", [])
                    doc = docs[0]
                    print("doc",doc)

                    # 4. Pull out ISO code & confidence
                    azure_detected_language  = doc["detectedLanguage"]["name"]
                    detected_iso_code   = doc["detectedLanguage"]["iso6391Name"]
                    print("detected_iso_code: ============",detected_iso_code)
                    confidence = doc["detectedLanguage"]["confidenceScore"]


        except Exception as e:
            logger.error(f"Error in Azure language detection: {e}")

        # Only end call if Azure confirms non-English language or Azure call failed
        # if detected_iso_code is None or detected_iso_code != "en":
        if detected_iso_code and detected_iso_code != "en" and confidence > 0.6:

            userdata: UserData = context.userdata
            userdata.prev_agent = context.session.current_agent

            # Import AgentRegistry to get the LanguageConfirmationAgent
            from agents.registry import AgentRegistry
            return AgentRegistry.get_agent("languageconfirmationagent")

        return f"Language check passed. Continuing in English. Detected {azure_detected_language}."
    except Exception as e:
        logger.error(f"Error in language detection fallback: {e}")
        return f"Language detection error: {str(e)}"
    





@function_tool()
async def update_intent(
    intent: Annotated[bool, Field(description="The customer's intent that they are calling about Insurance option.")],
    context: RunContext_T,
) -> str:
    """Called when the user confirms their  intent that they are  calling about Insurance options.
    """
    print("In update Intent")
    userdata = context.userdata
    userdata.customer_intent = intent
    return f"The intent is updated to {intent}"

@function_tool()
async def update_valid_age(
    age_valid: Annotated[bool, Field(description="Whether the customer's age is valid")],
    context: RunContext_T,
) -> str:
    """Called when the user confirms their  Age is between  45 and 85 .
   """
    userdata = context.userdata
    userdata.customer_valid_age = age_valid
    return f"The age is updated to {age_valid}"




# @function_tool()
# async def update_zip(
#     zip: Annotated[str, Field(description="The customer's zip code")],
#     context: RunContext_T,
# ) -> str:
#     """Called when the user provides their Zip Code.
#     """
#     userdata = context.userdata
#     userdata.customer_zip = zip
#     nomi = pgeocode.Nominatim('us')
#     location = nomi.query_postal_code(zip)
#     userdata.customer_state  = location.state_code if location is not None else None
#     print(userdata.customer_state )
#     if userdata.customer_state not in ["MT","PR","CT"]:
#         userdata.customer_state_valid = True
#     else: 
#         userdata.customer_state_valid = False
        
#     return f"The zip code is updated to {zip}"


@function_tool()
async def update_zip(
    zip: Annotated[str, Field(description="The customer's zip code")],
    context: RunContext_T,
) -> str:
    """Called when the user provides their Zip Code."""
    user_message = zip.strip()

    # Clean up input
    cleaned_text = re.sub(r'[,\-\.\(\)\s]+', '', user_message)

    # Extract 5-digit ZIP
    FIVE_DIGIT_RE = re.compile(r"(?<!\d)\d{5}(?!\d)")
    zip_match = FIVE_DIGIT_RE.search(cleaned_text)
    if not zip_match:
        return "I couldn't find a valid 5-digit zip code in your response. Please provide your zip code again."

    zip_code = zip_match.group(0)
    userdata = context.userdata

    # Always update ZIP and related state info
    userdata.customer_zip = zip_code
    nomi = pgeocode.Nominatim('us')
    location = nomi.query_postal_code(zip_code)
    userdata.customer_state = str(location.state_code) if not pd.isna(location.state_code) else None
    logger.info(f"customer state: {userdata.customer_state}")

    if userdata.customer_state and userdata.customer_state not in ["NY", "ME", "PR", "VI"]:
        userdata.customer_state_valid = True
    else:
        userdata.customer_state_valid = False

    return f"The zip code is updated to {zip_code}"

# @function_tool()
# async def update_zip(
#     zip: Annotated[str, Field(description="The customer's zip code")],
#     context: RunContext_T,
# ) -> str:
#     """Called when the user provides their Zip Code.
#     """
#     user_message = zip.strip()

#     # Remove spaces between digits (e.g., "2 0 1 2" -> "2012")
#     cleaned_text = re.sub(r'(?<=\d)\s+(?=\d)', '', user_message)

#     # Remove common delimiters and whitespace
#     cleaned_text = re.sub(r'[,\-\.\(\)\s]+', '', cleaned_text)

#     userdata = context.userdata
#     if not userdata.customer_zip:
    
#         FIVE_DIGIT_RE = re.compile(r"(?<!\d)\d{5}(?!\d)")
#         zip_match = FIVE_DIGIT_RE.search(cleaned_text)
#         if zip_match:
#             zip_code = zip_match.group(0)
#             userdata.customer_zip = zip_code
#             nomi = pgeocode.Nominatim('us')
#             location = nomi.query_postal_code(zip_code)
#             userdata.customer_state  = str(location.state_code) if not pd.isna(location.state_code) else None
#             print(userdata.customer_state)
#             logger.info(f"customer state: {userdata.customer_state}")
#             if userdata.customer_state and userdata.customer_state not in ["MT","PR","CT"]:
#                 userdata.customer_state_valid = True
#             else:
#                 userdata.customer_state_valid = False

#             return f"The zip code is updated to {zip_code}"
        
#         else:
#             # No valid ZIP code pattern found
#             return "I couldn't find a valid 5-digit zip code in your response. Please provide your zip code again."

#     else:
#         # ZIP code already exists
#         return f"ZIP code is already set to {userdata.customer_zip}"

         
@function_tool()
async def reconfirm_intent(context: RunContext_T):
    """Called when a user initially denies intent. This sets the flag to enter the save intent flow."""
    context.userdata.prev_agent = context.session.current_agent
    context.userdata.customer_intent_savecall_flow = True
    # Import AgentRegistry to get the SaveIntentQualifier
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("saveintentqualifier")





# This function is now only for internal auto-transfer use, not exposed as a tool
async def transfer_to_human(context: RunContext_T, is_auto_transfer: bool = True):
    """Internal function for auto-transfer after TCPA consent.
    Only used for automatic transfers, not for explicit customer requests.

    Args:
        context: The run context
        is_auto_transfer: Always True now (kept for compatibility)
    """
    userdata = context.userdata
    session = context.session

    # Check if a transfer was already attempted and failed
    if hasattr(userdata, 'transfer_failed') and userdata.transfer_failed:
        return ""

    # Check if we're within business hours
    is_open, hours_message = is_within_business_hours()

    # Log the transfer request
    logger.info(f"Auto-transfer initiated after TCPA consent at stage: {userdata.call_end_stage}")
    logger.info(f"Business hours check: {hours_message}")

    # Build simple but comprehensive summary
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
    
    # What they want
    if userdata.need_choice:
        interest_map = {
            "lower_costs": "lower costs",
            "allowances": "allowances/flex spending",
            "coverage": "dental/vision coverage",
            "multiple": "multiple benefits"
        }
        interest = interest_map.get(userdata.need_choice, userdata.need_choice)
        summary_lines.append(f"Interested in: {interest}")
    
    # Medicare status
    summary_lines.append("Medicare A & B: eligible")
    
    # Consents
    summary_lines.append(f"Recording consent: {'yes' if userdata.customer_recording_consent else 'no'}")
    summary_lines.append(f"TCPA consent: {'yes' if userdata.customer_tcpa_consent else 'no'}")
    
    # Campaign tracking
    if userdata.client_campaign:
        summary_lines.append(f"Campaign: {userdata.client_campaign}")
    
    # Join with line breaks for readability
    summary = ". ".join(summary_lines) + "."
    
    logger.info(f"Transfer summary: {summary}")

    # Handle based on business hours
    if not is_open:
        await session.say(
            f"Thank you for providing all your information. {hours_message}"
            "A licensed insurance agent will contact you during business hours. "
            "We appreciate your interest in Medicare Advantage plans.",
            allow_interruptions=False
        )
        userdata.call_ending_reason = "Auto-transfer completed - agent callback scheduled (after hours)"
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

    # Within business hours - attempt transfer
    await session.say(
        "Let me get my co-worker who is a licensed insurance agent on the phone with us, "
        "so they can discuss your Medicare Advantage options and see if you can "
        f"{userdata.need_choice or 'get the right coverage'}",
        allow_interruptions=False
    )

    # Store transfer context
    session.transfer_context = {
        'is_auto_transfer': True,
        'summary': summary
    }

    

    # Trigger warm transfer
    if hasattr(session, 'session_manager') and session.session_manager:
        try:
            await session.session_manager.start_transfer(conversation_summary=summary)
            return "Initiating transfer to human agent"
        except Exception as e:
            logger.error(f"Transfer failed silently: {e}")
            return ""
    else:
        logger.warning("SessionManager not available for warm transfer")
        await session.say(
            "I'll arrange for a licensed insurance agent to call you back as soon as possible. "
            "Thank you for your interest in Medicare Advantage plans.",
            allow_interruptions=False
        )
        userdata.call_ending_reason = "Auto-transfer - no session manager available"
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

@function_tool
async def request_customer_service(context: RunContext_T) -> str:
    """Called when the customer explicitly asks to speak with customer service or a human representative.
    This initiates a cold transfer to customer service.
    """
    logger.info("Customer requested transfer to customer service")
    if hasattr(context.session, "session_manager"):
        context.session.session_manager = None
    userdata = context.userdata
    userdata.transfer_customer_service = True
    userdata.call_ending_reason = "Customer requested customer service transfer"
    
    # Check business hours
    is_open, hours_message = is_within_business_hours()
    
    if not is_open:
        await context.session.say(
            f"I understand you'd like to speak with customer service. {hours_message}"
            "A representative will contact you during business hours. "
            "Thank you for your patience.",
            allow_interruptions=False
        )
        userdata.call_ending_reason = "Customer service transfer - after hours callback scheduled"
        
        # End call after hours
        job_ctx = get_job_context()
        if job_ctx and job_ctx.room:
            await asyncio.sleep(2.0)
            await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                room=job_ctx.room.name
            ))
        return "Transfer scheduled for business hours"
    
    # Within business hours - initiate cold transfer
    await context.session.say(
        "I understand. Let me transfer you to customer service right away. "
        "Please hold while I connect you.",
        allow_interruptions=False
    )
    
    # Perform cold transfer
    await perform_cold_transfer(context)
    
    return "Initiating cold transfer to customer service"


async def perform_cold_transfer(context: RunContext_T):
    """Perform a cold transfer to customer service using SIP REFER.
    
    Cold transfer means:
    1. AI assistant informs customer
    2. AI uses TransferSIPParticipant API to forward the call
    3. Customer is directly connected to customer service
    4. AI disconnects from the call
    """
    userdata = context.userdata
    session = context.session
    
    try:
        # Get customer information for logging
        customer_number = userdata.customer_phone or userdata.customer_ani or ""
        customer_zipcode = userdata.customer_zip or ""
        
        # Ensure phone number is in E.164 format for logging
        if customer_number and not customer_number.startswith('+'):
            if len(customer_number) == 10:
                customer_number = f"+1{customer_number}"
            else:
                customer_number = f"+{customer_number}"
        
        logger.info(f"Cold transfer - Customer number: {customer_number}")
        logger.info(f"Cold transfer - Destination: {SUPERVISOR_PHONE_NUMBER}")
        
        # Mark transfer as attempted
        userdata.transfer_attempted = True
        userdata.business_hours = True
        
        # Post lead data before transfer
        job_ctx = get_job_context()
        if hasattr(job_ctx, 'finish_call_func') and job_ctx.finish_call_func:
            try:
                await job_ctx.finish_call_func()
            except Exception as e:
                logger.error(f"Error posting lead data before cold transfer: {e}")
        
        # Get LiveKit API instance
        lkapi = api.LiveKitAPI()
        
        # Get the SIP participant identity
        # Find the SIP participant in the room
        sip_participant_identity = None
        for participant in job_ctx.room.remote_participants.values():
            if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP:
                sip_participant_identity = participant.identity
                break
        
        if not sip_participant_identity:
            logger.error("No SIP participant found in room")
            raise Exception("No SIP participant found")
        
        logger.info(f"Found SIP participant: {sip_participant_identity}")
        
        # Prepare transfer destination (customer service number)
        # Format: tel:+15105550100 or sip:+15105550100@sip.provider.com
        transfer_to = f"tel:{SUPERVISOR_PHONE_NUMBER}"
        
        logger.info(f"Transferring to: {transfer_to}")
        
        # Perform the cold transfer using TransferSIPParticipant API
        await lkapi.sip.transfer_sip_participant(
            api.TransferSIPParticipantRequest(
                room_name=job_ctx.room.name,
                participant_identity=sip_participant_identity,
                transfer_to=transfer_to,
                play_dialtone=False  # Don't play dialtone during transfer
            )
        )
        
        logger.info("Cold transfer initiated successfully via SIP REFER")
        
        # Mark transfer as successful
        userdata.transfer_successful = True
        
        # The SIP participant will be automatically disconnected from LiveKit
        # and connected to the new destination by the SIP provider
        
        logger.info("Cold transfer completed - caller forwarded to customer service")
        
    except Exception as e:
        logger.error(f"Cold transfer failed: {e}")
        userdata.transfer_successful = False
        
        # Inform customer of failure
        await session.say(
            "I apologize, but I'm unable to complete the transfer right now. "
            "You can reach customer service directly by calling 800-364-4016. "
            "Have a great day.",
            allow_interruptions=False
        )
        
        # End call
        if job_ctx and job_ctx.room:
            await asyncio.sleep(2.0)
            await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                room=job_ctx.room.name
            ))


class BaseAgent(Agent):
    def __init__(self, instructions=None, tools=None, **kwargs):
        # Add common tools to whatever tools are passed in
        all_tools = [other_language_detected,revoke_recording_consent, reenter_contact_name_details,update_contact_information,update_zip,
    update_date_of_birth, 
    update_gender,
    update_address,
    update_email,request_customer_service]
        if tools:
            all_tools.extend(tools)
        super().__init__(instructions=instructions, tools=all_tools, **kwargs)
        
    # DEPRECATED RAG methods - kept for backwards compatibility but unused
    async def process_pending_questions(self, user_input: str = None):
        """DEPRECATED: RAG processing replaced by LLM node interception"""
        logger.warning("process_pending_questions is deprecated - FAQ handling now automatic via LLM node")
        return None
    
    def get_last_user_message(self):
        """DEPRECATED: No longer needed with LLM node interception approach"""
        logger.warning("get_last_user_message is deprecated")
        return None
    
    # LLM Node Interception for FAQ Handling
    async def llm_node(
        self,
        chat_ctx,  
        tools,
        model_settings
    ):
        """Intercept LLM processing to inject FAQ instructions on every turn"""
        try:
            
            # Create enhanced context with FAQ instructions
            enhanced_ctx = chat_ctx.copy()
            
            # Get current user data for FAQ variable substitution
            userdata = getattr(self.session, 'userdata', None)
            if userdata:
                # Inject FAQ instructions as the last system message (highest priority)
                faq_instructions = get_faq_instructions(userdata)
                if faq_instructions:
                    enhanced_ctx.add_message(
                        role="system", 
                        content=faq_instructions
                    )
                    logger.info("✅ FAQ instructions injected into LLM context")
                    logger.debug(f"FAQ instructions length: {len(faq_instructions)} chars")
                else:
                    logger.warning("❌ No FAQ instructions generated")
            else:
                logger.warning("❌ No userdata available for FAQ instructions")
            
            # Process with enhanced context using default LLM node
            from livekit.agents.voice import Agent as VoiceAgent
            async for chunk in VoiceAgent.llm_node(self, enhanced_ctx, tools, model_settings):
                yield chunk
                
        except Exception as e:
            logger.error(f"LLM node interception failed: {e}")
            # Fallback to default processing
            from livekit.agents.voice import Agent as VoiceAgent
            async for chunk in VoiceAgent.llm_node(self, chat_ctx, tools, model_settings):
                yield chunk

    # DEPRECATED: Keep for backwards compatibility but will be removed  
    async def say_with_rag_check(self, message: str, **kwargs):
        """DEPRECATED: FAQ handling now done via LLM node interception"""
        logger.warning("say_with_rag_check is deprecated - FAQ handling now automatic via LLM node")
        await self.session.say(message, **kwargs)

    async def on_enter(self) -> None:
        agent_name = self.__class__.__name__
        logger.info(f"entering task {agent_name}")

        KB_and_language_detection_prompt = """

            **IMPORTANT LANGUAGE INSTRUCTIONS**

            1. If the caller speaks any language other than English use the 'other_language_detected' tool to inform the caller that we only support English.
            2. If the language is not clearly English, call the 'other_language_detected' tool immediately.
            3.**Priority**: Language detection should happen BEFORE any other qualification questions
            4. Ensure that you call the tool **only if you are confident that the speaker is not speaking English**.
            5. The Tool will call A Language detection service which will return the Language detected. The tool will end the call if language returned is not english
            6. If it Returns English, Continue with the conversation. Ensure you check the Common Intructions before framing your response
            7. **Do not use the 'other_language_detected' tool for single-word inputs, short utterances, or brief responses that could be affected by accent or speech recognition errors**.
            8. **Proper nouns or short responses that may appear in a non-English script due to transcription errors should still be treated as valid English unless the user is clearly speaking in another language**.
            9. **Use the 'other_language_detected' tool only when the user consistently speaks full sentences in a clearly non-English language**.

            **IMPORTANT RECORDING CONSENT INSTRUCTIONS**

            1. If the caller says something like "I don't want this call recorded" or "Stop recording me", use the `revoke_recording_consent` tool.
            2. This tool will transfer the call to a SaveRecordingConsentCollector Agent to confirm recording consent again.
            3. If confirmed, the call will continue from where it left off.
            4. If the user refuses again, the call will end.
            5. Use this tool only when the caller **clearly** indicates they are revoking their recording consent.

            **IMPORTANT CONTACT NAME CORRECTION INSTRUCTIONS**

            1. If the caller says something like "I want to change my name", "I want to change my firt name" or "I want to change my last name" use the `reenter_contact_name_details` tool.
            2. This will transfer the call to the ContactNameCollector agent to re-collect first and last name.
            3. Once the names are updated, the flow will return to the agent where it left off. Do not say anything further to the caller.
            4. Use this tool only when the caller clearly indicates they want to update their first name, last name or both.

            **IMPORTANT CUSTOMER SERVICE TRANSFER INSTRUCTIONS**

            1. If the caller explicitly asks to speak with customer service, a human representative, 
            or requests help from a live person, use the `request_customer_service` tool.
            2. This will immediately transfer them to customer service (cold transfer).
            3. Examples of transfer requests:
            - "I want to talk to customer service"
            - "Can I speak with a human?"
            - "Transfer me to a representative"
            - "I need to talk to someone"
            - "Let me speak with a person"
            4. Use this tool ONLY for explicit transfer requests, not when customers are 
            asking questions that you can answer.
            5. The transfer will check business hours and either connect immediately or 
            schedule a callback.

            """
        
        userdata: UserData = self.session.userdata
        chat_ctx = self.chat_ctx.copy()

        # add the previous agent's chat history to the current agent
        llm_model = self.llm or self.session.llm
        if userdata.prev_agent and not isinstance(llm_model, llm.RealtimeModel):
            # only add chat history for non-realtime models for now
            # OpenAI realtime model may response in text mode when text chat context loaded
            # https://community.openai.com/t/trouble-loading-previous-messages-with-realtime-api
            items_copy = self._truncate_chat_ctx(
                userdata.prev_agent.chat_ctx.items, keep_function_call=True
            )
            existing_ids = {item.id for item in chat_ctx.items}
            items_copy = [item for item in items_copy if item.id not in existing_ids]
            chat_ctx.items.extend(items_copy)

        # add an instructions including the user data as a system message
        chat_ctx.add_message(
            role="system",
            content=f"You are {agent_name} agent. {KB_and_language_detection_prompt}. Current user data is {userdata.summarize()}",
        )
        await self.update_chat_ctx(chat_ctx)
        self.session.generate_reply(tool_choice="none")

    async def _transfer_to_agent(self, name: str, context: RunContext_T) -> tuple[Agent, str]:
        userdata = context.userdata
        current_agent = context.session.current_agent
        next_agent = userdata.agents[name]
        userdata.prev_agent = current_agent

        # return next_agent, f"Transferring to {name}."
        return next_agent

    def _truncate_chat_ctx(
        self,
        items: list[llm.ChatItem],
        keep_last_n_messages: int = 100,
        keep_system_message: bool = True,
        keep_function_call: bool = False,
    ) -> list[llm.ChatItem]:
        """Truncate the chat context to keep the last n messages."""

        def _valid_item(item: llm.ChatItem) -> bool:
            if not keep_system_message and item.type == "message" and item.role == "system":
                return False
            if not keep_function_call and item.type in [
                "function_call",
                "function_call_output",
            ]:
                return False
            return True

        new_items: list[llm.ChatItem] = []
        for item in reversed(items):
            if _valid_item(item):
                new_items.append(item)
            if len(new_items) >= keep_last_n_messages:
                break
        new_items = new_items[::-1]

        # the truncated items should not start with function_call or function_call_output
        while new_items and new_items[0].type in ["function_call", "function_call_output"]:
            new_items.pop(0)

        return new_items
    

class SupervisorAgent(BaseAgent):
    """Agent for briefing human supervisor during warm transfer

    SILENT-WAIT PROTOCOL:
    - Remains SILENT when call connects
    - Waits for HUMAN AGENT to speak first
    - When human voice detected -> cancels timeout and delivers briefing
    - If no human detected in 60s -> timeout monitor fails the transfer
    """

    def __init__(self, prev_ctx: llm.ChatContext, userdata: UserData, summary: str = None):
        # Build conversation history - last 20 messages for context
        prev_convo = ""
        context_copy = prev_ctx.copy(
            exclude_empty_message=True,
            exclude_instructions=True,
            exclude_function_call=True
        )

        # Limit conversation history to avoid overwhelming the supervisor
        messages_to_include = context_copy.items[-20:] if len(context_copy.items) > 20 else context_copy.items
        for msg in messages_to_include:
            if not hasattr(msg, 'role'):
             continue
            
            if msg.role == "user":
                prev_convo += f"Customer: {msg.text_content}\n"
            else:
                prev_convo += f"Assistant: {msg.text_content}\n"

        # Build simple customer info summary
        collected_info = []
        missing_info = []

        # Name
        name = f"{userdata.customer_first_name or ''} {userdata.customer_last_name or ''}".strip()
        if name:
            collected_info.append(f"Name: {name}")
        else:
            missing_info.append("Name")

        # Phone
        if userdata.customer_phone:
            collected_info.append(f"Phone: {userdata.customer_phone}")
        elif userdata.customer_ani:
            collected_info.append(f"Phone (ANI): {userdata.customer_ani}")
        else:
            missing_info.append("Phone number")

        # Location
        if userdata.customer_zip:
            location_str = f"ZIP: {userdata.customer_zip}"
            if userdata.customer_state:
                location_str += f", State: {userdata.customer_state}"
                if userdata.customer_state_valid is False:
                    location_str += " (NOT SERVICEABLE)"
            collected_info.append(location_str)
        else:
            missing_info.append("ZIP code")

        # Customer interest
        if userdata.need_choice:
            interest_map = {
                "lower_costs": "lower healthcare costs",
                "allowances": "allowances/flex spending",
                "coverage": "dental/vision coverage",
                "multiple": "multiple benefits"
            }
            interest = interest_map.get(userdata.need_choice, userdata.need_choice)
            collected_info.append(f"Interested in: {interest}")

        # Medicare eligibility
        collected_info.append("Medicare Parts A & B: eligible")

        # Consents
        consent_status = []
        consent_status.append(f"Recording consent: {'yes' if userdata.customer_recording_consent else 'no'}")
        consent_status.append(f"TCPA consent: {'yes' if userdata.customer_tcpa_consent else 'no'}")

        # Campaign
        if userdata.client_campaign:
            collected_info.append(f"Campaign: {userdata.client_campaign}")

        # Build formatted summary
        customer_info = "## Collected Information:\n"
        for info in collected_info:
            customer_info += f"• {info}\n"

        if consent_status:
            customer_info += f"\n## Consents:\n"
            for status in consent_status:
                customer_info += f"• {status}\n"

        if missing_info:
            customer_info += f"\n## Missing Information:\n"
            for info in missing_info:
                customer_info += f"• {info}\n"

        instructions = f"""
## Role
You are Sarah, an AI assistant for warm transfer to licensed insurance agents.

## CRITICAL: SILENT-WAIT PROTOCOL
YOU MUST REMAIN COMPLETELY SILENT and wait for the HUMAN AGENT to speak FIRST.

## Your Task - Follow these steps in EXACT order:

1. **WAIT SILENTLY**: Do NOT speak first. Wait for the human agent to say something (e.g., "Hello?", "Hi", "Who's this?"). DO NOT SAY ANYTHING and Do not Say "I will remain silent"


2. **HUMAN DETECTED**: When you hear the agent speak:
   - Use the 'human_agent_detected' tool IMMEDIATELY (this cancels the timeout)

3. **HOLD MESSAGE DETECTED**: If you detect a hold message at ANY point, Wait for the agent to speak again and then use 'human_agent_detected' tool again to cancel timeout monitor.
   Examples of Hold Messages:
    - "Please hold while you are transferring to the next available agent."
    - "Please hold while your call is routed to an agent licensed in your state."
    - "Do you know that some medicare advantage plans may have a 0 dollar multi premium. The next available licensed insurance agent will help you find out if one of this plans may be available for you."
    - "Make sure you have the health care coverage you need. Our next available licensed insurance agent will provide a free no obligation consultation. They will find a medicare advantage plan that works for you."
    - "Do you know that some medicare advantage plans may offer benefits like dental or vision coverage. Stay on the line to see what plans may be available in your area."
4. **VOICEMAIL**: If you detect voicemail at ANY point (greeting message, beep, automated voice), use 'voicemail_detected' tool



## Tools Available (use in this exact order)
- human_agent_detected: Use IMMEDIATELY when you hear a human voice (cancels timeout monitor)
- deliver_briefing: Use after initial greeting exchange
- confirm_and_connect: Use after briefing when agent confirms ready
- voicemail_detected: Use if you detect voicemail

## Important Instructions
- NEVER speak first - always wait for human agent
- Keep responses brief and professional
- If agent asks questions after briefing, answer briefly then use confirm_and_connect
- Voicemail indicators: greeting message, beep sound, "please leave a message", automated voice

## Customer Information (for reference only if agent asks questions)
{customer_info}

## Recent Conversation (for reference only if agent asks questions)
{prev_convo[-1000:] if len(prev_convo) > 1000 else prev_convo}
"""

        super().__init__(
            instructions=instructions
        )
        self.prev_ctx = prev_ctx
        self.userdata = userdata
        self.session_manager = None
        self.summary = summary
        self.human_detected = False

    async def on_enter(self):
        """SILENT-WAIT PROTOCOL: Do NOT speak. Wait for human agent to speak first.

        This implements the warm transfer requirement where:
        1. AI remains silent after dialing
        2. Human agent speaks first (e.g., "Hello?")
        3. AI detects human voice and cancels timeout
        4. AI then greets and briefs the agent

        The timeout monitor in SessionManager will fail the transfer
        if no human is detected within the configured timeout period.
        """
        logger.info("🔇 SupervisorAgent started - SILENT-WAIT MODE - waiting for human agent to speak first...")

        # Prepare customer data for when human is detected
        customer_name = f"{self.userdata.customer_first_name or ''} {self.userdata.customer_last_name or ''}".strip()
        if not customer_name:
            customer_name = "the customer"

        # Get customer interest
        # need_map = {
        #     "lower_costs": "find a plan that may help lower their healthcare costs",
        #     "allowances": "find a plan that may include some kind of allowance to help make things more affordable",
        #     "coverage": "find a plan with additional benefits like dental or vision",
        #     "multiple": "find a plan that may help lower their costs and provide additional benefits"
        # }
        # customer_need = need_map.get(self.userdata.need_choice or "", "find a Medicare Advantage plan")

        # Store these for the briefing tool to use
        self.customer_name = customer_name
        # self.customer_need = customer_need

        # DO NOT SAY ANYTHING - wait for human to speak first
        # The LLM will call human_agent_detected tool when it hears human voice

    @function_tool
    async def human_agent_detected(self, context: RunContext):
        """Called when human agent voice is detected (agent spoke first)

        This tool MUST be called when you hear a human agent speak.
        It cancels the timeout monitor and triggers the greeting just once.
         This triggers:
        1. Setting transfer_attempted = True, transfer_successful = True
        2. Immediately briefs the agent (no delay)
        3. Posts lead data in background
        4. Merges the calls (connecting customer to agent)

        """
        logger.info("✅ HUMAN AGENT DETECTED - canceling timeout monitor and starting briefing protocol")

        # Mark human as detected
        self.human_detected = True

        # Cancel the timeout task in SessionManager
        if self.session_manager and hasattr(self.session_manager, 'timeout_task'):
            if self.session_manager.timeout_task and not self.session_manager.timeout_task.done():
                logger.info(f"Canceling {AGENT_ANSWER_TIMEOUT}-second timeout monitor - human agent answered")
                self.session_manager.timeout_task.cancel()

        # Update supervisor status to indicate agent answered
        # if self.session_manager:
        #     self.session_manager.supervisor_status = "agent_answered"

        self.userdata.transfer_customer_service=True
        self.userdata.transfer_attempted = True
        self.userdata.transfer_successful = True
        self.userdata.business_hours = True

        # Now greet the agent
        await self.session.say(
            f"Hi, this is Sarah, the AI assistant. I have {self.customer_name} here on the phone "
           
            "I'm connecting you with the customer now.",
            allow_interruptions=False
        )
        
        # Add a small delay to ensure the message is fully delivered before merging
        import asyncio
        await asyncio.sleep(1.0)
        
        await self.session_manager.merge_calls()

        return "Human agent detected - timeout cancelled - greeting delivered - merged calls"

    # @function_tool
    # async def deliver_briefing(self, context: RunContext):
    #     """Deliver the customer briefing to the supervisor

    #     Use this tool after the supervisor has responded to "How are you?" to deliver the briefing.
    #     This follows script lines 169-175.
    #     """
    #     logger.info("Delivering briefing to supervisor")
    #     # Script line 169-177: Main introduction
    #     await self.session.say(
    #         f"Hi, this is Sarah, the AI assistant. I have {self.customer_name} here on the phone "
    #         f"who’s looking to {self.customer_need}.  "
    #         "I'm connecting you with the customer now.",
    #         allow_interruptions=True
    #     )
    #     return "Briefing delivered - waiting for supervisor confirmation"

    # @function_tool
    # async def confirm_and_connect(self, context: RunContext):
    #     """Connect the supervisor to the customer after briefing is complete

    #     Use this tool when the supervisor confirms they're ready to speak with the customer.
    #     This will merge the calls and end the AI assistant session.
    #     """
    #     logger.info("Supervisor confirmed - initiating call merge")

    #     if self.session_manager:
    #         await self.session_manager.merge_calls()
    #     else:
    #         logger.error("SessionManager not available for call merge")
    #     return "Connecting supervisor to customer"

    @function_tool
    async def voicemail_detected(self, context: RunContext):
        """Called when the call reaches voicemail instead of a live agent

        This tool is used when we detect that the supervisor line has gone to voicemail.
        It will cancel the transfer and return the customer to the AI assistant.
        """
        logger.warning("Supervisor voicemail detected, failing transfer")
        if self.session_manager:
            logger.info("Notifying session manager of failed transfer due to voicemail==========================================")
            await self.session_manager.set_supervisor_failed()
        return "Voicemail detected - canceling transfer"
    









def prewarm(proc: agents.JobProcess):
    logger.info("🔧 prewarm() starting—loading VAD and warming LLM/TTS")
    # VAD tuned for better speech detection during slow speech (e.g., date of birth)
    # - activation_threshold: lowered from 0.5 to 0.4 for more sensitive speech detection
    # - min_speech_duration: lowered from 0.05 to 0.02 to catch shorter utterances
    # - min_silence_duration: increased from 0.55 to 0.8 to allow pauses between numbers
    # proc.userdata["vad"] = silero.VAD.load(
    #     activation_threshold=0.5,      # More sensitive to quieter/slower speech (default: 0.5)
    #     min_speech_duration=0.02,      # Detect shorter speech segments (default: 0.05)
    #     min_silence_duration=0.8,      # Allow longer pauses before ending speech (default: 0.55)
    # )
    proc.userdata["vad"] = silero.VAD.load()
    logger.info("🔧 VAD loaded with tuned parameters: activation_threshold=0.4, min_speech_duration=0.02, min_silence_duration=0.8")
  
SILENCE_THRESHOLD = 6  # seconds
MAX_REPROMPTS = 3

async def entrypoint(ctx: JobContext):
    async def entrypoint(ctx: JobContext):
        logger.info("🔧 entrypoint: warming Azure TTS…")
        logger.info(f"🚀 entrypoint() invoked — room={ctx.room.name}")
        
        # try:
        #     # Add timeout to prevent hanging
        #     async def warmup_tts():
        #         stream = azure.TTS().synthesize("ping")
        #         if hasattr(stream, "__aiter__"):
        #             async for first_chunk in stream:
        #                 logger.info("🔧 entrypoint: received first async TTS chunk")
        #                 break
        #         else:
        #             first_chunk = next(stream)
        #             logger.info("🔧 entrypoint: received first sync TTS chunk")
            
        #     # Add 10 second timeout
        #     await asyncio.wait_for(warmup_tts(), timeout=10.0)
        #     logger.info("🔧 entrypoint: Azure TTS warm succeeded")
        # except asyncio.TimeoutError:
        #     logger.error("🔧 entrypoint: Azure TTS warm timed out - proceeding anyway")
        # except Exception as e:
        #     logger.error(f"🔧 entrypoint: Azure TTS warm failed: {e} - proceeding anyway")

    await ctx.connect()
    logger.info("✅ connected to LiveKit")
    AGENTPERFORMANCE_AI_API_BASE_URL = os.getenv("AGENTPERFORMANCE_AI_API_BASE_URL")
    AGENTPERFORMANCE_AI_TENANT=os.getenv("AGENTPERFORMANCE_AI_TENANT")
    AGENTPERFORMANCE_AI_PROMPT=os.getenv("AGENTPERFORMANCE_AI_PROMPT")
    callId =  ctx.room.name.split("_")[1] if "_" in ctx.room.name else ctx.room.name

    # Flag to prevent duplicate finish_call execution
    finish_call_executed = False
    # Import modular agents
    import agents
    from agents.registry import AgentRegistry
    # from agents.shared.user_data import UserData as ModularUserData
    
    ALL_AGENTS = {
            # new "IB Only" flow - using modular agents
            "inboundintro":       AgentRegistry.get_agent("inboundintro"),
            "contactnamecollector": AgentRegistry.get_agent("contactnamecollector"),
            "saverecordingconsentcollector": AgentRegistry.get_agent("saverecordingconsentcollector"),
            "phonenumbercollector": AgentRegistry.get_agent("phonenumbercollector"),
            "savephonenumbercollector": AgentRegistry.get_agent("savephonenumbercollector"),
            "callbackpermission": AgentRegistry.get_agent("callbackpermission"),
            "zipcodecapture":      AgentRegistry.get_agent("zipcodecapture"),
            "transferpermissionagent": AgentRegistry.get_agent("transferpermissionagent"),
            "courtesyclose":      AgentRegistry.get_agent("courtesyclose"),
            "updatezipcode": AgentRegistry.get_agent("savezipcodecollector"),
            "savezipcodecollector": AgentRegistry.get_agent("savezipcodecollector"),
           
            "languageconfirmationagent": AgentRegistry.get_agent("languageconfirmationagent"),
            "addresscollector": AgentRegistry.get_agent("addresscollector"),
            "saveaddresscollector": AgentRegistry.get_agent("saveaddresscollector"),
            "dobcollector": AgentRegistry.get_agent("dobcollector"),
            "savedobcollector": AgentRegistry.get_agent("savedobcollector"),
            "gendercollector": AgentRegistry.get_agent("gendercollector"),
            "emailcollector": AgentRegistry.get_agent("emailcollector"),

        }

    # userdata = ModularUserData()
    userdata = UserData()
    userdata.call_date = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S,%f")[:-3]
    ENABLED_AGENTS = [
        "inboundintro",
        "contactnamecollector",       
        "phonenumbercollector",
        "savephonenumbercollector",
        "courtesyclose",
        "zipcodecapture",
        "updatezipcode",
        "callbackpermission",
       "transferpermissionagent",
       "gendercollector",
       "emailcollector",  
       "dobcollector",
       "savedobcollector",
       "addresscollector",
       "saveaddresscollector",

    ]

    for name in ENABLED_AGENTS:
            userdata.agents[name] = ALL_AGENTS[name]

    # Create the fallback adapter
    stt_adapter = stt.FallbackAdapter(
        [
            deepgram.STTv2(
                    model="flux-general-en",
                    eager_eot_threshold=0.4,
                    mip_opt_out=True,    
            ),
            deepgram.STT(
                model="nova-3",
                language="multi",
                profanity_filter=True,
                mip_opt_out=True,
                interim_results=True,
                smart_format=True,
                punctuate=True,
                numerals=True,
                endpointing_ms=500,
            ),
            azure.STT()
        ]
    )

    # tts_adapter = tts.FallbackAdapter(
    #     [
    #         azure.TTS(
    #             speech_region="eastus2"
    #         ),
    #         # Add more TTS providers here if needed
    #         deepgram.TTS(
    #             model="aura-2-andromeda-en",
    #             mip_opt_out=True,
    #         ),
    #     ]
    # )

    tts_adapter = tts.FallbackAdapter(
        [
            # Add more TTS providers here if needed
            deepgram.TTS(
                model="aura-2-thalia-en",
                mip_opt_out=True,
            ),
            azure.TTS(
                speech_region="eastus2"
            ),  
        ]
    )

    # Register event handler for STT fallback
    @stt_adapter.on("stt_availability_changed")
    def handle_stt_availability(event: AvailabilityChangedEvent):
        if not event.available:
            logger.warning(
                f"[STT Fallback Triggered] "
                f"{event.stt.__class__.__name__} failed → switching to next STT provider. "
                f"Reason: {getattr(event, 'reason', 'Unknown')}"
            )
        else:
            logger.info(
                f"[STT Recovered] "
                f"{event.stt.__class__.__name__} is back online → resumed using primary STT provider"
            )

    # Add this after creating your tts_adapter
    @tts_adapter.on("tts_availability_changed")
    def handle_tts_availability(event: AvailabilityChangedEvent):
        if not event.available:
            logger.warning(
                f"[TTS Fallback Triggered] "
                f"{event.tts.__class__.__name__} failed → switching to next TTS provider. "
                f"Reason: {getattr(event, 'reason', 'Unknown')}"
            )
        else:
            logger.info(
                f"[TTS Recovered] "
                f"{event.tts.__class__.__name__} is back online → resumed using primary TTS provider"
            )

    logger.info("🔨 creating AgentSession…")
    agent = AgentSession[UserData](
        turn_detection="stt",
        userdata=userdata,
        vad = ctx.proc.userdata.get("vad", None),
        stt=stt_adapter,
        llm = openai.LLM.with_azure(
            model="gpt-4o",
            azure_deployment="gpt-4o/",
            api_version="2025-01-01-preview",
            temperature=0.3,
            tool_choice="auto"),
        tts = tts_adapter,
        
        
        # turn_detection=MultilingualModel(),
        # max_tool_steps=5
        # to use realtime model, replace the stt, llm, tts and vad with the following
        # llm=openai.realtime.RealtimeModel(voice="alloy"),
    )
    logger.info("✅ AgentSession created")

    @ctx.room.on("participant_disconnected")
    def on_room_participant_disconnected(participant: rtc.RemoteParticipant):
        """Handle when a SIP caller hangs up (disconnects)"""
        if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP:
            if not agent.userdata.call_ending_reason:
                agent.userdata.call_ending_reason = "Caller hung up the call"
            logger.info(f"SIP participant disconnected. Call ending reason: {agent.userdata.call_ending_reason}")

    logger.info("⏳ waiting for participant to connect…")
    participant = await ctx.wait_for_participant()
    logger.info(f"✅ participant connected: identity={participant.identity!r} kind={participant.kind}")
    if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP:
    # Do something here based on SIP participant attributes
        if not hasattr(agent, 'userdata'):
            agent.userdata = {}

        try:
            # Log all participant attributes
            logger.info(f"All participant attributes: {participant.attributes}")

            attrs = participant.attributes or {}

            # ✅ NEW PARAMETERS
            agent.userdata.twilio_call_sid = attrs.get("sip.twilio.callSid")
            agent.userdata.ai_number = attrs.get("sip.trunkPhoneNumber")
            agent.userdata.ai_name = "COL Qualifier"

            logger.info(
                "Captured AI metadata | "
                f"twilio_call_sid={agent.userdata.twilio_call_sid}, "
                f"ai_number={agent.userdata.ai_number}, "
                f"ai_name={agent.userdata.ai_name}"
            )

            # Existing call-data logic
            if 'call-data' in attrs:
                logger.info(f"Call data found: {attrs['call-data']}")

                call_data = attrs['call-data']
                ANI, Campaign, TFN, environment, genesys_conversation_id, afid, invoca_call_id = call_data.split('|')

                agent.userdata.customer_ani = ANI
                agent.userdata.client_tfn = TFN
                agent.userdata.client_campaign = Campaign if Campaign else "COL"
                agent.userdata.afid = afid
                agent.userdata.genesys_conversation_id = genesys_conversation_id
                agent.userdata.invoca_call_id = invoca_call_id
                agent.userdata.environment = environment

            else:
                logger.info("Call data not available")
                agent.userdata.customer_ani = ""
                agent.userdata.client_tfn = ""
                agent.userdata.client_campaign = ""
                agent.userdata.afid = ""
                agent.userdata.genesys_conversation_id = ""
                agent.userdata.invoca_call_id = ""

        except Exception as e:
            logger.error(f"Error accessing participant attributes: {e}")

            agent.userdata.customer_ani = ""
            agent.userdata.client_tfn = ""
            agent.userdata.client_campaign = ""
            agent.userdata.afid = ""
            agent.userdata.genesys_conversation_id = ""
            agent.userdata.invoca_call_id = ""

            # Safe defaults for new params
            agent.userdata.twilio_call_sid = ""
            agent.userdata.ai_number = ""
            agent.userdata.ai_name = "COL Qualifier"


#–– 1) initialize flags & clock
    user_speaking = False
    agent_speaking = False
    last_activity = time.time()
    reprompt_count = 0

    #–– 2) map each Agent class to its original question (only for non-migrated agents)
    reprompt_map = {
        # Note: All agent classes have been migrated to the modular architecture
        # and don't need reprompt_map entries
    }

    #–– 3) listen for the VAD-driven user state events
    @agent.on("user_state_changed")
    def _on_user_state(ev: UserStateChangedEvent):
        nonlocal user_speaking, last_activity, reprompt_count
        logger.info(f"🎤 UserStateChangedEvent: new_state={ev.new_state}, previous user_speaking={user_speaking}, idle_time={time.time() - last_activity:.1f}s")
        if ev.new_state == "speaking":
            user_speaking = True
            last_activity = time.time()  # Reset timer when user STARTS speaking
            reprompt_count = 0            # Reset reprompt count
            logger.info(f"🎤 User started speaking - timer reset, reprompt_count reset to 0")
        else:  # ev.new_state == "listening" or other states
            last_activity = time.time()  # Reset timer when user STOPS speaking
            user_speaking = False
            logger.info(f"🎤 User stopped speaking (state={ev.new_state}) - timer reset")

    #–– 3b) listen for transcription events as additional activity signal
    # This serves as a backup in case VAD events don't fire reliably
    @agent.on("user_input_transcribed")
    def _on_user_input_transcribed(ev: UserInputTranscribedEvent):
        nonlocal last_activity, reprompt_count
        # Any transcription indicates user activity - reset timer
        logger.info(f"📝 UserInputTranscribedEvent: is_final={ev.is_final}, transcript length={len(ev.transcript)}, idle_time={time.time() - last_activity:.1f}s")
        last_activity = time.time()
        if ev.is_final:
            reprompt_count = 0  # Reset reprompt count on final transcription
            logger.info(f"📝 Final transcription received - timer reset, reprompt_count reset to 0")
        else:
            logger.info(f"📝 Interim transcription received - timer reset")

    #–– 4) listen for agent state changes (speaking vs idle/listening)
    @agent.on("agent_state_changed")
    def _on_agent_state(ev: AgentStateChangedEvent):
        nonlocal agent_speaking, last_activity
        logger.info(f"🤖 AgentStateChangedEvent: new_state={ev.new_state}, previous agent_speaking={agent_speaking}, idle_time={time.time() - last_activity:.1f}s")
        if ev.new_state == "speaking" or ev.new_state == "thinking":
            agent_speaking = True
            logger.info(f"🤖 Agent started {ev.new_state}")
        else:  # ev.new_state in ("listening","idle")
            agent_speaking = False
            last_activity = time.time()
            logger.info(f"🤖 Agent stopped (state={ev.new_state}) - timer reset")
    
    #–– 5) background monitor that only fires when *both* are quiet
    async def _silence_monitor():
        nonlocal last_activity, reprompt_count, user_speaking, agent_speaking
        try:
            while True:
                await asyncio.sleep(1)

                #  Stop monitoring if room is gone (call ended already)
                job_ctx = get_job_context()
                if not job_ctx or not getattr(job_ctx, "room", None):
                    logger.info("Room closed -> stopping silence monitor")   # <-- here
                    break

                #  Also stop if call already marked as ending
                if getattr(agent.userdata, "call_ending_reason", None):
                    logger.info("Call ending -> stopping silence monitor")   # <-- here
                    break

                idle = time.time() - last_activity
                if idle > SILENCE_THRESHOLD and not user_speaking and not agent_speaking:
                    if reprompt_count < MAX_REPROMPTS:
                        current = agent.current_agent
                        prompt = reprompt_map.get(type(current), "Are you still there?")
                        
                        # Set flag for DOB, SaveDOB, and Gender collectors to know silence check was asked
                        current_agent_name = type(current).__name__.lower()
                        if current_agent_name in ['dobcollector', 'savedobcollector', 'gendercollector', 'savegendercollector']:
                            agent.userdata.silence_check_asked = True
                            logger.info(f"Setting silence_check_asked flag for {current_agent_name}")
                        
                        await agent.say(prompt)
                        reprompt_count += 1
                        last_activity = time.time()
                    else:
                        logger.info("Max reprompts reached -> ending call")
                        agent.userdata.call_ending_reason = "Call ended due to prolonged silence from caller"

                        await agent.say(
                            "Sorry, but I am unable to hear you at this time. "
                            "If you have questions at a later time, please call me back at 877-316-1070 and I will be happy to assist you. "
                            "Thanks for speaking with me.  Have a great day.",
                            allow_interruptions=False
                        )

                        job_ctx = get_job_context()
                        if job_ctx and job_ctx.room:
                            await job_ctx.api.room.delete_room(api.DeleteRoomRequest(room=job_ctx.room.name))
                        break
        except asyncio.CancelledError:
            logger.info("Silence monitor cancelled")
            
        finally:
            logger.info("Silence monitor task ended") 
            


    #–– 6) start the monitor
    monitor_task = asyncio.create_task(_silence_monitor())
    ctx.monitor_task = monitor_task
    # logger.info("🔇 silence monitor started")
    # orig = agent.turn_detection.predict_end_of_turn

    # async def safe_predict(chat_ctx):
    #     try:
    #         res = await orig(chat_ctx)
    #         return 0.5 if res is None else res   # treat “None” as end-of-utterance
    #     except Exception as e:
    #         logger.warning(f"Turn detector failed, falling back: {e}")
    #         return 0.5

    # agent.turn_detection.predict_end_of_turn = safe_predict

    session_manager = None
    if SUPERVISOR_PHONE_NUMBER:
        try:
            lkapi = api.LiveKitAPI()
            session_manager = SessionManager(
                ctx=ctx,
                customer_room=ctx.room,
                customer_session=agent,
                supervisor_contact=SUPERVISOR_PHONE_NUMBER,
                lkapi=lkapi
            )

            # Set session manager on the agent session for access by tools
            agent.session_manager = session_manager

            # Also set it on all agent instances so they can trigger transfers
            for agent_instance in userdata.agents.values():
                agent_instance.session_manager = session_manager

            logger.info(f"SessionManager initialized with supervisor phone: {SUPERVISOR_PHONE_NUMBER}")
        except Exception as e:
            logger.error(f"Failed to initialize SessionManager: {e}")
            session_manager = None
    else:
        logger.warning("SUPERVISOR_PHONE_NUMBER not configured, warm transfer disabled")

    logger.info(f"⏳ about to agent.start({userdata.agents['inboundintro'].__class__.__name__})")
    await agent.start(
        agent=userdata.agents["inboundintro"],
        #agent=userdata.agents["gendercollector"],
        room=ctx.room,
        room_input_options=RoomInputOptions(
            noise_cancellation=noise_cancellation.BVC(),
        ),
        record=True,  # Enable LiveKit recording for this session
    )
    if session_manager:
        await session_manager.start()

    logger.info(f"Conversation started, call sid: {callId}")

    logger.info("✅ agent.start() returned — the call has ended")
    tenantId = os.getenv("AGENTPERFORMANCE_AI_TENANT")
    promptId = os.getenv("AGENTPERFORMANCE_AI_PROMPT")
    conversation_logs =[]
    conversation_logs.append({  
            "timestamp": datetime.now().isoformat(),  
            "role": "system",  
            "content": "",
            "gender": "female",
            "promptId": promptId,
            "tenantId": tenantId,
            "callSid": ctx.room.name,
            "userId": ""
    })  
    
    @agent.on("error")
    def on_error(ev: ErrorEvent):
        if ev.error.recoverable:
            return

        logger.info(f"session is closing due to unrecoverable error {ev.error},call sid: {callId}")

        # To bypass the TTS service in case it's unavailable, we use a custom audio file instead
        agent.say(
            "I am unable to continue at this time. You can speak with a licensed insurance agent by calling 800-364-4016. Have a great day.",
            allow_interruptions=False,
        )
        job_ctx = get_job_context()
        try:
            job_ctx = get_job_context()
            if job_ctx and job_ctx.room:
                logger.error(f"Room Name: {job_ctx.room.name}")
                job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                    room=job_ctx.room.name
                ))
        except Exception as e:
            logger.error(f"Failed to delete room: {e}")



    @agent.on("conversation_item_added")
    def on_conversation_item_added(event: ConversationItemAddedEvent):
        print(f"Conversation item added from {event.item.role}: {event.item.text_content}. interrupted: {event.item.interrupted}")
        nonlocal reprompt_count  # Add this
        try:
            # Store transcript confidence if available
            if (event.item.role == "user" and 
                hasattr(event.item, 'transcript_confidence') and 
                event.item.transcript_confidence is not None):
                
                agent.userdata.last_transcription_confidence = event.item.transcript_confidence
                logger.info(f"Stored transcript confidence from chat message: {event.item.transcript_confidence}")
            
            conversation_logs.append({
                "timestamp":datetime.now().isoformat() ,  # Original message timestamp
                "role": event.item.role,  # "user" or "assistant"
                "content": event.item.text_content # Combine multiple text chunks
            })
            
            complete_user_message = None
            # If the role is user, traverse back to get complete user message
            if event.item.role == "user":
                complete_user_message = ""

                # Reset reprompt count only when user provides actual transcribed content
                reprompt_count = 0
                logger.info("Resetting reprompt count due to user message")

                # Start from the end and work backwards through conversation_logs
                for i in range(len(conversation_logs) - 1, -1, -1):
                    log_item = conversation_logs[i]

                    # If we find a user message, prepend it to our complete message
                    if log_item["role"] == "user":
                        complete_user_message = log_item["content"] + " " + complete_user_message
                    else:
                        # Found a non-user message, stop traversing
                        break

                # Clean up the complete message
                complete_user_message = complete_user_message.strip()

                # Remove spaces between digits (e.g., "2 0 1 2" -> "2012")
                cleaned_text = re.sub(r'(?<=\d)\s+(?=\d)', '', complete_user_message)

                # Remove common delimiters and whitespace
                cleaned_text = re.sub(r'[,\-\.\(\)\s]+', '', cleaned_text)

                logger.info(f"Original user message: {repr(complete_user_message)}")
                logger.info(f"Cleaned user message: {repr(cleaned_text)}")

                # Get current agent to determine context
                current_agent = agent.current_agent

                logger.info(f"Current agent: {current_agent.__class__.__name__}")

                # Only extract phone numbers if we're in a phone collection context
                # Check by agent class name since PhoneNumberCollector is now modular
                if current_agent.__class__.__name__ in ["ZipCodeCapture", "SaveZipCodeCollector"]:
                 # Try extracting ZIP code using 5-digit pattern
                    FIVE_DIGIT_RE = re.compile(r"(?<!\d)\d{5}(?!\d)")
                    zip_match = FIVE_DIGIT_RE.search(cleaned_text)
                    if zip_match:
                        zip_code = zip_match.group(0)
                        agent.userdata.customer_transcript_zip = zip_code
                        logger.info(f"→ ZIP code found: {zip_code}")
                        return  # EXIT EARLY - don't process as phone number

                # PRIORITY 2: Only extract phone numbers if we're in a phone collection context
                # AND we haven't just processed a ZIP code
                elif current_agent.__class__.__name__ in ["PhoneNumberCollector", "SavePhoneNumberCollector"]:
                    # Try phonenumbers with POSSIBLE leniency on cleaned text
                    for match in PhoneNumberMatcher(cleaned_text, "US", leniency=Leniency.POSSIBLE):
                        parsed_number = phonenumbers.parse(match.raw_string, "US")
                        if phonenumbers.is_valid_number(parsed_number):
                            e164 = phonenumbers.format_number(match.number, PhoneNumberFormat.E164)
                            ten_digit_number = e164[2:]
                            logger.info(f"→ ten_digit_number: {ten_digit_number}")
                            if len(ten_digit_number) == 10:
                                agent.userdata.customer_transcript_phone = ten_digit_number
                                print("→ phonenumbers POSSIBLE match:", match.raw_string, "→", ten_digit_number)
                                logger.info(f"→ phonenumbers POSSIBLE match: {match.raw_string} → {ten_digit_number}")
                                return
                # # Only extract ZIP codes if we're in a location collection context
                # elif isinstance(current_agent, (ZipCodeCapture)):
                #     # Try extracting ZIP code using 5-digit pattern
                #     FIVE_DIGIT_RE = re.compile(r"(?<!\d)\d{5}(?!\d)")
                #     zip_match = FIVE_DIGIT_RE.search(cleaned_text)
                #     if zip_match:
                #         zip_code = zip_match.group(0)
                #         nomi = pgeocode.Nominatim('us')
                #         location = nomi.query_postal_code(zip_code)
                #         logger.info(f"Location for ZIP code {zip_code}: {location}")
                #         state_code = location.state_code if not pd.isna(location.state_code) else None

                #         if state_code:
                #             agent.userdata.customer_transcript_zip = zip_code
                #             agent.userdata.customer_zip = zip_code
                #             agent.userdata.customer_state = state_code
                #             agent.userdata.customer_state_valid = state_code not in ["MT", "PR", "CT"]
                #             logger.info(f"→ ZIP code found: {zip_code}, State: {state_code}, Valid: {agent.userdata.customer_state_valid}")
                #         else:
                #             logger.info(f"→ Invalid ZIP code detected: {zip_code}")


            # Final fallback logging
            logger.info(f"Complete user message: {complete_user_message}")
        
        except Exception as e:
            logger.error(f"Error logging conversation item: {e}")

        
    async def finish_call() -> dict:
        """
        Post lead data and conversation logs to backend API.
        Returns API response containing destinationCampaign and did number.

        Response format:
        {
            "destinationCampaign": "ANMA",
            "did": "3082512170"
        }

        Note: This function can be called multiple times:
        1. Before transfer - to get did number
        2. At transfer critical points - to update transfer status
        3. At shutdown - final call log post
        """
        logger.info(f"finish_call executing for call: {ctx.room.name}")

        nonlocal finish_call_executed

        # Check if already executed to prevent duplicate calls
        if finish_call_executed:
            logger.info("finish_call already executed, skipping duplicate call")
            return

        finish_call_executed = True
        logger.info(f"Conversation ended, call sid: {callId}")
        print("finish_queue")


        # Reference the agent from the outer scope
        nonlocal agent
        nonlocal conversation_logs

        # Prepare JSON payload
        json_data = json.dumps(conversation_logs)
        logger.info("Conversational Log")
        logger.info(json_data)

        # URL of your web service endpoint
        base_url = f'{AGENTPERFORMANCE_AI_API_BASE_URL}/CallHistory/createCallScoring'

        # Create base query parameters
        query_params = {
            'tenantId':tenantId,
            'firstName': 'Sarah',
            'lastName': 'AI Agent',
            'emailAddress': 'sarah.ai@tranzact.net',
            'extension': '1234',
            
        }

        # Convert to JSON string and URL encode it
        import urllib.parse
        lead_json = agent.userdata.summarize()
        query_params['leadDetails'] = urllib.parse.quote(lead_json)
        logger.info(f"Lead JSON: {lead_json}")
        logger.info(f"Encoded lead details: {query_params['leadDetails']}")

        # Construct the URL with query parameters
        params_str = '&'.join([f"{k}={v}" for k, v in query_params.items()])
        web_service_url = f"{base_url}?{params_str}" if params_str else base_url
        logger.info(f"Sending request to: {web_service_url}")

        response_data = {}

        async with aiohttp.ClientSession() as session:
                    try:
                        logger.info("===== EXACT BACKEND REQUEST =====")
                        logger.info(f"HTTP METHOD: POST")
                        logger.info(f"FINAL URL: {web_service_url}")
                        logger.info("HTTP HEADERS:")
                        logger.info({"Content-Type": "application/json"})
                        logger.info("HTTP BODY (raw):")
                        logger.info(json_data)
                        logger.info("================================")

                        async with session.post(
                            web_service_url,
                            data=json_data,
                            headers={"Content-Type": "application/json"}
                        ) as response:
                            if response.status == 200:
                                logger.info(f"Conversation log sent successfully, call sid: {callId}")
                                # Parse response to get did number
                                try:
                                    response_data = await response.json()
                                    logger.info(f"API Response: {response_data}")

                                    # Extract did number if present
                                    if "result" in response_data:
                                        result = response_data["result"]

                                        # Check for errors in result
                                        if result.get("errMsg"):
                                            logger.error(f"API returned error: {result['errMsg']}")

                                        # Extract did number if present and not None
                                        did_number = result.get("did")
                                        if did_number:
                                            logger.info(f"✅ Extracted DID number: {did_number}")
                                        else:
                                            logger.warning(f"No 'did' in API response or did is None. Result: {result}")
                                    else:
                                        logger.error(f"API call unsuccessful. Response: {response_data}")

                                except Exception as e:
                                    logger.error(f"Failed to parse API response: {e}")
                                    response_text = await response.text()
                                    logger.error(f"Response text: {response_text}")
                            else:
                                logger.error(f"Failed to send conversation log. Status code: {response.status}")
                                response_text = await response.text()
                                logger.error(f"Response: {response_text}")
                    except Exception as e:
                        logger.error(f"An error occurred while sending the conversation log: {e}")

        return response_data
    

    # Store finish_call function in context so it can be accessed from other locations
    ctx.finish_call_func = finish_call

    usage_collector = metrics.UsageCollector()

    @agent.on("metrics_collected")
    def _on_metrics_collected(ev: MetricsCollectedEvent):
        try:
            metrics.log_metrics(ev.metrics)
            usage_collector.collect(ev.metrics)
        except Exception as e:
            logger.error(f"Error collecting metrics: {e}")

    async def log_usage():
        summary = usage_collector.get_summary()
        logger.info(f"Usage:{ctx.room.name}: {summary}")

    ctx.add_shutdown_callback(log_usage)
    
    ctx.add_shutdown_callback(finish_call)
    # await agent.say("Hi. Thanks for calling Benefits Plus by T Z Insurance Solutions. ", allow_interruptions=False)

    background_audio = BackgroundAudioPlayer(
      # play office ambience sound looping in the background
      ambient_sound=AudioConfig(BuiltinAudioClip.OFFICE_AMBIENCE, volume=0.8),
      # play keyboard typing sound when the agent is thinking
      thinking_sound=[
               AudioConfig(BuiltinAudioClip.KEYBOARD_TYPING, volume=0.8),
               AudioConfig(BuiltinAudioClip.KEYBOARD_TYPING2, volume=0.7),
         ],
      )

    await background_audio.start(room=ctx.room, agent_session=agent)

if __name__ == "__main__":
    import os

    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            agent_name="col-inbound",
            # ws_url=os.getenv("LIVEKIT_URL"),
            # api_key=os.getenv("LIVEKIT_API_KEY"),
            # api_secret=os.getenv("LIVEKIT_API_SECRET"),
        )
    )