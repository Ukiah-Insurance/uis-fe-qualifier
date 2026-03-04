import logging
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext, Agent
from livekit.agents import stt
from livekit.plugins import deepgram, azure
from agents.shared.base_agent import BaseAgent
from agents.shared.user_data import UserData
from agents.registry import register_agent

from .prompts import (
    PHONE_REQUEST_MESSAGE,
    PHONE_REQUEST_FOR_OTHER_MESSAGE,
    ANI_CONFIRMATION_MESSAGE,
    ANI_CONFIRMATION_FOR_OTHER_MESSAGE,
    PHONE_CONFIRMATION_MESSAGE,
    PHONE_RETRY_MESSAGE
)

from .tools import (
    update_phone,
    confirm_ani_as_phone,
    validate_phone_number,
    on_phone_number_confirmed,
    on_phone_number_not_given
)

from agents.shared.tools.common_tools import update_zip, update_contact_information


logger = logging.getLogger("mutual-qualifier")
RunContext_T = RunContext[UserData]


@register_agent("phonenumbercollector")
class PhoneNumberCollector(BaseAgent):
    """
    Phone number collection that happens AFTER TCPA consent.
    After collecting the phone number, this agent routes to TransferPermissionAgent.
    """

    def __init__(self):
        # Load instructions from the markdown file
        import os
        current_dir = os.path.dirname(__file__)

        fallback_instructions = (
            "You are the Voice AI Qualifier responsible for collecting "
            "the caller's phone number after TCPA consent is obtained."
        )

        instructions = self.load_instructions(current_dir, fallback_instructions)
        
        # Create Flux STT specifically for phone number collection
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
            tools=[
                update_phone,
                confirm_ani_as_phone,
                validate_phone_number,
                on_phone_number_confirmed,
                on_phone_number_not_given,
                update_zip,
                update_contact_information
            ],
            stt=flux_stt  # Override STT for this agent
        )

    async def on_enter(self) -> None:
        """Entry point for phone number collection (AFTER TCPA consent)."""
        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()
        
        logger.info("PhoneNumberCollector: Using Flux STT model for improved phone number recognition")

        caller_for_self = getattr(userdata, "customer_calling_for_self", None)

        # ----------------------------------------------------
        # Logging context for debugging
        # ----------------------------------------------------
        if caller_for_self is True:
            logger.info("PhoneNumberCollector: Caller is requesting coverage for SELF.")
        elif caller_for_self is False:
            logger.info("PhoneNumberCollector: Caller is requesting coverage for SOMEONE ELSE.")
        else:
            logger.info("PhoneNumberCollector: customer_calling_for_self flag is NOT SET. Using fallback behavior.")

        # ANI logging


        if caller_for_self is False:
            # DATA-15285: When calling for someone else, still offer ANI confirmation
            if userdata.customer_ani and userdata.customer_ani.strip():
                ani = userdata.customer_ani.strip()
                logger.info(f"PhoneNumberCollector: ANI detected → {ani}. Asking caller (not insured) to confirm ANI.")
                await self.session.say(
                    ANI_CONFIRMATION_FOR_OTHER_MESSAGE.format(ani=ani),
                    allow_interruptions=False
                )
            else:
                logger.info("PhoneNumberCollector: No ANI detected. Asking caller for contact number.")
                await self.session.say(
                    PHONE_REQUEST_FOR_OTHER_MESSAGE,
                    allow_interruptions=False
                )
            return

        if caller_for_self is True and userdata.customer_ani and userdata.customer_ani.strip():
            ani = userdata.customer_ani.strip()
            name = userdata.customer_first_name or ""
            logger.info(f"PhoneNumberCollector: ANI detected → {ani}. Asking caller to confirm ANI.")
            await self.session.say(
                ANI_CONFIRMATION_MESSAGE.format(ani=ani, name=name),
                allow_interruptions=False
            )
        else:
            logger.info("PhoneNumberCollector: No ANI detected. Asking caller for phone number.")
            await self.session.say(
                PHONE_REQUEST_MESSAGE,
                allow_interruptions=False
            )
