import logging
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext, Agent
from livekit.agents import get_job_context
from livekit import api
from livekit.agents import stt
from livekit.plugins import deepgram, azure
from agents.shared.base_agent import BaseAgent
from agents.shared.user_data import UserData
from agents.registry import register_agent
from .prompts import SAVE_PHONE_REQUEST_MESSAGE, PHONE_CONFIRMATION_MESSAGE, PHONE_NOT_PROVIDED_MESSAGE
from agents.shared.tools.common_tools import update_zip,update_contact_information
from .tools import (
    save_update_phone,  # Use our own update tool
    validate_phone_number,
    on_phone_number_confirmed,
    on_phone_number_not_given
)


logger = logging.getLogger("mutual-qualifier")
RunContext_T = RunContext[UserData]

@register_agent("savephonenumbercollector")
class SavePhoneNumberCollector(BaseAgent):
    def __init__(self):
        # Load instructions from the markdown file
        import os
        current_dir = os.path.dirname(__file__)
        
        fallback_instructions = """You are a Save the Call Agent collecting phone numbers."""
        instructions = self.load_instructions(current_dir, fallback_instructions)
        flux_stt = stt.FallbackAdapter(
            [
                deepgram.STTv2(
                    model="flux-general-en",
                    mip_opt_out=True, 
                    eot_timeout_ms=8000,
                    eot_threshold=0.85
                ),  # Primary STT for phone number collection
                deepgram.STT(  # Fallback to nova-3 if flux fails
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
                azure.STT()  # Final fallback to Azure
            ]
        )  
        super().__init__(
            instructions=instructions,
            tools=[save_update_phone,update_zip,update_contact_information,on_phone_number_not_given,on_phone_number_confirmed,validate_phone_number
            ],
            stt=flux_stt  # Override STT for this agent
        )

    async def on_enter(self) -> None:
        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()

        if userdata.customer_update_phone_number:
            logger.info(f"SavePhoneNumberCollector - Clearing phone data for update flow")
            userdata.customer_phone = None
            userdata.customer_transcript_phone = None
        
        await self.session.say(SAVE_PHONE_REQUEST_MESSAGE, allow_interruptions=False)

 

   