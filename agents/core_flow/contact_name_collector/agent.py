import logging
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext, Agent
from agents.shared.base_agent import BaseAgent
from agents.shared.user_data import UserData
from agents.registry import register_agent
from .prompts import ENTRY_MESSAGE, END_CALL_MESSAGE, INCOMPLETE_NAME_ERROR, ENTRY_MESSAGE_1
from .tools import (
    check_transcription_confidence,
    update_first_name,
    update_last_name,
    on_contact_name_confirmed,on_contact_name_not_given
)
from agents.shared.tools.common_tools import (handle_off_track_question)

logger = logging.getLogger("mutual-qualifier")
RunContext_T = RunContext[UserData]


@register_agent("contactnamecollector")
class ContactNameCollector(BaseAgent):
    """
    Advanced name collection with confidence checking and spell-back logic.
    Collects both first and last name with sophisticated error handling.
    """

    def __init__(self) -> None:
        import os
        current_dir = os.path.dirname(__file__)

        fallback_instructions = "You are Voice Qualifier AI collecting first and last name."
        instructions = self.load_instructions(current_dir, fallback_instructions)

        super().__init__(
            instructions=instructions,
            tools=[
                check_transcription_confidence,
                update_first_name,
                update_last_name,
                on_contact_name_confirmed,on_contact_name_not_given,
                handle_off_track_question
            ]
        )

    async def on_enter(self) -> None:
        """Entry point - the greeting has already been done by InboundIntro"""
        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()

        # Reset name fields if running a name update flow
        if userdata.customer_update_name_flow:
            userdata.customer_first_name = None
            userdata.customer_last_name = None

        # -------------------------------
        # NEW: Use the unified flag
        # -------------------------------
        caller_for_self = getattr(userdata, "customer_calling_for_self", None)

        if caller_for_self is True:
            logger.info("ContactNameCollector: Caller is requesting coverage for SELF.")
            await self.session.say(ENTRY_MESSAGE, allow_interruptions=False)

        elif caller_for_self is False:
            logger.info("ContactNameCollector: Caller is requesting coverage for SOMEONE ELSE.")
            await self.session.say(ENTRY_MESSAGE_1, allow_interruptions=False)

        else:
            # Fallback if flag was not set (should rarely happen)
            logger.info("ContactNameCollector: customer_calling_for_self flag is NOT SET. Using self-prompt fallback.")
            await self.session.say(ENTRY_MESSAGE, allow_interruptions=False)
