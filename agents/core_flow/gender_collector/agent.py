import logging
import os
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .tools import update_gender, validate_gender, on_gender_confirmed, on_gender_not_confirmed, on_gender_not_given, handle_unclear_response, handle_presence_acknowledgment
from .prompts import (
    GENDER_REQUEST_SELF_MESSAGE,
    GENDER_REQUEST_OTHER_MESSAGE,
    GENDER_REQUEST_FALLBACK_MESSAGE
)
from agents.shared.tools.common_tools import (
    update_zip,
    update_contact_information,
    update_date_of_birth,
    handle_off_track_question
)

logger = logging.getLogger("mutual-qualifier")


@register_agent("gendercollector")
class GenderCollector(BaseAgent):
    def __init__(self) -> None:
        current_dir = os.path.dirname(__file__)

        fallback_instructions = """
You are the Gender Collector Agent.
Your tasks:
1. Ask for gender.
2. Confirm the gender.
3. Perform eligibility review using State + Age + Gender.
"""

        instructions = self.load_instructions(current_dir, fallback_instructions)

        super().__init__(
            instructions=instructions,
            tools=[
                handle_presence_acknowledgment,  # MUST be first - handles "Are you still there?" responses
                update_gender,
                validate_gender,
                on_gender_confirmed,
                on_gender_not_confirmed,
                on_gender_not_given,
                handle_unclear_response,
                update_zip,
                update_contact_information,
                update_date_of_birth,
                handle_off_track_question
            ],
        )

    async def on_enter(self) -> None:
        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()

        caller_for_self = getattr(userdata, "customer_calling_for_self", None)

        # ----------------------------------------------------
        # Logging + prompt selection
        # ----------------------------------------------------
        if caller_for_self is True:
            logger.info("GenderCollector: Caller is requesting coverage for SELF.")
            prompt = GENDER_REQUEST_SELF_MESSAGE

        elif caller_for_self is False:
            logger.info("GenderCollector: Caller is requesting coverage for SOMEONE ELSE.")
            prompt = GENDER_REQUEST_OTHER_MESSAGE

        else:
            # Fallback if no flag set (this should rarely happen)
            logger.info("GenderCollector: customer_calling_for_self flag is NOT SET. Using default prompt.")
            prompt = GENDER_REQUEST_FALLBACK_MESSAGE

        await self.session.say(prompt, allow_interruptions=False)
