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

        is_open = working_start <= current_hour < working_end
        start_time_str = format_12hour(working_start)
        end_time_str = format_12hour(working_end)

        if not is_open:
            hours_message = f"Our business hours are {start_time_str} to {end_time_str} Eastern. "
        else:
            hours_message = ""

        logger.info(f"Business hours check: is_open={is_open}, message='{hours_message}'")
        return is_open, hours_message

    except Exception as e:
        logger.error(f"Error checking business hours: {e}")
        # Default to closed to be safe
        return False, "Please contact us during our regular business hours. "

class RequestsClient:
    def __init__(self, base_url: str = None, api_key: str = None):
        self.base_url = base_url or os.getenv("AGENTPERFORMANCE_AI_API_BASE_URL")
        self.api_key = api_key or os.getenv("AGENTPERFORMANCE_AI_TENANT") 
        if not self.base_url or not self.api_key:
            logger.warning("Missing API configuration - some features may not work")
        self.timeout = aiohttp.ClientTimeout(total=30)  # 30 second timeout

    async def make_request(self, method: str, endpoint: str, data: dict = None) -> dict:
        """Make an async HTTP request"""
        try:
            url = f"{self.base_url}/{endpoint.lstrip('/')}"
            headers = {
                "Content-Type": "application/json",
                "x-tenant-id": self.api_key
            }
            
            async with aiohttp.ClientSession(timeout=self.timeout) as session:
                if method.upper() == "GET":
                    async with session.get(url, headers=headers, params=data or {}) as response:
                        response_text = await response.text()
                        logger.info(f"API Response: {response_text}")
                        return {"status": response.status, "data": json.loads(response_text) if response_text else {}}
                elif method.upper() == "POST":
                    async with session.post(url, headers=headers, json=data or {}) as response:
                        response_text = await response.text()
                        logger.info(f"API Response: {response_text}")
                        return {"status": response.status, "data": json.loads(response_text) if response_text else {}}
                else:
                    raise ValueError(f"Unsupported HTTP method: {method}")
                    
        except asyncio.TimeoutError:
            logger.error(f"Request timeout for {method} {endpoint}")
            return {"status": 408, "data": {"error": "Request timeout"}}
        except aiohttp.ClientError as e:
            logger.error(f"Client error for {method} {endpoint}: {e}")
            return {"status": 500, "data": {"error": str(e)}}
        except json.JSONDecodeError as e:
            logger.error(f"JSON decode error for {method} {endpoint}: {e}")
            return {"status": 500, "data": {"error": "Invalid JSON response"}}
        except Exception as e:
            logger.error(f"Unexpected error for {method} {endpoint}: {e}")
            return {"status": 500, "data": {"error": str(e)}}

    async def post(self, endpoint: str, data: dict = None) -> dict:
        return await self.make_request("POST", endpoint, data)

    async def get(self, endpoint: str, params: dict = None) -> dict:
        return await self.make_request("GET", endpoint, params)


# Initialize the client
api_client = RequestsClient()

# Import UserData from shared module  
from agents.shared.user_data import UserData

RunContext_T = RunContext[UserData]

def load_serviceable_zips() -> set:
    """Load serviceable ZIP codes from CSV file"""
    try:
        # Get the directory where this script is located
        script_dir = os.path.dirname(os.path.abspath(__file__))
        csv_path = os.path.join(script_dir, "serviceable_zips.csv")
        
        if not os.path.exists(csv_path):
            logger.warning(f"serviceable_zips.csv not found at {csv_path}")
            return set()
        
        df = pd.read_csv(csv_path)
        # Convert ZIP codes to strings and remove any spaces/formatting
        zip_codes = set(str(zip_code).strip() for zip_code in df.iloc[:, 0] if pd.notna(zip_code))
        logger.info(f"Loaded {len(zip_codes)} serviceable ZIP codes")
        return zip_codes
    except Exception as e:
        logger.error(f"Error loading serviceable ZIP codes: {e}")
        return set()

# Load serviceable ZIP codes at module level
SERVICEABLE_ZIPS = load_serviceable_zips()

def validate_and_get_state_from_zip(zip_code: str) -> tuple[str, bool]:
    """
    Validate ZIP code and get state information
    Returns: (state_abbreviation, is_serviceable)
    """
    try:
        # Clean the ZIP code
        clean_zip = re.sub(r'\D', '', zip_code)
        
        if len(clean_zip) != 5:
            logger.info(f"Invalid ZIP code length: {clean_zip}")
            return "", False
        
        # Check if ZIP is serviceable
        is_serviceable = clean_zip in SERVICEABLE_ZIPS
        logger.info(f"ZIP {clean_zip} serviceable: {is_serviceable}")
        
        # Get state information using pgeocode
        nomi = pgeocode.Nominatim('us')
        location = nomi.query_postal_code(clean_zip)
        
        if location is None or pd.isna(location.state_code):
            logger.info(f"Could not find state for ZIP: {clean_zip}")
            return "", False
        
        state_code = location.state_code
        logger.info(f"ZIP {clean_zip} is in state: {state_code}")
        
        return state_code, is_serviceable
        
    except Exception as e:
        logger.error(f"Error validating ZIP code {zip_code}: {e}")
        return "", False

# Define the non-migrated BaseAgent class that the remaining agents will inherit from
class BaseAgent(Agent):
    def __init__(self, instructions=None, tools=None, **kwargs):
        # Add common tools to whatever tools are passed in
        all_tools = []  # These tools are now in shared/tools.py and imported by modular agents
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