import asyncio
import logging
import os
from livekit.agents import stt
from livekit.plugins import deepgram, azure
from livekit.agents.llm import function_tool
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .prompts import ENTRY_MESSAGE


# Import tools
from .tools import (
    caller_is_self,
    caller_is_other
)
from agents.shared.tools.common_tools import (handle_off_track_question)


logger = logging.getLogger("mutual-qualifier")


@register_agent("inboundintro")
class InboundIntro(BaseAgent):
    """
    Colonial Penn Inbound Intro Agent
    """

    def __init__(self):
        current_dir = os.path.dirname(__file__)

        fallback_instructions = """
            You are Colleen, the InboundIntro agent for Colonial Penn.

            Responsibilities:
            1. Deliver the official greeting.
            2. Inform caller that the call is recorded.
            3. Detect if caller is an existing customer → call `existing_customer_detected`.
            4. Otherwise determine:
                - calling for self → `caller_is_self`
                - calling for someone else → `caller_is_other`
        """
        # Create STT adapter for multi-lingual support
        stt_adapter = stt.FallbackAdapter(
            [
                deepgram.STT(  # Primary STT with nova-3 for multi-lingual support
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
        instructions = self.load_instructions(current_dir, fallback_instructions)

        super().__init__(
            instructions=instructions,
            tools=[
                caller_is_self,
                caller_is_other,
                handle_off_track_question
            ],
            stt=stt_adapter  # Override STT for this agent. Removed flux to enable multi-lingual support
        )

    async def on_enter(self) -> None:
        """Entry point when the agent becomes active."""
        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()
        userdata.customer_recording_consent = True

        await asyncio.sleep(1.0)
        logger.info("InboundIntro: delivering greeting")

        await self.session.say(ENTRY_MESSAGE, allow_interruptions=False)
