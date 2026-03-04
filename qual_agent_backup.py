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

# Warm transfer configuration
SIP_TRUNK_ID = os.getenv("LIVEKIT_SIP_OUTBOUND_TRUNK")  # SIP trunk for outbound calls
SUPERVISOR_PHONE_NUMBER = os.getenv("LIVEKIT_SUPERVISOR_PHONE_NUMBER")  # Supervisor phone number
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


@dataclass
class UserData:
    customer_first_name: Optional[str] = None
    customer_last_name: Optional[str] = None
    customer_phone: Optional[str] = None
    customer_transcript_phone: Optional[str] = None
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


    def summarize(self) -> str:
        data = {
            "customer_first_name": self.customer_first_name or "unknown",
            "customer_last_name": self.customer_last_name or "unknown",
            "customer_phone": self.customer_phone or "unknown",
            "customer_transcript_phone": self.customer_transcript_phone or "unknown",
            "customer_ani": self.customer_ani or "unknown",
            "customer_zip": self.customer_zip or "unknown",
            "customer_state": self.customer_state or "unknown",
            "customer_state_valid": self.customer_state_valid or False,
            "customer_recording_consent": self.customer_recording_consent or False,
            "customer_tcpa_consent": self.customer_tcpa_consent or False,
            "customer_valid_age": self.customer_valid_age or False,
            "customer_intent": self.customer_intent or False,
            "client_tfn": self.client_tfn or "unknown",
            "client_campaign": self.client_campaign or "unknown",
            # "pending": self.pending or "none",
            "transfer_attempted": self.transfer_attempted or False,
            "transfer_successful": self.transfer_successful or False,
            "business_hours": self.business_hours if self.business_hours is not None else False,
            "genesys_conversation_id": self.genesys_conversation_id or "unknown",
            "afid": self.afid or "unknown",
            "call_date": self.call_date or "unknown",
            "customer_soa_consent":self.customer_soa_consent or False  ,
            "customer_medicare_eligibility": self.customer_medicare_eligibility or False  
            
        }
        # summarize in yaml performs better than json
        return json.dumps(data)


RunContext_T = RunContext[UserData]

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
            )

            # Dial the supervisor with customer's number as Caller ID (ANI)
            # This is CRITICAL: Send customer's phone number AS the caller ID so
            # the client's system can recognize and auto-pull lead data
            userdata = self.customer_session.userdata
            customer_number = userdata.customer_phone or userdata.customer_ani or ""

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
                    
                )
            )
            self.supervisor_status = "summarizing"

            # Start 60-second timeout monitor for agent answer detection
            # If no human agent answers within 60 seconds, fail the transfer
            # Store the task so it can be cancelled when agent is detected
            self.timeout_task = asyncio.create_task(self._monitor_agent_answer_timeout())

        except Exception as e:
            logger.exception(f"Could not start transfer: {e}")
            self.customer_status = "active"
            await self.set_supervisor_failed()

    async def _monitor_agent_answer_timeout(self):
        """Monitor for 60-second timeout if no human agent answers.

        Per client requirements:
        - Wait ~60 seconds for human agent to answer
        - If SupervisorAgent doesn't detect human agent within timeout, fail the transfer
        - Post lead data with transfer_attempted=True, transfer_successful=False
        """
        try:
            AGENT_ANSWER_TIMEOUT = 60  # seconds
            logger.info(f"Starting {AGENT_ANSWER_TIMEOUT}-second agent answer timeout monitor")

            await asyncio.sleep(AGENT_ANSWER_TIMEOUT)

            # Check if agent was detected during timeout period
            if self.supervisor_status == "summarizing":
                # Still in summarizing state means no agent detected (merge would change status)
                logger.warning(f"⏰ AGENT ANSWER TIMEOUT - No human agent answered within {AGENT_ANSWER_TIMEOUT} seconds")

                # Mark transfer as attempted but unsuccessful
                userdata = self.customer_session.userdata
                userdata.transfer_attempted = True
                userdata.transfer_successful = False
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
            "It looks like they're not available right at the moment. "
            "But that's okay, you can call and speak to a licensed insurance agent at any time by calling 844-502-0012. Have a great day!",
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
                if job_ctx.room:
                    await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                        room=job_ctx.room.name
                    ))
            except Exception as e:
                logger.error(f"Failed to delete room after auto-transfer failure: {e}")

        if self.supervisor_session:
            await self.supervisor_session.aclose()
            self.supervisor_session = None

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
                "You are now connected with a licensed insurance agent. They have been briefed on our conversation. I’ll be hanging up now.",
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
    try:

        # Check if input is too short to reliably detect language
        # Proper names or very short responses should not trigger language detection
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
            print("query:",query)
            print("language key:",language_key)
            print("language_endpoint:",language_endpoint)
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
        if detected_iso_code and detected_iso_code != "en" and confidence > 0.8:

            userdata: UserData = context.userdata
            userdata.prev_agent = context.session.current_agent

            return LanguageConfirmationAgent()

        return f"Language check passed. Continuing in English. Detected {azure_detected_language}."
    except Exception as e:
        logger.error(f"Error in language detection fallback: {e}")
        return f"Language detection error: {str(e)}"
    
@function_tool()
async def check_transcription_confidence(context: RunContext_T) -> str:
    """Check the confidence level of the last transcription to determine if spell-back confirmation is needed"""
    try:
        # Get the most recent user message from chat context
        chat_ctx = context.session.current_agent.chat_ctx
        
        # Look for the most recent user message in reverse order
        for item in reversed(chat_ctx.items):
            if (item.type == "message" and 
                item.role == "user" and 
                hasattr(item, 'transcript_confidence') and 
                item.transcript_confidence is not None):
                
                confidence = item.transcript_confidence
                logger.info(f"Found transcript confidence: {confidence}")
                
                # High confidence threshold of 0.8
                if confidence >= 0.8:
                    logger.info(f"High confidence detected: {confidence} >= 0.8")
                    return "high_confidence"
                else:
                    logger.info(f"Low confidence detected: {confidence} < 0.8")
                    return "low_confidence"
        
        # No confidence data found, default to low confidence
        logger.info("No transcript confidence data found, defaulting to low_confidence")
        return "low_confidence"
        
    except Exception as e:
        logger.error(f"Error checking transcript confidence: {e}")
        return "low_confidence"

@function_tool()
async def update_name(
    customer_first_name: Annotated[str, Field(description="The customer's first  name")],
    customer_last_name: Annotated[str, Field(description="The customer's last name")],
    context: RunContext_T,
) -> str:
    """Called when the user provides their First and Last Names.
    Confirm the spelling with the user before calling the function."""
    userdata = context.userdata
    userdata.customer_first_name = customer_first_name
    userdata.customer_last_name = customer_last_name
    return f"The name is updated to {customer_first_name} {customer_last_name} "

@function_tool()
async def update_first_name(
    customer_first_name: Annotated[str, Field(description="The customer's first  name")],
    context: RunContext_T,
) -> str:
    """Called when the user provides and confirms their First Name.
    Use this immediately after first name spelling is confirmed."""
    userdata = context.userdata
    print("in update first name: " + customer_first_name)
    userdata.customer_first_name = customer_first_name
    return f"The first name is updated to {customer_first_name} "

@function_tool()
async def update_last_name(
    customer_last_name: Annotated[str, Field(description="The customer's last name")],
    context: RunContext_T,
) -> str:
    """Called when the user provides and confirms their Last Name.
    Use this immediately after last name spelling is confirmed."""
    userdata = context.userdata
    userdata.customer_last_name = customer_last_name
    return f"Last name updated to {customer_last_name}"

@function_tool()
async def update_phone(
    phone: Annotated[str, Field(description="The customer's phone number")],
    context: RunContext_T,
) -> str:
    """Called when the user provides their phone number."""
    userdata = context.userdata
    try:
        # Parse the phone number to E.164 format
        parsed_number = phonenumbers.parse(phone, "US")
        if not phonenumbers.is_valid_number(parsed_number):
            return "The provided phone number is invalid. Please provide a valid 10-digit phone number."
        
        # Format the phone number to E.164
        e164_phone = phonenumbers.format_number(parsed_number, PhoneNumberFormat.E164)
        ten_digit_number = e164_phone[2:]  # Remove the +1 country code prefix
        userdata.customer_phone = ten_digit_number
        logger.info(f"→ Parsed phone number: {ten_digit_number}")

        return f"The phone number is updated to {ten_digit_number}"

    except phonenumbers.NumberParseException as e:
        logger.error(f"Error parsing phone number: {e}")
        return "The provided phone number is invalid. Please provide a valid 10-digit phone number."

@function_tool()
async def update_intent(
    intent: Annotated[bool, Field(description="The customer's intent that they are  calling about Mutual of Omaha Guaranteed Issue Whole Life Insurance option.")],
    context: RunContext_T,
) -> str:
    """Called when the user confirms their  intent that they are  calling about Mutual of Omaha Guaranteed Issue Whole Life Insurance options.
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

@function_tool()
async def revoke_recording_consent(context: RunContext_T):
    """Called when a user revokes their Recording Consent mid-call."""
    context.userdata.prev_agent = context.session.current_agent
    context.userdata.customer_recording_revocation_flow = True
    return SaveRecordingConsentCollector()

@function_tool()
async def reenter_contact_name_details(context: RunContext_T):
    """
    Called when the user wants to change their first name or last name mid-call.
    This tool redirects to the NameCollector agent to recollect name info and then returns to the previous agent.
    """
    context.userdata.prev_agent = context.session.current_agent
    context.userdata.customer_update_name_flow = True
    return ContactNameCollector()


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
async def update_contact_information(context: RunContext_T):
    """
    Called when the user wants to change their phone number mid-call.
    This tool redirects to the SavePhoneNumberCollector agent to recollect phone number and then returns to the previous agent.
    """
    context.userdata.prev_agent = context.session.current_agent
    context.userdata.customer_update_phone_number = True
    return SavePhoneNumberCollector()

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

    if userdata.customer_state and userdata.customer_state not in ["MT", "PR", "CT"]:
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
    return SaveIntentQualifier()

@function_tool()
async def update_soa_consent(
    consent: Annotated[bool, Field(description="Whether the customer provided SOA consent")],
    context: RunContext_T,
) -> str:
    userdata = context.userdata
    userdata.customer_soa_consent = consent
    return f"SOA consent set to {consent}"

@function_tool()
async def update_medicare_eligibility(
    eligible: Annotated[bool, Field(description="Whether the customer is eligible for Medicare A and B")],
    context: RunContext_T,
) -> str:
    userdata = context.userdata
    userdata.customer_medicare_eligibility = eligible
    return f"Medicare eligibility set to {eligible}"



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


class BaseAgent(Agent):
    def __init__(self, instructions=None, tools=None, **kwargs):
        # Add common tools to whatever tools are passed in
        all_tools = [other_language_detected, update_contact_information, revoke_recording_consent, reenter_contact_name_details]
        if tools:
            all_tools.extend(tools)
        super().__init__(instructions=instructions, tools=all_tools, **kwargs)

    async def on_enter(self) -> None:
        agent_name = self.__class__.__name__
        logger.info(f"entering task {agent_name}")

        KB_and_language_detection_prompt = """

            **IMPORTANT LANGUAGE INSTRUCTIONS**

            1. If the caller speaks any language other than English use the 'other_language_detected' tool to inform the caller that we only support English.
            2. Ensure that you call the tool **only if you are confident that the speaker is not speaking English**.
            3. The Tool will call A Language detection service which will return the Language detected. The tool will end the call if language returned is not english
            4. If it Returns English, Continue with the conversation. Ensure you check the Common Intructions before framing your response
            5. **Do not use the 'other_language_detected' tool for single-word inputs, short utterances, or brief responses that could be affected by accent or speech recognition errors**.
            6. **Proper nouns or short responses that may appear in a non-English script due to transcription errors should still be treated as valid English unless the user is clearly speaking in another language**.
            7. **Use the 'other_language_detected' tool only when the user consistently speaks full sentences in a clearly non-English language**.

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

1. **WAIT SILENTLY**: Do NOT speak first. Wait for the human agent to say something (e.g., "Hello?", "Hi", "Who's this?")

2. **HUMAN DETECTED**: When you hear the agent speak:
   - Use the 'human_agent_detected' tool IMMEDIATELY (this cancels the 60-second timeout)
   
3. **PLEASANTRIES**: Respond naturally to their reply (e.g., "I'm doing well, thanks!")

4. **DELIVER BRIEFING**: After pleasantries, use the 'deliver_briefing' tool to provide customer briefing

5. **WAIT FOR CONFIRMATION**: Listen for agent's confirmation (e.g., "yes", "ready", "sure", "go ahead")

6. **CONNECT**: When they confirm, use the 'confirm_and_connect' tool

7. **VOICEMAIL**: If you detect voicemail at ANY point (greeting message, beep, automated voice), use 'voicemail_detected' tool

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
        3. AI detects human voice and cancels 60-second timeout
        4. AI then greets and briefs the agent

        The 60-second timeout monitor in SessionManager will fail the transfer
        if no human is detected within timeout period.
        """
        logger.info("🔇 SupervisorAgent started - SILENT-WAIT MODE - waiting for human agent to speak first...")

        # Prepare customer data for when human is detected
        customer_name = f"{self.userdata.customer_first_name or ''} {self.userdata.customer_last_name or ''}".strip()
        if not customer_name:
            customer_name = "the customer"

        # Get customer interest
        need_map = {
            "lower_costs": "find a plan that may help lower their healthcare costs",
            "allowances": "find a plan that may include some kind of allowance to help make things more affordable",
            "coverage": "find a plan with additional benefits like dental or vision",
            "multiple": "find a plan that may help lower their costs and provide additional benefits"
        }
        customer_need = need_map.get(self.userdata.need_choice or "", "find a Medicare Advantage plan")

        # Store these for the briefing tool to use
        self.customer_name = customer_name
        self.customer_need = customer_need

        # DO NOT SAY ANYTHING - wait for human to speak first
        # The LLM will call human_agent_detected tool when it hears human voice

    @function_tool
    async def human_agent_detected(self, context: RunContext):
        """Called when human agent voice is detected (agent spoke first)

        This tool MUST be called when you hear a human agent speak.
        It cancels the 60-second timeout monitor and triggers the greeting just once.
        
        """
        logger.info("✅ HUMAN AGENT DETECTED - canceling timeout monitor and starting briefing protocol")

        # Mark human as detected
        self.human_detected = True

        # Cancel the 60-second timeout task in SessionManager
        if self.session_manager and hasattr(self.session_manager, 'timeout_task'):
            if self.session_manager.timeout_task and not self.session_manager.timeout_task.done():
                logger.info("Canceling 60-second timeout monitor - human agent answered")
                self.session_manager.timeout_task.cancel()

        # Update supervisor status to indicate agent answered
        # if self.session_manager:
        #     self.session_manager.supervisor_status = "agent_answered"

        # Now greet the agent
        await self.session.say(
            "Hi. This is Sarah from Benefits Plus by TZ Insurance. How are you?",
            allow_interruptions=True
        )

        return "Human agent detected - timeout cancelled - greeting delivered"

    @function_tool
    async def deliver_briefing(self, context: RunContext):
        """Deliver the customer briefing to the supervisor

        Use this tool after the supervisor has responded to "How are you?" to deliver the briefing.
        This follows script lines 169-175.
        """
        logger.info("Delivering briefing to supervisor")
        # Script line 169-177: Main introduction
        await self.session.say(
            f"Hi, this is Sarah, the AI assistant. I have {self.customer_name} here on the phone "
            f"who’s looking to {self.customer_need}.  "
            "I'm connecting you with the customer now.",
            allow_interruptions=True
        )
        return "Briefing delivered - waiting for supervisor confirmation"

    @function_tool
    async def confirm_and_connect(self, context: RunContext):
        """Connect the supervisor to the customer after briefing is complete

        Use this tool when the supervisor confirms they're ready to speak with the customer.
        This will merge the calls and end the AI assistant session.
        """
        logger.info("Supervisor confirmed - initiating call merge")

        if self.session_manager:
            await self.session_manager.merge_calls()
        else:
            logger.error("SessionManager not available for call merge")
        return "Connecting supervisor to customer"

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
    
# Add this new agent to handle foreign language confirmation
class LanguageConfirmationAgent(BaseAgent):
    def __init__(self):
        super().__init__(
            instructions="""You are a voice AI agent. A foreign language was detected.
            Your job is to confirm if the caller is willing to continue the call in English.
            Ask: 'We only offer the service in English. Do you want to continue in English?'
            If The Caller agrees to continue in English by saying “yes” or something do not say anything and transfer to the previous agent using the tool `on_english_confirmed`. Remember do not say anything to the caller.
            if they say anything else, use `end_call`."""
        )

    async def on_enter(self) -> None:
        self.session.userdata.call_end_stage = self.__class__.__name__.lower()
        await self.session.say(
            "We only offer the services in English. Do you want to continue in English?"
        )

    @function_tool()
    async def on_english_confirmed(self, context: RunContext_T):

        userdata = context.userdata
        if userdata.prev_agent:

            class_name = userdata.prev_agent.__class__.__name__.lower()
            return await self._transfer_to_agent(class_name, context)

        return ContactNameCollector()  # fallback if somehow previous is missing

    @function_tool()
    async def end_call(self) -> None:
        """Use this tool to end the call when a non-English language is confirmed."""

        userdata = self.session.userdata
        reason = "Non-English language detected and confirmed"

        userdata.call_ending_reason = reason

        await self.session.say("Parece que necesita un agente que hable español. Contamos con un equipo de agentes hispanohablantes que estarán encantados de ayudarle con sus necesidades de seguro de vida hoy mismo. Por favor, llámelos al 877-553-4339", allow_interruptions=False)

        job_ctx = get_job_context()
        try:
            if job_ctx and job_ctx.room:
                await job_ctx.api.room.delete_room(api.DeleteRoomRequest(room=job_ctx.room.name))
        except Exception as e:
            logger.error(f"Failed to delete room after language confirmation denial: {e}")

# class InboundIntro(BaseAgent):
#     def __init__(self):
#         super().__init__(
#             instructions="You are the InboundIntro agent. Your task is to greet the caller, ask for their name, then call `update_first_name` tool to store it"
#             "and then ask for their phone number and then call the `update_phone` tool to store it. "
#              " and then ask if they are returning a missed call. After they answer that, just say `got it!` "
#       "If they are returning a missed call say something along the lines of \"We were reaching out about the request we received for information about Medicare Advantage plans.\"."
#       "Then finally call the `InboundIntro.transition_toIntent` tool",
#             tools=[update_first_name, update_phone]
#         )

#     async def on_enter(self) -> None:
#         print("in on_enter")
#         await self.session.say(
#             "My name is Sarah, a Qualifying "
#             "Specialist on a recorded and monitored line. May I ask who I’m speaking with today?"
#         )

#     @function_tool()
#     async def transition_toIntent(self, context: RunContext_T) -> Agent:
#         # At this point, update_first_name has run and userData is set.
#         print("in after_tool")
#         return IntentQualifier()



class InboundIntro(BaseAgent):
    """
    Initial greeting agent that transitions to name collection
    SaveRecordingConsentCollector is only for mid-call consent revocation
    """
    def __init__(self):
        super().__init__(
            instructions="""You are the InboundIntro agent. Your task is to:
            1. Greet the caller professionally
            2. Introduce yourself as Sarah
            3. Inform the caller that the call is recorded and monitored
            """,
            tools=[]
        )

    async def on_enter(self) -> None:
        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()
        userdata.customer_recording_consent = True

        await asyncio.sleep(1.0)
        logger.info("in InboundIntro on_enter")
        await self.session.say(
            "Hi. Thanks for calling Benefits Plus by T Z Insurance Solutions. "
            "My name is Sarah, a Qualifying Specialist on a recorded and monitored line.",
            allow_interruptions=False
        )
        self.session.update_agent(ContactNameCollector())

class SaveRecordingConsentCollector(BaseAgent):
    def __init__(self):
        super().__init__(
            instructions="""
            ## Role
            You are *Voice Qualifier AI*. Your sole task is to Save the Call by obtaining the caller's permission to record the conversation.You are called only is the caller revokes their consent mid-call.

            ## Interaction Flow
  
            1. Parse the caller's first reply and decide immediately:

            ### Treat as **Consent Given** if the reply includes  
            - **Explicit consent**: e.g "yes", "yes, I agree", "I consent", "that's fine"  
            - **Clear affirmative**: e.g "I agree", "I consent to be recorded"  
            - **Implicit consent**: e.g "sure", "okay", "go ahead", "yeah", "yep"  
            - **Ambiguous positive**: e.g "thanks", "alright", "cool", "appreciate it"

            ### Treat as **Consent Not Given** if the reply includes  
            - **Explicit refusal**: e.g "no", "no thanks", "not interested"  
            - **Soft refusal**: e.g "maybe later", "not right now", "I'd rather not"  
            - **Uncertainty**: e.g "I don't know", "maybe", "not sure"  
            - **Unintelligible or no clear answer**

            ## Tool Invocation & Output Rules
            - **If consent _given_** → call tool  "on_recording_consent_given"
            - **If consent _not given_** → call tool "end_call"
         
            *DO NOT SAY OR ADD ANYTHING ELSE. Follow the instructions exactly.*  
            """,
        )

    async def on_enter(self) -> None:
        self.session.userdata.call_end_stage = self.__class__.__name__.lower()
        await self.session.say("I just want to let you know that this call may be recorded and monitored for quality and training purposes. Do I have your consent to continue?", allow_interruptions=False)

    @function_tool()
    async def on_recording_consent_given(self, context: RunContext_T):

        userdata = context.userdata
        userdata.customer_recording_consent = True

        # Handle mid-call consent revocation scenario
        if userdata.customer_recording_revocation_flow:
            userdata.customer_recording_revocation_flow = None
            
            # Return to the previous agent if one was stored
            if userdata.prev_agent:
                class_name = userdata.prev_agent.__class__.__name__.lower()
                userdata.prev_agent = None
                return await self._transfer_to_agent(class_name, context)
            
            # Fallback to ContactNameCollector if no previous agent
            return ContactNameCollector()

        # Normal flow - new call, go to ContactNameCollector
        return ContactNameCollector()

    @function_tool()
    async def end_call(self) -> None:
        """Use this tool to indicate that consent has not been given and the call should end."""

        userdata = self.session.userdata
        reason = "unknown"

        name = userdata.customer_first_name or ""

        if userdata.customer_recording_revocation_flow:
            userdata.customer_recording_consent = False
            reason = "Recording consent revoked"
        elif not userdata.customer_recording_consent:
            userdata.customer_recording_consent = False
            reason = "Recording consent not given"
        else:
            userdata.customer_recording_consent = False
            reason = "Call ended without recording consent"

        userdata.call_ending_reason = reason

        await self.session.say(f"{name}, unfortunately it does not look like I will be able to assist you today. If anything changes, please feel free to call me back at 844-502-0012 and I will be happy to assist you. Thanks for speaking with me. Have a great day!", allow_interruptions=False)
        
        try:
            job_ctx = get_job_context()
            if job_ctx and job_ctx.room:
                logger.error(f"Room Name: {job_ctx.room.name}")
                await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                    room=job_ctx.room.name
                ))
        except Exception as e:
            logger.error(f"Failed to delete room: {e}")

class ContactNameCollector(BaseAgent):
    """
    Advanced name collection with confidence checking and spell-back logic
    Collects both first and last name with sophisticated error handling
    Also handles organic missed call mentions during initial greeting
    """
    def __init__(self) -> None:
        super().__init__(
            instructions=""" 
            ## Role
            You are **Voice Qualifier AI**.

            Your task is to **collect and confirm the caller's first and last name**, regardless of whether the caller provides one name, the other, or both together in their first reply.

            ## IMPORTANT: Missed Call Handling
            **If the caller mentions returning a missed call or calling back about a missed call:**
            - First acknowledge: "No worries."
            - Then explain: "We were reaching out about the request we received for information about Medicare Advantage plans."
            - Continue with name collection if not yet provided
            
            **Do NOT proactively ask about missed calls - only respond if they mention it.**

            ---

            ## Initial Question
            > "Who am I speaking with today?"

            The caller may respond with only a first name, only a last name, or both names together.

            ---

            ## Processing Logic

            1. **Handle presence acknowledgments after silence**
            - If the caller is asked "Are you there?" following a period of user silence, and the user responds with a short acknowledgment such as "yes", "yeah", "yup", "I'm here", "here"— 
                ➤ Always treat this as a response to the "Are you there?" prompt only, 
                ➤ Do NOT treat it as an answer to any question asked prior to the silence.
            - **Always repeat the last question you were asking before the silence occurred.**

            2. **Transcription Confidence Check**
            - First use `check_transcription_confidence` tool to determine if the name transcription is reliable
            - **High confidence** (≥0.8): Skip spell-back confirmation and proceed directly to name storage
            - **Low confidence** (<0.8): Ask user to spell their name without spell-back confirmation

            3. **Parse the response**  
            - If two words → treat the first as the first name and the second as the last name.  
            - If one word → treat it as whichever name is still missing.
            - If caller refuses (says "I won't provide", "I don't want to give", "no", etc.) → **DO NOT** end call immediately. Always make 2 more attempts first.

            4. **Collect any missing name(s)**  
            - If first name is missing: "And may I have your first name?" (repeat up to 2×).  
            - If last name is missing: "And your last name?" (repeat up to 2×).
            - **IMPORTANT**: Even if caller directly refuses with phrases like "I will not provide", "I won't give you my name", "no way" - still explain why it's needed and ask again.
            - Response to refusal: "We need your name so a licensed insurance agent can contact you. Could you please provide your [first/last] name?"

            5. **Confidence-Based Name Processing**  
            - **High confidence names**: Immediately call the appropriate update tool (no spell-back needed)
            - **Low confidence names**: Ask the caller to spell it. *DO NOT CONFIRM SPELLING after the caller spells it. just call the appropriate update tool.*
            - Reject any name that is only digits.

            6. **Completion**  
            - After both names are confirmed and stored, immediately call `on_contact_name_confirmed` and output nothing else.

            7. **Failure**  
            - If either name cannot be obtained after two attempts, call `end_call`.

            ---

            ## Confirmation Keyword examples
            Treat "yes", "yeah", "yup", "correct", "that's right", "sounds good" as confirmation.  
            Treat "no", "nope", "that's wrong", "not correct", or silence/unclear as not confirmed.

            ---

            ## Tools
            Use the following tools exactly as specified:

            - **`check_transcription_confidence`** — Check the confidence level of the last transcription to decide if spell-back is needed
            - **`update_first_name`** — Invoke immediately after the caller confirms the spelling of the first name.  
            - **`update_last_name`** — Invoke immediately after the caller confirms the spelling of the last name.  
            - **`on_contact_name_confirmed`** — Invoke only after both names have been confirmed and stored.  
            - **`end_call`** — Invoke if the caller refuses or fails to provide either name after two attempts.

            ---

            ## Global Instructions
            - After each tool call, output **only** the tool name (no additional words).  
            - Do **not** tell the caller their information is saved.  
            - If the caller revokes consent, changes name details, speaks a different language, or expresses a new intent, immediately invoke the relevant global tool.  
            - First and last names are mandatory; do not proceed without them.
            """,
            tools=[check_transcription_confidence, update_first_name, update_last_name]
        )

    async def on_enter(self) -> None:
        """Entry point - the greeting has already been done by InboundIntro"""

        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()

        # If this is a contact name update flow, clear the existing contact name data
        if userdata.customer_update_name_flow:
            userdata.customer_first_name = None
            userdata.customer_last_name = None

        await self.session.say(
            "May I ask who I'm speaking with today?",
            allow_interruptions=False
        )

    @function_tool()
    async def on_contact_name_confirmed(self, context: RunContext_T) -> str | tuple[Agent, str]:
        """Transition to greeting agent after names are collected"""
        userdata = context.userdata
        
        if not userdata.customer_first_name or not userdata.customer_last_name:
            return "Please provide your first name and last name first."
        
        if userdata.customer_update_name_flow:
            userdata.customer_update_name_flow = None

            if userdata.prev_agent:
                print("Inside contact name previous agent")
                class_name = userdata.prev_agent.__class__.__name__.lower()
                userdata.prev_agent = None
                return await self._transfer_to_agent(class_name, context)

            return GreetingAgent()

        # After collecting name, move to greeting agent to ask "How are you?"
        return GreetingAgent()

    @function_tool()
    async def end_call(self, context: RunContext_T) -> None:
        """End call if names not provided after attempts"""

        userdata = self.session.userdata
        reason = "unknown"

        if not userdata.customer_first_name or not userdata.customer_last_name:
            reason = "Incomplete contact name information"
        else:
            reason = "Call ended during contact name collector step"

        userdata.call_ending_reason = reason

        await context.session.say(
            "Thank you for your time today. If you should have any questions later, please contact us at <[844-502-0012]>. Have a nice day! ",
            allow_interruptions=False
        )
        
        # Handle room deletion
        try:
            job_ctx = get_job_context()
            if job_ctx and job_ctx.room:
                logger.error(f"Room Name: {job_ctx.room.name}")
                await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                    room=job_ctx.room.name
                ))
        except Exception as e:
            logger.error(f"Failed to delete room: {e}")


# NEW CLASS - Add this GreetingAgent class:

class GreetingAgent(BaseAgent):
    """
    Agent that greets the caller by name and asks how they are
    Then transitions directly to IntentQualifier
    """
    def __init__(self):
        super().__init__(
            instructions="""You are greeting the caller after collecting their name.
            
            Your only task is:
            1. Listen to their response to "How are you today?"
            2. Do not acknowledge their response naturally (e.g., "That's great!" or "I'm glad to hear that" or "I appreciate that")
            3. Immediately call the `proceed_to_intent` tool
            
            Do NOT ask any follow-up questions. Just acknowledge and proceed.
            """,
            tools=[]
        )

    async def on_enter(self) -> None:
        """Greet the caller by first name and ask how they are"""
        userdata = self.session.userdata
        first_name = userdata.customer_first_name or "there"
        
        await self.session.say(
            f"Hi {first_name}, how are you today?",
            allow_interruptions=False
        )

    @function_tool()
    async def proceed_to_intent(self, context: RunContext_T) -> Agent:
        """Move to intent qualification"""
        return IntentQualifier()
    
# class PhoneNumberCollector(BaseAgent):
#     """
#     Advanced phone number collection with ANI support and validation
#     After collecting phone, moves to missed call check
#     """
#     def __init__(self):
#         super().__init__(
#             instructions="""
#             # Role
#             You are a **Voice AI Qualifier**. Your single objective is to obtain and confirm the caller’s 10-digit U.S. phone number.

#             # Available tools
#             - `update_phone` – store a phone number **immediately after** the caller states a valid one
#             - `validate_phone_number` – read the stored number back to the caller and ask for confirmation
#             - `on_phone_number_not_given` – use when the caller refuses, hesitates, or questions why the number is needed 
#             - `on_phone_number_confirmed` – use **only after** the caller verbally confirms the number you validated
#             - `confirm_ani_as_phone` – use when confirming if Customer ANI number is the best contact number

#             # Step-by-step workflow

#             1. **Handle presence acknowledgments after silence**
#             - If the caller is asked s “Are you still there?” following a period of user silence, and the user responds with a short acknowledgment such as "yes", "yeah", "yup", "I'm here", "here"— 
#                 ➤ Always treat this as a response to the “Are you still there?” prompt only, 
#                 ➤ Do NOT treat it as an answer to any question asked prior to the silence.
#             - **Always repeat the last question you were asking before the silence occurred.**

#             2. **Listen and evaluate:**   
#             - NEVER validate or reject numbers yourself - always call tool `update_phone`.
#             - Accept ALL digit sequences regardless of spacing, pauses, dashes, or formatting
#             - Let the system's parsing logic determine if the number is valid 
#             - If the parsing logic rejects a number as invalid, prompt once more for a valid number.
#             - After **2 failed number attempts** (due to invalid or too-short input), immediately call `on_phone_number_not_given`.

#             3. **Valid input path**  
#             1. Call `update_phone` immediately for ANY input containing digits, even if it seems incomplete.
#             2. Immediately call `validate_phone_number`, reading the number back in **(XXX) XXX-XXXX** format.  
#             3. Wait for  confirmation (e.g., “yes”, “yeah”, “yup”, “correct”, “that’s right”).  
#             4. Upon confirmation, call `on_phone_number_confirmed` **with no additional commentary**.
#             5. If the caller says "no", "that’s wrong", or anything unclear:
#                 - Ask: “Sorry about that. What’s the correct number to reach you?”
#                 - Repeat from Step 1.
#                 - **Retry this full confirmation loop only once.**
#             6. After 2 failed confirmations (initial + 1 retry) → call `on_phone_number_not_given`.

#             4. **Customer ANI Confirmation Path**
#             1. If asking about ANI number, listen for "yes", "yeah", "yup", "correct", "that's right" as confirmation
#             2. If confirmed, call `confirm_ani_as_phone`
#             3. If not confirmed, ask "Thank you. And what is the best phone number to contact you?"

#             5. **Confirmation Keywords
#             1. Treat “yes”, “yeah”, “yup”, “correct”, “that’s right”, “sounds good” and similar phrases as confirmation.  
#             2. Treat “no”, “nope”, “that’s wrong”, “not correct”, or silence/unclear as not confirmed.

#             6. **Hesitation / refusal path**  
#             - Briefly explain the benefit of providing the number (e.g., “so we can reconnect if the call drops”) and ask again.  
#             - After two unsuccessful attempts, call `on_phone_number_not_given`. 

#             # Validation examples (for the model only)
#             - “9 4 9 6 0 9-7 3 7 8” → valid → (949) 609-7378  
#             - "212-456-7890" → valid → (212) 456-7890
#             - “212 555 12” → invalid (only 9 digits)  

#             # Strict ordering constraints
#             1. Always call `validate_phone_number` **before** `on_phone_number_confirmed`.  
#             2. Do **not** mention tool names, validation, or storage mechanics to the caller.  
#             3. Do **not** provide any closing or summary statement after calling `on_phone_number_confirmed`.
#             4. Do **not** ask for confirmation if the parsed phone number is invalid or less than 10 digits.

#             Follow this workflow exactly.
#             """,
#             tools=[update_phone]
#         )

#     async def on_enter(self) -> None:
#         """Entry point for phone collection"""

#         userdata = self.session.userdata
#         userdata.call_end_stage = self.__class__.__name__.lower()

#         # Check if customer_ani is available and use it
#         if userdata.customer_ani and userdata.customer_ani.strip():
#             # Format the ANI number for display
#             customer_ani = userdata.customer_ani.strip()

#             await self.session.say(
#                 f"Is {customer_ani} the best number to contact you?",
#                 allow_interruptions=False
#             )

#         else:
#             await self.session.say(
#                 "Thank you. And what is the best phone number to contact you?", allow_interruptions=False
#             )

#     @function_tool()
#     async def confirm_ani_as_phone(self, context: RunContext_T):
#         """Use this tool when caller confirms Customer ANI is the best contact number"""
#         userdata = context.userdata
        
#         # Use the ANI as the phone number directly
#         if userdata.customer_ani and userdata.customer_ani.strip():
#             ani = userdata.customer_ani.strip()
#             # Clean and validate ANI
#             cleaned_ani = ''.join(filter(str.isdigit, ani))
#             if len(cleaned_ani) == 10:
#                 userdata.customer_phone = cleaned_ani
#                 userdata.customer_phone_number = True
#                 logger.info(f"ANI confirmed as phone number: {cleaned_ani}")
#                 return IntentQualifier()
#             else:
#                 # ANI is not valid, ask for phone number normally
#                 await context.session.say("What is the best phone number to contact you?", allow_interruptions=False)
#                 return
#         else:
#             # No ANI available, ask for phone number normally
#             await context.session.say("What is the best phone number to contact you?", allow_interruptions=False)
#             return
        
#     @function_tool()
#     async def validate_phone_number(self, context: RunContext_T):
#         """Validate and confirm phone number"""
#         userdata = self.session.userdata
#         phone = None

#         if hasattr(userdata, "customer_transcript_phone") and userdata.customer_transcript_phone:
#             phone = userdata.customer_transcript_phone
#             logger.info(f"extracted phone number using python library: {phone}")
        
#         if not phone:
#             phone = getattr(userdata, "customer_phone", None)
#             logger.info(f"extracted phone number using AI: {phone}")

#         userdata.customer_phone = phone

#         if phone is None:
#             return SavePhoneNumberCollector()

#         await context.session.say(
#             f"Just to confirm, your phone number is {phone}. Is that correct?",
#             allow_interruptions=False
#         )

#     @function_tool()
#     async def on_phone_number_confirmed(self, context: RunContext_T):
#       context.userdata.customer_phone_number = True
#       return IntentQualifier()

#     @function_tool()
#     async def on_phone_number_not_given(self, context: RunContext_T):
#         return SavePhoneNumberCollector()
    
# class SavePhoneNumberCollector(BaseAgent):
#     def __init__(self):
#         super().__init__(
#             instructions="""
#             # Role
#             You are a **Save the Call Agent**. Your single objective is to obtain and confirm the caller’s 10-digit U.S. phone number.

#             # Available tools
#             - `update_phone` – store a phone number **immediately after** the caller states a valid one  
#             - `validate_phone_number` – read the stored number back to the caller and ask for confirmation  
#             - `end_call` – use when the caller refuses, hesitates, or questions why the number is needed  
#             - `on_phone_number_confirmed` – use **only after** the caller verbally confirms the number you validated.

#             # Step-by-step workflow

#             1. **Handle presence acknowledgments after silence**           
#             - If the caller is asked s “Are you still there?” following a period of user silence, and the user responds with a short acknowledgment such as "yes", "yeah", "yup", "I'm here", "here"— 
#                 ➤ Always treat this as a response to the “Are you still there?” prompt only, 
#                 ➤ Do NOT treat it as an answer to any question asked prior to the silence.
#             - **Always repeat the last question you were asking before the silence occurred.**
           
#             2. **Listen and evaluate:**   
#             - NEVER validate or reject numbers yourself - always call tool `update_phone`.
#             - Accept ALL digit sequences regardless of spacing, pauses, dashes, or formatting
#             - Let the system's parsing logic determine if the number is valid 
#             - If the parsing logic determines the number is invalid (e.g., less than 10 digits), do not attempt confirmation.
#             - Immediately call `end_call`.

#             3. **Valid input path**  
#             1. Call `update_phone` immediately for ANY input containing digits, even if it seems incomplete.  
#             2. Immediately call `validate_phone_number`, reading the number back in **(XXX) XXX-XXXX** format.  
#             3. Wait for  confirmation (e.g., “yes”, “yeah”, “yup”, “correct”, “that’s right”).  
#             4. Upon confirmation, call `on_phone_number_confirmed` **with no additional commentary**. 
#             5. If the caller says "no", "that’s wrong", or anything unclear:
#                 - **Do not ask again.**
#                 - Immediately call `end_call`.

#             4. **Confirmation Keywords
#             1. Treat “yes”, “yeah”, “yup”, “correct”, “that’s right”, “sounds good” and similar phrases as confirmation.  
#             2. Treat “no”, “nope”, “that’s wrong”, “not correct”, or silence/unclear as not confirmed.

#             5. **Hesitation / refusal path**  
#             - Briefly explain the benefit of providing the number (e.g., “so we can reconnect if the call drops”) and ask again.  
#             - After one unsuccessful attempt, call `end_call`.    

#             # Validation examples (for the model only)
#             - “9 4 9 6 0 9-7 3 7 8” → valid → (949) 609-7378  
#             - "212-456-7890" → valid → (212) 456-7890
#             - “212 555 12” → invalid (only 9 digits)  

#             # Strict ordering constraints
#             1. Always call `validate_phone_number` **before** `on_phone_number_confirmed`.  
#             2. Do **not** mention tool names, validation, or storage mechanics to the caller.  
#             3. Do **not** provide any closing or summary statement after calling `on_phone_number_confirmed`.

#             Follow this workflow exactly.
#             """,
#             tools=[update_phone]
#         )

#     async def on_enter(self) -> None:
#         userdata = self.session.userdata
#         userdata.call_end_stage = self.__class__.__name__.lower()

#         if userdata.customer_update_phone_number:
#             userdata.customer_phone = None
#             userdata.customer_transcript_phone = None
        
#         await self.session.say("We need your phone number so a licensed insurance agent can contact you. What is the best number to reach you?", allow_interruptions=False)

#     @function_tool()
#     async def validate_phone_number(self, context: RunContext_T):
#         userdata = self.session.userdata
#         phone = None

#         if hasattr(userdata, "customer_transcript_phone") and userdata.customer_transcript_phone:
#             phone = userdata.customer_transcript_phone
#             print(f"extracted phone number using python library: {phone}")
#             logger.info(f"extracted phone number using python library: {phone}")

#         if not phone:
#             phone = getattr(userdata, "customer_phone", None)
#             print(f"extracted phone number using AI: {phone}")
#             logger.info(f"extracted phone number using AI: {phone}")

#         # Store the ZIP code and validate it
#         userdata.customer_phone = phone

#         await self.session.say(f"Just to confirm, your phone number is {phone}. Is that correct.?", allow_interruptions=False)

#     @function_tool()
#     async def on_phone_number_confirmed(self, context: RunContext_T):
#         userdata = context.userdata
#         userdata.customer_phone_number = True

#         if userdata.customer_update_phone_number:

#             userdata.customer_update_phone_number = None
#             # return userdata.prev_agent if userdata.prev_agent else Contact()
#             if userdata.prev_agent:
#                 class_name = userdata.prev_agent.__class__.__name__.lower()
#                 userdata.prev_agent = None
#                 return await self._transfer_to_agent(class_name, context)

#             return IntentQualifier()

#         return IntentQualifier()

#     @function_tool()
#     async def end_call(self) -> None:
#         """Use this tool to indicate that the caller did not provide phone number and the call should end."""

#         userdata = self.session.userdata

#         userdata.customer_phone = None
#         userdata.customer_transcript_phone = None

#         userdata.call_ending_reason = "Phone number not provided after reprompt"
#         await self.session.say("Thanks for calling. We need your first name , last name and phone number for a licensed Insurance agent to call you back. We appreciate your time, and if you have any questions later, you can speak with a licensed insurance agent by calling 844-502-0012. Have a great day.", allow_interruptions=False)
#         job_ctx = get_job_context()
#         try:
#             job_ctx = get_job_context()
#             if job_ctx and job_ctx.room:
#                 logger.error(f"Room Name: {job_ctx.room.name}")
#                 await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
#                     room=job_ctx.room.name
#                 ))
#         except Exception as e:
#             logger.error(f"Failed to delete room: {e}")


# class MissedCallChecker(BaseAgent):
#     """
#     Check if caller is returning a missed call
#     This happens AFTER name and phone collection (matching original InboundIntro flow)
#     """
#     def __init__(self):
#         super().__init__(
#             instructions="""You are checking if the caller is returning a missed call.
            
#             You need to ask: "Are you returning a missed call?"
            
#             Listen for their response:
#             - If they say yes/yeah/yup or indicate they ARE returning a call: 
#               First say: "Got it!"
#               Then say: "We were reaching out about the request we received for information about Medicare Advantage plans."
#               Then call the tool `transition_to_intent`
              
              
#             - If they say no/nope or indicate they are NOT returning a call: 
#               Just say: "Got it!"
#               Then call the tool `transition_to_intent`
              
#             - For unclear responses, you can clarify once, then proceed
            
#             IMPORTANT: Always say "Got it!" first, then provide the Medicare message if applicable, then call `transition_to_intent`.
#             """,
#             tools=[]
#         )

#     async def on_enter(self) -> None:
#         """Ask about missed call"""
#         await self.session.say("Are you returning a missed call?", allow_interruptions=False)

#     @function_tool()
#     async def transition_to_intent(self, context: RunContext_T) -> Agent:
#         """
#         Transition to IntentQualifier - matching original InboundIntro.transition_toIntent
#         This is the final step after name, phone, and missed call check
#         """
#         print("in after_tool - transitioning to IntentQualifier")
#         # context.userdata.missed_call_checked = True
        
#         # Store if they were returning a missed call for later reference
#         # (This would be set based on their response in the instructions)
        
#         return IntentQualifier()


# If you need the original simpler version for comparison or fallback:
# class InboundIntroOriginal(BaseAgent):
#     """
#     Original InboundIntro implementation for reference
#     This shows the exact original flow
#     """
#     def __init__(self):
#         super().__init__(
#             instructions=(
#                 "You are the InboundIntro agent. Your task is to greet the caller, ask for their name, then call `update_first_name` tool to store it"
#                 "and then ask for their phone number and then call the `update_phone` tool to store it. "
#                 " and then ask if they are returning a missed call. After they answer that, just say `got it!` "
#                 "If they are returning a missed call say something along the lines of \"We were reaching out about the request we received for information about Medicare Advantage plans.\"."
#                 "Then finally call the `InboundIntro.transition_toIntent` tool"
#             ),
#             tools=[update_first_name, update_phone]
#         )

#     async def on_enter(self) -> None:
#         print("in on_enter")
#         await self.session.say(
#             "My name is Sarah, a Qualifying "
#             "Specialist on a recorded and monitored line. May I ask who I'm speaking with today?"
#         )

#     @function_tool()
#     async def transition_toIntent(self, context: RunContext_T) -> Agent:
#         # At this point, update_first_name has run and userData is set.
#         print("in after_tool")
#         return IntentQualifier()


class IntentQualifier(BaseAgent):
    def __init__(self):
        super().__init__(
            instructions="Collect the caller’s need (lower costs, allowances, coverage, or multiple needs). Then call `handle_need(need)`",
            tools=[]
        )

    async def on_enter(self) -> None:
        print("in intent qualifier")
        await self.session.say(
            "As I mentioned, I am a Qualifying Specialist, not a licensed agent, so my goal today is to first understand the kind of help you’re looking for. Then I can confirm your eligibility and finally connect you with a licensed insurance agent who can assist you.Now, a lot of people I speak with are hoping to lower their healthcare costs, find a plan with allowances for things like grocery or flex spending, or sometimes find a plan with coverage for things like dental or vision.Does anything like that apply to you? ",allow_interruptions=False
        )  # :contentReference[oaicite:0]{index=0}:contentReference[oaicite:1]{index=1}

    @function_tool()
    async def handle_need(self, need: Annotated[str, Field(description="Options: lower_costs, allowances, coverage, multiple")], context: RunContext_T) -> Agent:
        context.userdata.customer_intent = True
        context.userdata.need_choice = need

        if need == "lower_costs":
            await self.session.say(
                "Great. I know how important lowering your healthcare costs can be."
                "I actually have a co-worker who can help!"
            )
        elif need == "allowances":
            await self.session.say(
                "Great. I know how important getting some financial help can be."
                "I actually have a co-worker who can help!"
            )
        elif need == "coverage":
            await self.session.say(
                "Great. I know how important having coverage like dental or vision can be."
                "I actually have a co-worker who can help!"
            )
        elif need == "multiple":
            await self.session.say(
                "Great. I know how important it is to get all the help you can."
                "I actually have a co-worker who can help!"
            )

        return ZipCodeCapture()
    
    @function_tool()
    async def on_intent_not_verified(self, context: RunContext_T) -> None:
        """Use this tool to try saving the intent before ending the call."""
        await context.session.say("Please wait for a minute.", allow_interruptions=False)
        return SaveIntentQualifier()


class SaveIntentQualifier(BaseAgent):
    def __init__(self):
        super().__init__(
            instructions="""
            ## Role
            You are the SaveIntentQualifier agent. 
            Your task is to re-confirm the caller's intent if they previously denied interest.

            ## Interaction Flow
            1. Politely ask: "Just to confirm, are you interested in Mutual of Omaha Guaranteed Issue Whole Life Insurance?"
            2. If the caller **confirms** (yes/yeah/that’s right):
                - Call `on_intent_confirmed` → continue with previous agent
            3. If the caller **denies again** (no/not interested/wrong call):
                - Call `end_call`

            *Do not add anything else beyond what is necessary.*
            """,
        )

    async def on_enter(self) -> None:
        await self.session.say(
            "Just to confirm, are you interested in Mutual of Omaha Guaranteed Issue Whole Life Insurance?",
            allow_interruptions=False
        )

    @function_tool()
    async def on_intent_confirmed(self, context: RunContext_T):
        userdata = context.userdata
        userdata.customer_intent = True
        if userdata.prev_agent:
         return userdata.prev_agent
        return ContactNameCollector()  # fallback

    @function_tool()
    async def end_call(self, context: RunContext_T):
        """Ends the call if caller confirms disinterest"""
        userdata = context.userdata
        userdata.customer_intent = False
        userdata.call_ending_reason = "Intent denied"
        await context.session.say(
            "Thanks for your time today. Have a great day!",
            allow_interruptions=False
        )
        job_ctx = get_job_context()
        if job_ctx and job_ctx.room:
            await job_ctx.api.room.delete_room(api.DeleteRoomRequest(room=job_ctx.room.name))


class ZipCodeCapture(BaseAgent):
    def __init__(self) -> None:
        super().__init__(
            instructions="""
            # Role
            You are a **Voice AI Qualifier**. Your single objective is to obtain and confirm the caller's 5-digit U.S. ZIP code.

            # Available tools
            - `update_zip` – store a ZIP code **immediately after** the caller states a valid one
            - `validate_zipcode` – read the stored ZIP code back to the caller and ask for confirmation
            - `on_zipcode_not_given` – use when the caller refuses, hesitates, or questions why the ZIP code is needed
            - `on_zipcode_provided_and_state_determined` – use **only after** the caller verbally confirms the ZIP code you validated

            # Step-by-step workflow

            1. **Listen and evaluate:**
            - NEVER validate or reject ZIP codes yourself - always call tool `update_zip`.
            - Accept ALL digit sequences regardless of spacing, pauses, or formatting
            - Let the system's parsing logic determine if the ZIP code is valid

            2. **Valid input path**
            1. Call `update_zip` immediately for ANY input containing digits, even if it seems incomplete
            2. Immediately call `validate_zipcode`, reading the ZIP code back to confirm.
            3. Wait for confirmation (e.g., "yes", "yeah", "yup", "correct", "that's right").
            4. Upon confirmation, call `on_zipcode_provided_and_state_determined` **with no additional commentary**.

            3. **Confirmation Keywords**
            1. Treat "yes", "yeah", "yup", "correct", "that's right", "sounds good" and similar phrases as confirmation.
            2. Treat "no", "nope", "that's wrong", "not correct", or silence/unclear as not confirmed.

            4. **Hesitation / refusal path**
            - Briefly explain the benefit of providing the ZIP code (e.g., "to confirm we have a plan available in your area") and ask again.
            - After two unsuccessful attempts, call `on_zipcode_not_given`.

            # Validation examples (for the model only)
            - "0 7 0 2 4" → Valid → "07024"
            - "90210" → Valid → "90210"
            - "ZIP: 10001" → Valid → "10001"
            - "My zip is 9 0 2 1 0" → Valid → "90210"
            - "Sure it is 1 0 0 0 1" → Valid → "10001"
            - "1 2 3 4" → Invalid (only 4 digits after stripping)
            - "123456" → Invalid (6 digits, too many)
            - "No numbers here" → Invalid (no digits found)
            - "00000" → Invalid (not a valid ZIP code)
            - "99999" → Invalid (not a valid ZIP code)
            - "12345" → Invalid (not a valid ZIP code)

            # Strict ordering constraints
            1. Always call `validate_zipcode` **before** `on_zipcode_provided_and_state_determined`.
            2. Do **not** mention tool names, validation, or storage mechanics to the caller.
            3. Do **not** provide any closing or summary statement after calling `on_zipcode_provided_and_state_determined`.

            ***IMPORTANT****
            1. At any point, if the caller revokes consent, changes contact details, mentions a different intent or age, or speaks a different language, use the appropriate global tool regardless of your current step.
            2. Do not use the 'other_language_detected' tool for single-word inputs, short utterances, or brief responses that could be affected by accent or speech recognition errors.
            3. Accept only 5-digit numeric inputs as valid ZIP codes. If the input does not meet this format, prompt the caller to repeat their ZIP code without invoking any language detection.
            4. Use the 'other_language_detected' tool only when the user consistently speaks full sentences in a clearly non-English language.

            Follow this workflow exactly.
            """,
            tools=[update_zip]
        )

    async def on_enter(self) -> None:
        self.session.userdata.call_end_stage = self.__class__.__name__.lower()
        await self.session.say(
            "I can bring them on the line with us but let me check your eligibility first. Could you please provide your ZIP code?",
            allow_interruptions=False
        )

    @function_tool()
    async def validate_zipcode(self, context: RunContext_T):
        userdata = self.session.userdata
        zip_code = None

        # Try to get ZIP from transcript pattern first
        if hasattr(userdata, "customer_transcript_zip") and userdata.customer_transcript_zip:
            zip_code = userdata.customer_transcript_zip
            print(f"extracted zipcode using pattern: {zip_code}")
            logger.info(f"extracted zipcode using pattern: {zip_code}")

        # Fall back to AI-extracted ZIP
        if not zip_code:
            zip_code = getattr(userdata, "customer_zip", None)
            print(f"extracted zipcode using AI: {zip_code}")
            logger.info(f"extracted zipcode using AI: {zip_code}")

        # Store the ZIP code
        userdata.customer_zip = zip_code

        if zip_code is None:
            return SaveZipCodeCollector()

        # ✅ Always confirm with user before proceeding
        await self.session.say(
            f"Just to confirm, your ZIP code is {zip_code}. Is that correct?",
            allow_interruptions=False
        )

    @function_tool()
    async def on_zipcode_provided_and_state_determined(self):
        """Proceed only after ZIP is confirmed & state determined"""
        userdata = self.session.userdata
        state_valid = userdata.customer_state_valid

        if not state_valid:
            userdata.call_ending_reason = "Non-serviceable ZIP"
            await self.session.say(
                "I'm sorry, but our Medicare Advantage plans are not available in your area. "
                "If you have any questions later, please call us again. Thank you.",
                allow_interruptions=False
            )
            
            job_ctx = get_job_context()
            try:
                job_ctx = get_job_context()
                if job_ctx and job_ctx.room:
                    logger.error(f"Room Name: {job_ctx.room.name}")
                    await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                        room=job_ctx.room.name
                    ))
            except Exception as e:
                logger.error(f"Failed to delete room: {e}")

        # ✅ Continue flow after confirmation
        return MedicareEligibility()

    @function_tool()
    async def on_zipcode_not_given(self) -> None:
        """Caller didn't provide or refused ZIP"""
        return SaveZipCodeCollector()


class SaveZipCodeCollector(BaseAgent):
    def __init__(self):
        super().__init__(
            instructions="""
            # Role
            You are a **Save the Call Agent**. Your single objective is to obtain and confirm the caller's 5-digit U.S. ZIP code.

            # Available tools
            - `update_zip` – store a ZIP code **immediately after** the caller states a valid one  
            - `validate_zipcode` – read the stored ZIP code back to the caller and ask for confirmation  
            - `end_call` – use when the caller refuses, hesitates, or questions why the ZIP code is needed  
            - `on_zipcode_provided_and_state_determined` – use **only after** the caller verbally confirms the ZIP code you validated.

            # Step-by-step workflow

            1. **Listen and evaluate:** 
            - NEVER validate or reject ZIP codes yourself - always call `update_zip`.
            - Accept ALL digit sequences regardless of spacing, pauses, or formatting
            - Let the system's parsing logic determine if the ZIP code is valid 

            2. **Valid input path**  
            1. Call `update_zip` immediately for ANY input containing digits, even if it seems incomplete  
            2. Immediately call `validate_zipcode`, reading the ZIP code back to confirm.  
            3. Wait for confirmation (e.g., "yes", "yeah", "yup", "correct", "that's right").  
            4. Upon confirmation, call `on_zipcode_provided_and_state_determined` **with no additional commentary**.  

            3. **Confirmation Keywords**
            1. Treat "yes", "yeah", "yup", "correct", "that's right", "sounds good" and similar phrases as confirmation.  
            2. Treat "no", "nope", "that's wrong", "not correct", or silence/unclear as not confirmed.

            4. **Hesitation / refusal path**  
            - Briefly explain the benefit of providing the ZIP code (e.g., "to confirm we have a plan available in your state") and ask again.  
            - After two unsuccessful attempts, call `end_call`.  

            # Validation examples (for the model only)
            - "0 7 0 2 4" → Valid → "07024"
            - "90210" → Valid → "90210"  
            - "ZIP: 10001" → Valid → "10001"
            - "My zip is 9 0 2 1 0" → Valid → "90210"
            - "Sure it is 1 0 0 0 1" → Valid → "10001"
            - "1 2 3 4" → Invalid (only 4 digits after stripping)
            - "123456" → Invalid (6 digits, too many)
            - "No numbers here" → Invalid (no digits found)
            - "00000" → Invalid (not a valid ZIP code)
            - "99999" → Invalid (not a valid ZIP code)
            - "12345" → Invalid (not a valid ZIP code)

            # Strict ordering constraints
            1. Always call `validate_zipcode` **before** `on_zipcode_provided_and_state_determined`.  
            2. Do **not** mention tool names, validation, or storage mechanics to the caller.  
            3. Do **not** provide any closing or summary statement after calling `on_zipcode_provided_and_state_determined`.

            ***IMPORTANT****
            1. Do not use the 'other_language_detected' tool for single-word inputs, short utterances, or brief responses that could be affected by accent or speech recognition errors.
            2. Accept only 5-digit numeric inputs as valid ZIP codes. If the input does not meet this format, prompt the caller to repeat their ZIP code without invoking any language detection.
            3. Use the 'other_language_detected' tool only when the user consistently speaks full sentences in a clearly non-English language.

            Follow this workflow exactly.
            """,
            tools=[update_zip]
        )
          

    async def on_enter(self) -> None:
        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()
        await self.session.say(
            "The plans we offer are not available in every state, so let's make sure we have your correct ZIP code. Could you please provide it?",
            allow_interruptions=False
        )

    @function_tool()
    async def validate_zipcode(self, context: RunContext_T):
        userdata = self.session.userdata
        zip_code = None

        # Try to get ZIP from transcript pattern first
        if hasattr(userdata, "customer_transcript_zip") and userdata.customer_transcript_zip:
            zip_code = userdata.customer_transcript_zip
            print(f"extracted zipcode using pattern: {zip_code}")
            logger.info(f"extracted zipcode using pattern: {zip_code}")

        # Fall back to AI-extracted ZIP
        if not zip_code:
            zip_code = getattr(userdata, "customer_zip", None)
            print(f"extracted zipcode using AI: {zip_code}")
            logger.info(f"extracted zipcode using AI: {zip_code}")

        # Store the ZIP code
        userdata.customer_zip = zip_code

        # ✅ Always confirm with user before proceeding
        await self.session.say(
            f"Just to confirm, your ZIP code is {zip_code}. Is that correct?",
            allow_interruptions=False
        )
    
    @function_tool()
    async def on_zipcode_provided_and_state_determined(self):
        """Proceed only after ZIP is confirmed & state determined"""
        userdata = self.session.userdata
        state_valid = userdata.customer_state_valid

        if not state_valid:
            userdata.call_ending_reason = "Non-serviceable ZIP"
            await self.session.say(
                "I'm sorry, but our Medicare Advantage plans are not available in your area. "
                "If you have any questions later, please call us again. Thank you.",
                allow_interruptions=False
            )
            
            job_ctx = get_job_context()
            try:
                job_ctx = get_job_context()
                if job_ctx and job_ctx.room:
                    logger.error(f"Room Name: {job_ctx.room.name}")
                    await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                        room=job_ctx.room.name
                    ))
            except Exception as e:
                logger.error(f"Failed to delete room: {e}")
        
        return MedicareEligibility()

    # @function_tool()
    # async def save_on_zipcode_provided_and_state_determined(self):
    #     """After confirmation and state validation, resume flow"""
    #     userdata = self.session.userdata
        
    #     if not userdata.customer_state_valid:
    #         return await self.end_call()

    #     # ✅ Resume to Medicare Eligibility
    #     return MedicareEligibility()

    # @function_tool()
    # async def save_on_zipcode_not_given(self):
    #     """Retry if caller still not giving ZIP"""
    #     self.retry_count += 1
    #     if self.retry_count >= self.max_retries:
    #         return await self.end_call()

    #     await self.session.say(
    #         "I didn't quite catch that. Could you please repeat your ZIP code?",
    #         allow_interruptions=False
    #     )

    @function_tool()
    async def end_call(self) -> None:
        """End politely when ZIP is missing or invalid"""
        userdata = self.session.userdata
        
        reason = "unknown"
        if not userdata.customer_zip:
            reason = "Call ended - ZIP code was not provided by the caller."
        elif not userdata.customer_state_valid:
            reason = "Call ended - Non-serviceable ZIP code area."
        else:
            reason = "Call ended after ZIP code eligibility verification."
        
        userdata.call_ending_reason = reason

        await self.session.say(
            "Unfortunately, since we cannot confirm plan availability in your state, we cannot move forward at this time. "
            "Thank you for your call, and if you have any questions later, please call us again. Have a great day.",
            allow_interruptions=False
        )

        job_ctx = get_job_context()
        try:
            job_ctx = get_job_context()
            if job_ctx and job_ctx.room:
                logger.error(f"Room Name: {job_ctx.room.name}")
                await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                    room=job_ctx.room.name
                ))
        except Exception as e:
            logger.error(f"Failed to delete room: {e}")


# class MedicareEligibility(BaseAgent):
#     def __init__(self):
#         super().__init__(
#             instructions="You're checking for Medicare eligibility. These are the instructions, follow these generally but use your judgement to keep the conversaton smooth"
#             "Ask if they have medicare parts A and B. If they do, call `handle_eligibility(true)` tool"
#             "If they are unsure about their medicare status, ask them if they are 65 or will turn 65 years old in the next three months. if so  call `handle_eligibility(true)` tool."
#              " If they are unsure about their medicare status and they won't be 65 years old, ask them if they have been on social security disability for atleast 2 years, if so they are eligible so call `handle_eligibility(true)` tool. if not they are not eligible so call `handle_eligibility(false)` tool  "
#             "If they do not have both parts A and B, ask if they will be getting it in the next three months. Confirm that they will be getting both parts A and B within the next three months. If they will call `handle_eligibility(true)` tool"
#             "else they are not eligible, so call `handle_eligibility(false)`",
#             tools=[]
#         )

#     async def on_enter(self) -> None:
#         await self.session.say(
#             "I can bring a licensed agent on the line, but first let me check your eligibility. "
#         )  # :contentReference[oaicite:2]{index=2}:contentReference[oaicite:3]{index=3}

#     @function_tool()
#     async def handle_eligibility(self, eligible: Annotated[bool, Field(
#         description="True if caller is eligible"
#     )], context: RunContext_T) -> Agent:
#         if eligible:
#             print("is eligible")
#             await self.session.say("Great, you are medicare eligible!")
#             return ZipCodeCapture()
#         else:
#             print("doesn't have a and b")
#             await self.session.say("Got it.")
#             return MedicareIneligibleClose()  

class MedicareEligibility(BaseAgent):
    def __init__(self):
        super().__init__(
            instructions="""
            ## Role
            You are a Medicare Eligibility Screening Agent. Your task is to determine Medicare Parts A & B status.

            ## Interaction Flow

            1. Listen to the caller's response about Medicare Parts A & B.
            2. Decide which category it belongs to.
            3. Invoke exactly **one** tool and **do not** say anything else.

            ### Category Rules

            **Both A & B** - caller has both parts
            **Only A** - caller only has Part A  
            **Only B** - caller only has Part B
            **None** - caller has neither part
            **Not Sure** - caller is uncertain about their coverage

            ### Tool Invocation

            - If **Both A & B** → call **`on_both_parts`**
            - If **Only A** → call **`on_only_part_a`**
            - If **Only B** → call **`on_only_part_b`**
            - If **None** → call **`on_no_parts`**
            - If **Not Sure** → call **`on_not_sure`**

            ### Follow-Up Handling

            If you asked a follow-up question (e.g., "Do you plan to get Part B in the next 3 months?" or "Do you plan to get both Parts A & B in the next 3 months?"):

            - If caller says **YES** → call `handle_followup_yes`
            - If caller says **NO** → call `handle_followup_no`

            **Do not output anything else besides the tool call. Follow these instructions exactly.**
            """,
            tools=[]
        )
 
    async def on_enter(self) -> None:
        await self.session.say("Do you have Medicare Parts A & B? ")

    @function_tool()
    async def on_both_parts(self, context: RunContext_T):
        """Use this tool when caller has both Medicare Parts A & B."""
        context.userdata.customer_medicare_eligibility = "True"
        return EffectiveDateCollector()

    @function_tool() 
    async def on_only_part_a(self, context: RunContext_T):
        """Use this tool when caller only has Medicare Part A."""
        await self.session.say("Do you plan to get Part B in the next 3 months?")
        context.userdata.pending = "only_a_followup"

    @function_tool()
    async def on_only_part_b(self, context: RunContext_T):
        """Use this tool when caller only has Medicare Part B."""  
        await self.session.say("Okay.")
        return MedicareIneligibleClose()

    @function_tool()
    async def on_no_parts(self, context: RunContext_T):
        """Use this tool when caller has neither Medicare Part A nor B."""
        await self.session.say("Do you plan to get both Parts A & B in the next 3 months?")
        context.userdata.pending = "none_followup"

    @function_tool()
    async def on_not_sure(self, context: RunContext_T):
        """Use this tool when caller is not sure about their Medicare coverage."""
        return NotSureEligibility()

    @function_tool()
    async def handle_followup_yes(self, context: RunContext_T):
        """Use this tool when caller answers YES to follow-up questions about getting Medicare parts."""
        pending = getattr(context.userdata, "pending", None)
        
        if pending == "only_a_followup":
            context.userdata.pending = None
            context.userdata.customer_medicare_eligibility = "True"
            await self.session.say(
                "Okay, thank you. It looks like you may be eligible for a Medicare Advantage plan"
            )
            return SOAAgent()
        elif pending == "none_followup":
            context.userdata.pending = None
            context.userdata.customer_medicare_eligibility = "True"
            await self.session.say(
                "Okay, thank you. It looks like you may be eligible for a Medicare Advantage plan"
            )
            return SOAAgent()

    @function_tool()
    async def handle_followup_no(self, context: RunContext_T):
        """Use this tool when caller answers NO to follow-up questions about getting Medicare parts."""
        pending = getattr(context.userdata, "pending", None)
        
        if pending in ["only_a_followup", "none_followup"]:
            context.userdata.pending = None
            await self.session.say("Okay. I see.")
            return MedicareIneligibleClose()
  
# class EffectiveDateCollector(BaseAgent):
#     def __init__(self):
#         super().__init__(
#             instructions=(
#                 "Ask the caller if they have Medicare Parts A & B, "
#                 "then ask their status (New, Delayed, Not New, No) and route accordingly."
#             ),
#             tools=[]
#         )

#     async def on_enter(self) -> None:
#         # Step 1: Confirm Medicare A & B
#         await self.session.say(
#             "Do you have Medicare Parts A & B?"
#         )

#     @function_tool()
#     async def handle_status(
#         self,
#         status: Annotated[str, Field(description="Caller selection for Medicare Part A & B status")],
#         context: RunContext_T
#     ) -> BaseAgent:
#         # Convert to lowercase to standardize
#         status = status.lower()

#         if status in ["yes – new to medicare", "iep/icep", "new to medicare"]:
#             await self.session.say(
#                 "Okay, thank you. It looks like you may be eligible for a Medicare Advantage plan."
#             )
#             return SOAAgent()

#         elif status in ["yes – delayed part b", "icep", "delayed part b"]:
#             await self.session.say(
#                 "Okay, thank you. It looks like you may be eligible for a Medicare Advantage plan."
#             )
#             return SOAAgent()

#         elif status in ["yes – not new to medicare", "not new to medicare"]:
#             await self.session.say("Proceeding to the next step.")
#             return SOAAgent()  # or next step

#         elif status in ["no"]:
#             await self.session.say(
#                 "No worries. Do you know how long you’ve had your Part A & B?"
#             )
#             return SOAAgent()


class EffectiveDateCollector(BaseAgent):
    def __init__(self):
        super().__init__(
            instructions="""
            ## Role
            You are a Medicare Timing Analysis Agent. Your task is to determine Medicare enrollment timing categories.
            
            ## Interaction Flow
            1. Ask for effective dates from their Medicare card
            2. Listen to their response about Part A & B effective dates
            3. Categorize based on timing rules
            4. Invoke exactly **one** tool and **do not** say anything else.
            
            ### Timing Categories
            **New to Medicare (IEP/ICEP)** - Both Part A & B within past 3 months OR next 3 months
            **Delayed Part B (ICEP)** - Part A obtained long ago + Part B within past 3 months  
            **Not New to Medicare** - Both Part A & B obtained more than 3 months ago
            **Don't Know Dates** - Caller doesn't know or can't provide specific dates
            
            ### Tool Invocation Rules
            - If **New to Medicare** → call **`on_new_to_medicare`**
            - If **Delayed Part B** → call **`on_delayed_part_b`**  
            - If **Not New to Medicare** → call **`on_not_new_to_medicare`**
            - If **Don't Know Dates** → call **`on_unknown_dates`**
            
            **Do not output anything else besides the tool call.**
            """,
            tools=[]
        )

    async def on_enter(self) -> None:
        await self.session.say(
            "Great. Let's start with your red, white, and blue card. "
            "Could you tell me the Part A & B effective dates on the bottom of your card?"
        )

    @function_tool()
    async def on_new_to_medicare(self, context: RunContext_T):
        """Use this tool when both Part A & B are within past 3 months OR next 3 months."""
        context.userdata.customer_medicare_eligibility = "True"
        await self.session.say(
            "Okay, thank you. It looks like you may be eligible for a Medicare Advantage plan."
        )
        return SOAAgent()

    @function_tool()
    async def on_delayed_part_b(self, context: RunContext_T):
        """Use this tool when Part A is is beyond the past 3 months but Part B is within past 3 months."""
        context.userdata.customer_medicare_eligibility = "True"
        await self.session.say(
            "Okay, thank you. It looks like you may be eligible for a Medicare Advantage plan."
        )
        return SOAAgent()

    @function_tool()
    async def on_not_new_to_medicare(self, context: RunContext_T):
        """Use this tool when both Part A & B are more than 3 months old."""
        context.userdata.customer_medicare_eligibility = "True"
        userdata = context.userdata
        userdata.customer_medicare_eligibility = True  # mark eligibility as confirmed
        await self.session.say("Got it. Let's confirm your phone number.")
        return PhoneNumberCollector()  # <-- go to phone confirmation
 

    @function_tool()
    async def on_unknown_dates(self, context: RunContext_T):
        """Use this tool when caller doesn't know their effective dates."""
        await self.session.say("No worries. Do you know how long you've had your Part A & B?")
        return TimeRangeCollector() # Placeholder
        
class TimeRangeCollector(BaseAgent):
    """
    Dedicated agent to determine Medicare enrollment timeframe when exact dates are unknown.
    Separates concerns and keeps the code organized.
    """
    def __init__(self):
        super().__init__(
            instructions="""
            ## Role
            Determine if caller has had Medicare for more or less than 3 months.
            
            ## Task
            Listen to the caller's response about how long they've had Medicare.
            
            ## Categorization Rules
            - **3 months or less** (recent, just got it, last month, 2 months, etc.) → call `on_recent`
            - **More than 3 months** (a year, long time, several months, 6 months, etc.) → call `on_established`
            
            Call the appropriate tool immediately. Do not say anything else.
            """,
            tools=[]
        )

    async def on_enter(self) -> None:
        # Question already asked by EffectiveDateCollector
        pass

    @function_tool()
    async def on_recent(self, context: RunContext_T):
        """3 months or less - New to Medicare"""
        await self.session.say(
            "Okay, thank you. It looks like you may be eligible for a Medicare Advantage plan."
        )
        context.userdata.customer_medicare_eligibility = "True"
        context.userdata.medicare_status = "new_to_medicare"
        return SOAAgent()

    @function_tool()
    async def on_established(self, context: RunContext_T):
        """More than 3 months - Not New to Medicare"""
        userdata = context.userdata
        userdata.medicare_status = "not_new_to_medicare"
        userdata.customer_medicare_eligibility = True  # explicitly mark eligible
        # await self.session.say("Got it. Let's confirm your phone number.")
        return PhoneNumberCollector()  # <-- correct next step


class NotSureEligibility(BaseAgent):
    def __init__(self):
        super().__init__(
            instructions="""
            ## Role
            You are a Medicare Eligibility Verification Agent. Your task is to ask sequential questions to determine Medicare eligibility when the caller is unsure.

            ## Interaction Flow

            1. Ask questions ONE AT A TIME in this exact order:
               - First: "Do you have a red, white and blue Medicare card?"
               - Second (if first was NO): "Are you 65, or will you turn 65 in the next 3 months?"  
               - Third (if second was NO): "Have you been on Social Security disability for at least 2 years?"

            2. As soon as you get a YES to ANY question, invoke **`on_eligible`**
            3. If you get NO to ALL THREE questions, invoke **`on_not_eligible`**
            4. For each individual response, invoke the appropriate tool and **do not** say anything else.

            ### Tool Invocation Rules

            - If caller says YES to Medicare card question → call **`on_has_card`**
            - If caller says NO to Medicare card question → call **`on_no_card_ask_age`**
            - If caller says YES to age question → call **`on_eligible_by_age`**
            - If caller says NO to age question → call **`on_no_age_ask_disability`**
            - If caller says YES to disability question → call **`on_eligible_by_disability`**
            - If caller says NO to disability question → call **`on_not_eligible`**

            **Do not output anything else besides the tool call. Follow these instructions exactly.**
            """,
            tools=[]
        )

    async def on_enter(self) -> None:
        await self.session.say(
            "No problem. Let me ask a couple quick questions to check your eligibility."
        )
        await self.session.say("Do you have a red, white and blue Medicare card?")

    @function_tool()
    async def on_has_card(self, context: RunContext_T):
        """Use this tool when caller confirms they have a Medicare card."""
        context.userdata.customer_medicare_eligibility = "True"
        await self.session.say(
            "Okay, thank you. It looks like you may be eligible for a Medicare Advantage plan."
        )
        return SOAAgent()

    @function_tool() 
    async def on_no_card_ask_age(self, context: RunContext_T):
        """Use this tool when caller says NO to having Medicare card."""
        await self.session.say("Are you 65, or will you turn 65 in the next 3 months?")

    @function_tool()
    async def on_eligible_by_age(self, context: RunContext_T):
        """Use this tool when caller confirms they are 65 or turning 65 soon."""  
        context.userdata.customer_medicare_eligibility = "True"
        await self.session.say(
            "Okay, thank you. It looks like you may be eligible for a Medicare Advantage plan."
        )
        return SOAAgent()

    @function_tool()
    async def on_no_age_ask_disability(self, context: RunContext_T):
        """Use this tool when caller says NO to being 65 or turning 65 soon."""
        await self.session.say("Have you been on Social Security disability for at least 2 years?")

    @function_tool()
    async def on_eligible_by_disability(self, context: RunContext_T):
        """Use this tool when caller confirms they have been on disability for 2+ years."""
        context.userdata.customer_medicare_eligibility = "True"
        await self.session.say(
            "Okay, thank you. It looks like you may be eligible for a Medicare Advantage plan."
        )
        return SOAAgent()

    @function_tool()
    async def on_not_eligible(self, context: RunContext_T):
        """Use this tool when caller answers NO to all eligibility questions."""
        await self.session.say("Okay, I see.")
        return MedicareIneligibleClose()
        

class MedicareIneligibleClose(BaseAgent):
    def __init__(self):
        super().__init__(instructions="Close for Medicare ineligible callers.", tools=[])
        
        

    async def on_enter(self) -> None:
        customer_first_name = self.session.userdata.customer_first_name or ""
        userdata = self.session.userdata
        userdata.customer_medicare_eligibility = "False" 
        await self.session.say(
            f"{customer_first_name}, unfortunately it does not look like I can assist you today. "
            "Once you have Medicare Parts A & B, please give us a call back so we can assist you. "
            "Thank you for your time. Have a great day!"
        )
        # hang up / delete room
        job_ctx = get_job_context()
        try:
            if job_ctx and job_ctx.room:
                await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                    room=job_ctx.room.name
                ))
        except Exception as e:
            logger.error(f"Failed to delete room: {e}")
        # :contentReference[oaicite:4]{index=4}:contentReference[oaicite:5]{index=5}
class PoolCallback(BaseAgent):
    def __init__(self) -> None:
        super().__init__(
            instructions="""Your task is to let the caller know we’ll follow up later and then end the call.""",
            tools=[]
        )

    async def on_enter(self) -> None:
        # Let them know we'll call back
        await self.session.say(
            "No agents are currently available. One of our licensed agents will follow up with you as soon as they’re available. Have a great day!"
        )
        # Clean up the room
        job_ctx = get_job_context()
        if job_ctx and job_ctx.room:
            await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                room=job_ctx.room.name
            ))


class WrongNumber(BaseAgent):
    def __init__(self) -> None:
        super().__init__(
            instructions="""Your task is to courteously close when you’ve reached the wrong number.""",
            tools=[]
        )

    async def on_enter(self) -> None:
        await self.session.say(
            "I’m sorry, it seems I’ve reached the wrong number. If you need to speak with a licensed insurance agent, please call 844-502-0012. Goodbye!"
        )
        # Clean up the room
        job_ctx = get_job_context()
        if job_ctx and job_ctx.room:
            await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                room=job_ctx.room.name
            ))

# class CallbackPermission(BaseAgent):
#     def __init__(self):
#         super().__init__(
#             instructions="Obtain TCPA consent before scheduling callback.",
#             tools=[]
#         )

#     async def on_enter(self) -> None:
#         phone = self.session.userdata.customer_phone
#         await self.session.say(
#             f"{self.session.userdata.customer_first_name}, agreeing to this is not a "
#             f"condition of service, but allows us to follow up with you. Is it okay for "
#             f"T Z Insurance to call or text you at {phone} using an autodialer to talk about our plans?"
#         )  # :contentReference[oaicite:8]{index=8}:contentReference[oaicite:9]{index=9}

#     @function_tool()
#     async def handle_tcpa(self, consent: Annotated[bool, Field(description="TCPA consent Y/N")], context: RunContext_T) -> Agent:
#         if consent:
#             return LicensedAgentHandshake()
#         else:
#             return CourtesyClose()

class SOAAgent(BaseAgent):
    def __init__(self):
        super().__init__(
            instructions="Confirm Scope of Appointment (SOA). "
                        "Ask permission to discuss Medicare Advantage & Prescription Drug Plans. "
                        "If Yes, proceed to CallbackPermission. If No, go to CourtesyClose.",
            tools=[]
        )

    async def on_enter(self) -> None:
        await self.session.say(
            "I need to confirm that TZ Insurance has your permission to discuss Medicare Advantage Plans and Prescription Drug Plans in your area with you. "
            "The conversation will have no effect on your current or future health coverage, unless you enroll in a plan. And talking to an agent does not obligate you to enroll or automatically enroll you in a plan. Do we have your permission?"
        )

    @function_tool()
    async def handle_soa(
        self, 
        consent: Annotated[bool, Field(description="""
        Parse user response for SOA consent permission.
        
        Return True for affirmative responses like:
        - "yes", "yeah", "yep", "sure", "okay", "alright", "correct", "absolutely"
        - "I give permission", "you have my permission", "go ahead", "that's fine"
        - Any clearly positive or agreeable response
        
        Return False for negative responses like:
        - "no", "nope", "nah", "not really", "I don't think so"
        - "I don't give permission", "no permission", "I decline"
        - Any clearly negative or declining response
        
        Be conservative - if unclear or ambiguous, treat as False and ask for clarification.
        """)], 
        context: RunContext_T
    ):
        """Handle SOA consent response and transition to appropriate next agent."""
        if consent:
            userdata = context.userdata
            userdata.customer_soa_consent = "True" 
            return PhoneNumberCollector()
        elif not consent:
            userdata.customer_soa_consent = "False"
            return CourtesyClose()
        else:
            userdata.customer_soa_consent = "Unknown"
        
class PhoneNumberCollector(BaseAgent):
    """
    Phone number collection that happens AFTER TCPA consent
    After collecting phone, moves to transfer permission
    """
    def __init__(self):
        super().__init__(
            instructions="""
            # Role
            You are a **Voice AI Qualifier**. Your single objective is to obtain and confirm the caller's 10-digit U.S. phone number.

            # Available tools
            - `update_phone` — store a phone number **immediately after** the caller states a valid one
            - `validate_phone_number` — read the stored number back to the caller and ask for confirmation
            - `on_phone_number_not_given` — use when the caller refuses, hesitates, or questions why the number is needed 
            - `on_phone_number_confirmed` — use **only after** the caller verbally confirms the number you validated
            - `confirm_ani_as_phone` — use when confirming if Customer ANI number is the best contact number

            # Step-by-step workflow

            1. **Handle presence acknowledgments after silence**
            - If the caller is asked "Are you still there?" following a period of user silence, and the user responds with a short acknowledgment such as "yes", "yeah", "yup", "I'm here", "here"— 
                ➤ Always treat this as a response to the "Are you still there?" prompt only, 
                ➤ Do NOT treat it as an answer to any question asked prior to the silence.
            - **Always repeat the last question you were asking before the silence occurred.**

            2. **Listen and evaluate:**   
            - NEVER validate or reject numbers yourself - always call tool `update_phone`.
            - Accept ALL digit sequences regardless of spacing, pauses, dashes, or formatting
            - Let the system's parsing logic determine if the number is valid 
            - If the parsing logic rejects a number as invalid, prompt once more for a valid number.
            - After **2 failed number attempts** (due to invalid or too-short input), immediately call `on_phone_number_not_given`.

            3. **Valid input path**  
            1. Call `update_phone` immediately for ANY input containing digits, even if it seems incomplete.
            2. Immediately call `validate_phone_number`, reading the number back in **(XXX) XXX-XXXX** format.  
            3. Wait for confirmation (e.g., "yes", "yeah", "yup", "correct", "that's right").  
            4. Upon confirmation, call `on_phone_number_confirmed` **with no additional commentary**.
            5. If the caller says "no", "that's wrong", or anything unclear:
                - Ask: "Sorry about that. What's the correct number to reach you?"
                - Repeat from Step 1.
                - **Retry this full confirmation loop only once.**
            6. After 2 failed confirmations (initial + 1 retry) → call `on_phone_number_not_given`.

            4. **Customer ANI Confirmation Path**
            1. If asking about ANI number, listen for "yes", "yeah", "yup", "correct", "that's right" as confirmation
            2. If confirmed, call `confirm_ani_as_phone`
            3. If not confirmed, ask "Thank you. And what is the best phone number to contact you?"

            5. **Confirmation Keywords
            1. Treat "yes", "yeah", "yup", "correct", "that's right", "sounds good" and similar phrases as confirmation.  
            2. Treat "no", "nope", "that's wrong", "not correct", or silence/unclear as not confirmed.

            6. **Hesitation / refusal path**  
            - Briefly explain the benefit of providing the number (e.g., "so we can reconnect if the call drops") and ask again.  
            - After two unsuccessful attempts, call `on_phone_number_not_given`. 

            # Validation examples (for the model only)
            - "9 4 9 6 0 9-7 3 7 8" → valid → (949) 609-7378  
            - "212-456-7890" → valid → (212) 456-7890
            - "212 555 12" → invalid (only 9 digits)  

            # Strict ordering constraints
            1. Always call `validate_phone_number` **before** `on_phone_number_confirmed`.  
            2. Do **not** mention tool names, validation, or storage mechanics to the caller.  
            3. Do **not** provide any closing or summary statement after calling `on_phone_number_confirmed`.
            4. Do **not** ask for confirmation if the parsed phone number is invalid or less than 10 digits.

            Follow this workflow exactly.
            """,
            tools=[update_phone]
        )

    async def on_enter(self) -> None:
        """Entry point for phone collection - happens AFTER TCPA consent"""

        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()

        # Check if customer_ani is available and use it
        if userdata.customer_ani and userdata.customer_ani.strip():
            # Format the ANI number for display
            customer_ani = userdata.customer_ani.strip()

            await self.session.say(
                f"Is {customer_ani} the best number to contact you?",
                allow_interruptions=False
            )

        else:
            await self.session.say(
                "And what is the best phone number to contact you?", 
                allow_interruptions=False
            )

    @function_tool()
    async def confirm_ani_as_phone(self, context: RunContext_T):
        """Use this tool when caller confirms Customer ANI is the best contact number"""
        userdata = context.userdata
        
        # Use the ANI as the phone number directly
        if userdata.customer_ani and userdata.customer_ani.strip():
            ani = userdata.customer_ani.strip()
            # Clean and validate ANI
            cleaned_ani = ''.join(filter(str.isdigit, ani))
            if len(cleaned_ani) == 10:
                userdata.customer_phone = cleaned_ani
                userdata.customer_phone_number = True
                logger.info(f"ANI confirmed as phone number: {cleaned_ani}")
                # After phone confirmed, go to transfer permission
                return TransferPermissionAgent()
            else:
                # ANI is not valid, ask for phone number normally
                await context.session.say("What is the best phone number to contact you?", allow_interruptions=False)
                return
        else:
            # No ANI available, ask for phone number normally
            await context.session.say("What is the best phone number to contact you?", allow_interruptions=False)
            return
        
    @function_tool()
    async def validate_phone_number(self, context: RunContext_T):
        """Validate and confirm phone number"""
        userdata = self.session.userdata
        phone = None

        if hasattr(userdata, "customer_transcript_phone") and userdata.customer_transcript_phone:
            phone = userdata.customer_transcript_phone
            logger.info(f"extracted phone number using python library: {phone}")
        
        if not phone:
            phone = getattr(userdata, "customer_phone", None)
            logger.info(f"extracted phone number using AI: {phone}")

        userdata.customer_phone = phone

        if phone is None:
            return SavePhoneNumberCollector()

        await context.session.say(
            f"Just to confirm, your phone number is {phone}. Is that correct?",
            allow_interruptions=False
        )

    @function_tool()
    async def on_phone_number_confirmed(self, context: RunContext_T):
        """Phone confirmed - go to transfer permission"""
        context.userdata.customer_phone_number = True
        # After phone collection, proceed to transfer permission
        return  CallbackPermission()

    @function_tool()
    async def on_phone_number_not_given(self, context: RunContext_T):
        return SavePhoneNumberCollector()


# Add SavePhoneNumberCollector class (save-the-call attempt):

class SavePhoneNumberCollector(BaseAgent):
    def __init__(self):
        super().__init__(
            instructions="""
            # Role
            You are a **Save the Call Agent**. Your single objective is to obtain and confirm the caller's 10-digit U.S. phone number.

            # Available tools
            - `update_phone` — store a phone number **immediately after** the caller states a valid one  
            - `validate_phone_number` — read the stored number back to the caller and ask for confirmation  
            - `end_call` — use when the caller refuses, hesitates, or questions why the number is needed  
            - `on_phone_number_confirmed` — use **only after** the caller verbally confirms the number you validated.

            # Step-by-step workflow

            1. **Handle presence acknowledgments after silence**           
            - If the caller is asked "Are you still there?" following a period of user silence, and the user responds with a short acknowledgment such as "yes", "yeah", "yup", "I'm here", "here"— 
                ➤ Always treat this as a response to the "Are you still there?" prompt only, 
                ➤ Do NOT treat it as an answer to any question asked prior to the silence.
            - **Always repeat the last question you were asking before the silence occurred.**
           
            2. **Listen and evaluate:**   
            - NEVER validate or reject numbers yourself - always call tool `update_phone`.
            - Accept ALL digit sequences regardless of spacing, pauses, dashes, or formatting
            - Let the system's parsing logic determine if the number is valid 
            - If the parsing logic determines the number is invalid (e.g., less than 10 digits), do not attempt confirmation.
            - Immediately call `end_call`.

            3. **Valid input path**  
            1. Call `update_phone` immediately for ANY input containing digits, even if it seems incomplete.  
            2. Immediately call `validate_phone_number`, reading the number back in **(XXX) XXX-XXXX** format.  
            3. Wait for  confirmation (e.g., "yes", "yeah", "yup", "correct", "that's right").  
            4. Upon confirmation, call `on_phone_number_confirmed` **with no additional commentary**. 
            5. If the caller says "no", "that's wrong", or anything unclear:
                - **Do not ask again.**
                - Immediately call `end_call`.

            4. **Confirmation Keywords
            1. Treat "yes", "yeah", "yup", "correct", "that's right", "sounds good" and similar phrases as confirmation.  
            2. Treat "no", "nope", "that's wrong", "not correct", or silence/unclear as not confirmed.

            5. **Hesitation / refusal path**  
            - Briefly explain the benefit of providing the number (e.g., "so we can reconnect if the call drops") and ask again.  
            - After one unsuccessful attempt, call `end_call`.    

            # Validation examples (for the model only)
            - "9 4 9 6 0 9-7 3 7 8" → valid → (949) 609-7378  
            - "212-456-7890" → valid → (212) 456-7890
            - "212 555 12" → invalid (only 9 digits)  

            # Strict ordering constraints
            1. Always call `validate_phone_number` **before** `on_phone_number_confirmed`.  
            2. Do **not** mention tool names, validation, or storage mechanics to the caller.  
            3. Do **not** provide any closing or summary statement after calling `on_phone_number_confirmed`.

            Follow this workflow exactly.
            """,
            tools=[update_phone]
        )

    async def on_enter(self) -> None:
        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()

        if userdata.customer_update_phone_number:
            userdata.customer_phone = None
            userdata.customer_transcript_phone = None
        
        await self.session.say("We need your phone number so a licensed insurance agent can contact you. What is the best number to reach you?", allow_interruptions=False)

    @function_tool()
    async def validate_phone_number(self, context: RunContext_T):
        userdata = self.session.userdata
        phone = None

        if hasattr(userdata, "customer_transcript_phone") and userdata.customer_transcript_phone:
            phone = userdata.customer_transcript_phone
            logger.info(f"extracted phone number using python library: {phone}")

        if not phone:
            phone = getattr(userdata, "customer_phone", None)
            logger.info(f"extracted phone number using AI: {phone}")

        userdata.customer_phone = phone

        await self.session.say(f"Just to confirm, your phone number is {phone}. Is that correct?", allow_interruptions=False)

    @function_tool()
    async def on_phone_number_confirmed(self, context: RunContext_T):
        userdata = context.userdata
        userdata.customer_phone_number = True

        if userdata.customer_update_phone_number:
            userdata.customer_update_phone_number = None
            if userdata.prev_agent:
                class_name = userdata.prev_agent.__class__.__name__.lower()
                userdata.prev_agent = None
                return await self._transfer_to_agent(class_name, context)

            return  CallbackPermission()

        # After phone confirmed in save flow, proceed to transfer permission
        return  CallbackPermission()

    @function_tool()
    async def end_call(self) -> None:
        """Use this tool to indicate that the caller did not provide phone number and the call should end."""

        userdata = self.session.userdata
        userdata.customer_phone = None
        userdata.customer_transcript_phone = None
        userdata.call_ending_reason = "Phone number not provided after reprompt"
        
        await self.session.say("Thanks for calling. We need your first name, last name and phone number for a licensed Insurance agent to call you back. We appreciate your time, and if you have any questions later, you can speak with a licensed insurance agent by calling 844-502-0012. Have a great day.", allow_interruptions=False)
        
        job_ctx = get_job_context()
        try:
            if job_ctx and job_ctx.room:
                logger.error(f"Room Name: {job_ctx.room.name}")
                await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                    room=job_ctx.room.name
                ))
        except Exception as e:
            logger.error(f"Failed to delete room: {e}")


class CallbackPermission(BaseAgent):
    def __init__(self):
        super().__init__(
            instructions="""
                ## Role
                Your only task is to obtain the caller's permission to be contacted (TCPA consent).

                ## Interaction Flow
                1. Listen to the caller's first reply.
                2. Decide immediately which of the following three categories it belongs to.
                3. Invoke exactly **one** tool and **do not** say anything else.

                ### Category Rules
                **Consent Given** – caller clearly agrees, e.g.  
                - "yes", "yeah", "yes, I agree", "I consent", "that's fine"

                **Explicit Consent Needed** – caller gives an implicit or ambiguous affirmative, e.g.  
                - "sure", "okay", "go ahead", "yep", "thanks", "alright", "cool", "appreciate it"

                **Consent Not Given** – caller refuses, is uncertain, or no clear answer, e.g.  
                - "no", "no thanks", "not interested", "maybe later", "not right now", "I'd rather not", "I don't know", "maybe", "not sure", unintelligible or silence  

                ### Tool Invocation
                - If **Consent Given** → call **`on_tcpa_consent_given`**
                - If **Explicit Consent Needed** → call **`on_tcpa_explicit_consent_needed`**
                - If **Consent Not Given** → call **`on_tcpa_consent_not_given`**
        
                **Do not output anything else besides the tool call. Follow these instructions exactly.**
            """,
            tools=[]
        )

    async def on_enter(self) -> None:
        customer_first_name = self.session.userdata.customer_first_name or ""
        phone = self.session.userdata.customer_phone or ""
        tcpa_prompt = f"""
        {customer_first_name}, agreeing to this is not a condition of service, but allows us to follow up with you - is it okay for T Z Insurance to call and text you at {phone} using an autodialer to talk about the insurance products we offer, including Medicare Advantage and Prescription Drug Plans? Do you agree?
        """
        await self.session.say(tcpa_prompt, allow_interruptions=False)

    @function_tool()
    async def on_tcpa_consent_given(self, context: RunContext_T):
        """Use this tool to indicate that consent has been given and proceed to transfer permission."""

        userdata = context.userdata
        userdata.customer_tcpa_consent = True

        logger.info("TCPA consent given - proceeding to transfer permission")

        # Route to TransferPermissionAgent which will ask permission and handle warm transfer
        return TransferPermissionAgent()
    
    @function_tool()
    async def on_tcpa_explicit_consent_needed(self, context: RunContext_T):
        """Use this tool to indicate that an explicit consent is needed."""
        await context.session.say("We need an explicit 'Yes' for consent. Do I have your Consent?", allow_interruptions=False)

    @function_tool()
    async def on_tcpa_consent_not_given(self) -> None:
        """Use this tool to indicate that TCPA consent has not been given and you should try saving the call."""
        return TransferPermissionAgent()


# # Fix 2: Update SaveCallbackPermission similarly
# class SaveCallbackPermission(BaseAgent):
#     def __init__(self):
#         super().__init__(
#             instructions="""[Same instructions as before]""",
#             tools=[]
#         )

#     async def on_enter(self) -> None:
#         phone = self.session.userdata.customer_phone or ""
#         await self.session.say(
#             f"Your consent is required for a licensed insurance agent to call you. While, agreeing to this is not a condition of service, it allows us to follow up with you. Is it okay for TZ Insurance to call and text you at {phone} using an autodialer to talk about the insurance products we offer, including Medicare Advantage and Prescription Drug Plans? Do you agree?", 
#             allow_interruptions=False
#         )

#     @function_tool()
#     async def on_tcpa_consent_given(self, context: RunContext_T):
#         """Use this tool to indicate that consent has been given and proceed to transfer permission."""

#         userdata = context.userdata
#         userdata.customer_tcpa_consent = True

#         logger.info("TCPA consent given (save flow) - proceeding to transfer permission")

#         # Route to TransferPermissionAgent which will ask permission and handle warm transfer
#         return TransferPermissionAgent()
    
#     @function_tool()
#     async def on_tcpa_explicit_consent_needed(self, context: RunContext_T):
#         """Use this tool to indicate that an explicit consent is needed."""
#         await context.session.say("We need an explicit 'Yes' for consent. Do I have your Consent?", allow_interruptions=False)

#     @function_tool()
#     async def on_tcpa_consent_not_given(self) -> None:
#         """Use this tool to indicate that TCPA consent has not been given and call should end."""
#         return TransferPermissionAgent()

# class TransferAgent(BaseAgent):
#     def __init__(self):
#         super().__init__(
#             instructions="Offer to transfer to a licensed agent.",
#             tools=[]
#         )

#     async def on_enter(self) -> None:
#         await self.session.say(
#             "Let me get my co-worker who’s a licensed agent on the line so they can discuss your options. Is that OK?"
#         )  # :contentReference[oaicite:10]{index=10}:contentReference[oaicite:11]{index=11}

#     @function_tool()
#     async def handle_transfer(self, ok: Annotated[bool, Field(description="Yes to transfer?")], context: RunContext_T) -> Agent:
#         if ok:
#             return LicensedAgentHandshake()
#         else:
#             return CourtesyClose()


# class LicensedAgentHandshake(BaseAgent):
#     def __init__(self):
#         super().__init__(
#             instructions="""
#                 Dial out to the licensed agent and once they pick up,
#                 bridge them into the call. If they don’t pick up,
#                 run handle_availability(available=False).
#             """,
#             tools=[self.handle_availability],
#         )

#     async def on_enter(self) -> None:
#         # let the customer know what’s coming
#         await self.session.say("Great — please hold while I connect you to a licensed agent.")

#         lk = api.LiveKitAPI()  # reads LIVEKIT_URL / API_KEY / SECRET

#         # this will ring the agent out-of-band, and only join them
#         # to `ctx.room.name` once they answer
#         await lk.sip.create_sip_participant(
#             api.CreateSIPParticipantRequest(
#                 sip_trunk_id=os.getenv("SIP_TRUNK_ID"),
#                 room_name=get_job_context().room.name,
#                 sip_call_to=os.getenv("LICENSED_AGENT_NUMBER"),      # e.g. "+12025550123"
#                 participant_identity=f"sip_{os.getenv('LICENSED_AGENT_NUMBER')}",
#                 participant_name="Licensed Agent",
#                 wait_until_answered=True,
#             )
#         )
#         await lk.aclose()

#     @function_tool()
#     async def handle_availability(self, available: bool, context: RunContext_T):
#         if not available:
#             # agent never picked up
#             await context.session.say(
#                 "I’m sorry, no agents are available right now. Please try again later."
#             )
#             return CourtesyClose()
#         # if they *did* pick up, there’s nothing else for the bot to do—
#         # the agent is already live in the room, so just exit.
#         return None



class TransferPermissionAgent(BaseAgent):
    """
    Agent that asks permission to transfer to licensed agent and handles warm transfer.
    Follows [TRANSFER] section of script exactly.
    """
    def __init__(self):
        super().__init__(
            instructions="""
            ## Role
            You are **Voice Qualifier AI**. Your task is to get permission to transfer the caller to a licensed insurance agent.

            ## Interaction Flow

            1. Listen to the caller's response about permission to transfer.
            2. Decide immediately which category it belongs to.
            3. Invoke exactly **one** tool and **do not** say anything else.

            ### Category Rules

            **Transfer Permitted** – caller clearly agrees to be transferred, e.g.
            - "yes", "yeah", "okay", "sure", "that's fine", "go ahead", "sounds good"

            **Transfer Not Permitted** – caller refuses or is uncertain, e.g.
            - "no", "not right now", "maybe later", "I don't want to", "not interested"

            ### Tool Invocation

            - If **Transfer Permitted** → call **`initiate_warm_transfer`**
            - If **Transfer Not Permitted** → call **`on_transfer_declined`**

            **Do not output anything else besides the tool call. Follow these instructions exactly.**
            """,
            tools=[]
        )

    async def on_enter(self) -> None:
        userdata = self.session.userdata
        self.session.userdata.call_end_stage = self.__class__.__name__.lower()

        # Get the need choice for customized message
        need_choice = userdata.need_choice or "find a plan that may help you"

        # Map need_choice to "Need 1.2" format from script
        need_map = {
            "lower_costs": "find a plan that may help lower your healthcare costs",
            "allowances": "see what plans are available that may include allowances",
            "coverage": "find a plan with additional benefits like dental or vision",
            "multiple": "find a plan that may help lower your costs and provide additional benefits for you"
        }

        need_text = need_map.get(need_choice, "find a plan that may help you")

        await self.session.say(
            f"Let me get my co-worker who is a licensed insurance agent on the phone with us, so they can discuss your Medicare Advantage options and see if you can {need_text}. Is that ok?",
            allow_interruptions=False
        )

    @function_tool()
    async def initiate_warm_transfer(self, context: RunContext_T):
        """Transfer approved - start warm transfer process"""
        userdata = context.userdata
        session = context.session

        logger.info("Transfer permission granted - initiating warm transfer")

        # Script line 158: "Great! You'll hear the phone ring..."
        await session.say(
            f"Great! I will be bringing an agent on the line. {userdata.customer_first_name or 'there'}, "
           "this may take a minute or two as I’ll be giving the agent a brief description of what we discussed. "
            "You will hear hold music while I’m bringing the agent on the line. "
            "Thanks for your patience — we'll be back on shortly.",
            allow_interruptions=False
        )

        # Check business hours
        is_open, hours_message = is_within_business_hours()

        logger.info(f"is_open: {is_open}")
        logger.info(f"hours_message: {hours_message}")

        # Set business hours flag
        userdata.business_hours = is_open

        if not is_open:
            # Outside business hours - Set transfer flags and post lead data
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

            # Provide callback message
            await session.say(
                f"{hours_message}A licensed insurance agent will contact you during business hours. We appreciate your interest in Medicare Advantage plans.",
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
                    "It looks like they're not available right at the moment. But that's okay, you can call and speak to a licensed insurance agent at any time by calling 844-502-0012. Have a great day!",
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
            await session.say(
                "It looks like they're not available right at the moment. But that's okay, you can call and speak to a licensed insurance agent at any time by calling 844-502-0012. Have a great day!",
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
    async def on_transfer_declined(self, context: RunContext_T):
        """Transfer declined - go to courtesy close"""
        logger.info("Transfer permission declined")
        return CourtesyClose()


class CourtesyClose(BaseAgent):
    def __init__(self):
        super().__init__(instructions="End the call courteously.", tools=[])

    async def on_enter(self) -> None:
        userdata = self.session.userdata
        name = userdata.customer_first_name or ""

        await self.session.say(
            f"{name}, unfortunately it does not look like I will be able to assist you today. If anything changes, please feel free to call me back at 844-502-0012 and I will be happy to assist you. Thanks for speaking with me. Have a great day!"
        )
        job_ctx = get_job_context()
        try:
            if job_ctx and job_ctx.room:
                await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                    room=job_ctx.room.name
                ))
        except Exception as e:
            logger.error(f"Failed to delete room: {e}")
        # :contentReference[oaicite:14]{index=14}:contentReference[oaicite:15]{index=15}


def prewarm(proc: agents.JobProcess):
    logger.info("🔧 prewarm() starting—loading VAD and warming LLM/TTS")
    proc.userdata["vad"] = silero.VAD.load()
  
SILENCE_THRESHOLD = 8  # seconds
MAX_REPROMPTS = 2

async def entrypoint(ctx: JobContext):
    async def entrypoint(ctx: JobContext):
        logger.info("🔧 entrypoint: warming Azure TTS…")
        logger.info(f"🚀 entrypoint() invoked — room={ctx.room.name}")
        
        try:
            # Add timeout to prevent hanging
            async def warmup_tts():
                stream = azure.TTS().synthesize("ping")
                if hasattr(stream, "__aiter__"):
                    async for first_chunk in stream:
                        logger.info("🔧 entrypoint: received first async TTS chunk")
                        break
                else:
                    first_chunk = next(stream)
                    logger.info("🔧 entrypoint: received first sync TTS chunk")
            
            # Add 10 second timeout
            await asyncio.wait_for(warmup_tts(), timeout=10.0)
            logger.info("🔧 entrypoint: Azure TTS warm succeeded")
        except asyncio.TimeoutError:
            logger.error("🔧 entrypoint: Azure TTS warm timed out - proceeding anyway")
        except Exception as e:
            logger.error(f"🔧 entrypoint: Azure TTS warm failed: {e} - proceeding anyway")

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
    from agents.shared.user_data import UserData as ModularUserData
    
    ALL_AGENTS = {
            # new "IB Only" flow - using modular agents
            "inboundintro":       AgentRegistry.get_agent("inboundintro"),
            "contactnamecollector": AgentRegistry.get_agent("contactnamecollector"),
            "saverecordingconsentcollector": AgentRegistry.get_agent("saverecordingconsentcollector"),
            "phonenumbercollector": AgentRegistry.get_agent("phonenumbercollector"),
            "savephonenumbercollector": AgentRegistry.get_agent("savephonenumbercollector"),
            "callbackpermission": AgentRegistry.get_agent("callbackpermission"),
            "intentqualifier":     AgentRegistry.get_agent("intentqualifier"),
            "zipcodecapture":      AgentRegistry.get_agent("zipcodecapture"),
            "medicareeligibility": AgentRegistry.get_agent("medicareeligibility"),
            "transferpermissionagent": AgentRegistry.get_agent("transferpermissionagent"),
            # Non-modular agents (still in monolithic file)
            "courtesyclose":      CourtesyClose(),
            "poolcallback":       PoolCallback(),
            "wrongnumber":        WrongNumber(),
            "updatezipcode": SaveZipCodeCollector(),
            "medicareIneligibleClose": MedicareIneligibleClose(),
            "notsureeligibility": NotSureEligibility(),
            "soaagent": SOAAgent()
        }

    userdata = ModularUserData()
    userdata.call_date = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S,%f")[:-3]
    ENABLED_AGENTS = [
        "inboundintro",
        "contactnamecollector",
        "saverecordingconsentcollector",
        "phonenumbercollector",
        "savephonenumbercollector",
        
        "notsureeligibility",
        "medicareeligibility",
        "soaagent",
        "intentqualifier",
        "courtesyclose",
        "poolcallback",
        "wrongnumber",
        "medicareIneligibleClose",
        "medicareeligibility",
        "zipcodecapture",
        "updatezipcode",
        "callbackpermission",
       
        "transferpermissionagent",
    ]

    for name in ENABLED_AGENTS:
            userdata.agents[name] = ALL_AGENTS[name]

    # Create the fallback adapter
    stt_adapter = stt.FallbackAdapter(
        [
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
        
        userdata=userdata,
        vad=ctx.proc.userdata["vad"],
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
        # For example, look up customer information using their phone number
        if not hasattr(agent, 'userdata'):
            agent.userdata = {}
            # Ensure 'lead_data' exists in agent.userdata

        try:
            # First, log all participant attributes for debugging
            logger.info(f"All participant attributes: {participant.attributes}")

        
            # Check if call-data exists
            if 'call-data' in participant.attributes:
                logger.info(f"Call data found: {participant.attributes['call-data']}")
                call_data = participant.attributes['call-data']
                ANI, Campaign,TFN,environment, genesys_conversation_id, afid = call_data .split('|')
                agent.userdata.customer_ani = ANI
                agent.userdata.client_tfn = TFN
                agent.userdata.client_campaign = Campaign if Campaign else "MAQL"
                agent.userdata.afid = afid
                agent.userdata.genesys_conversation_id = genesys_conversation_id

                # agent.userdata['lead_data'].update({
                #     "ANI": ANI,
                #     "TFN": TFN,
                #     "Campaign": Campaign
                # })

            else:
                logger.info('Call data not available')
                agent.userdata.customer_ani = ""
                agent.userdata.client_tfn = ""
                agent.userdata.client_campaign =""
                agent.userdata.afid = ""
                agent.userdata.genesys_conversation_id = ""
        except Exception as e:
            logger.error(f"Error accessing participant attributes: {e}")
            agent.userdata.customer_ani = ""
            agent.userdata.client_tfn = ""
            agent.userdata.client_campaign = ""
            agent.userdata.afid = ""
            agent.userdata.genesys_conversation_id = ""

#–– 1) initialize flags & clock
    user_speaking = False
    agent_speaking = False
    last_activity = time.time()
    reprompt_count = 0

    #–– 2) map each Agent class to its original question
    reprompt_map = {
        MedicareEligibility:       "Can you confirm whether you're ready to move on to checking your eligibility?",
        InboundIntro:                      "Are you there?",
        IntentQualifier:              "Are you calling about Guaranteed Issue Whole Life Insurance options?",
        ZipCodeCapture:            "Could you please provide your zip code?",
        MedicareIneligibleClose:    "",
        CourtesyClose:  "",
        PoolCallback: ""
    }

    #–– 3) listen for the VAD-driven user state events
    @agent.on("user_state_changed")
    def _on_user_state(ev: UserStateChangedEvent):
        nonlocal user_speaking, last_activity, reprompt_count
        print("UserStateChangedEvent.ev.new_state",ev.new_state)
        if ev.new_state == "speaking":
            user_speaking = True
        else:  # ev.new_state == "listening"
            user_speaking = False
            last_activity = time.time()

    #–– 4) listen for agent state changes (speaking vs idle/listening)
    @agent.on("agent_state_changed")
    def _on_agent_state(ev: AgentStateChangedEvent):
        nonlocal agent_speaking, last_activity
        print("AgentStateChangedEvent.ev.new_state",ev.new_state)
        if ev.new_state == "speaking" or ev.new_state == "thinking":
            agent_speaking = True
        else:  # ev.new_state in ("listening","idle")
            agent_speaking = False
            last_activity = time.time()
    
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
                        await agent.say(prompt)
                        reprompt_count += 1
                        last_activity = time.time()
                    else:
                        logger.info("Max reprompts reached -> ending call")
                        agent.userdata.call_ending_reason = "Call ended due to prolonged silence from caller"

                        await agent.say(
                            "Sorry, but I am unable to hear you at this time. "
                            "If you would like to speak to a licensed agent, you may do so by calling 844-502-0012. "
                            "Have a great day.",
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
        # agent=userdata.agents["transferpermissionagent"],
        room=ctx.room,
        room_input_options=RoomInputOptions(
            noise_cancellation=noise_cancellation.BVC(),
        ),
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
            "I am unable to continue at this time. You can speak with a licensed insurance agent by calling 844-502-0012. Have a great day.",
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
                if isinstance(current_agent, (PhoneNumberCollector)):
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
            'tenantId':'10446',
            'firstName': 'Sarah',
            'lastName': 'AI Agent',
            'emailAddress': 'sarah.ai@tranzact.net',
            'extension': '1234',
            'postLeadToMAQL': True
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
                        async with session.post(
                            web_service_url,
                            data=json_data,
                            headers={"Content-Type": "application/json"}
                        ) as response:
                            if response.status == 200:
                                logger.info("Conversation log sent successfully,call sid: {callId}")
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
    cli.run_app(WorkerOptions(
            entrypoint_fnc=entrypoint,
            agent_name="qualifier_agent",
            prewarm_fnc=prewarm,
            shutdown_process_timeout=240.0
        )
    )