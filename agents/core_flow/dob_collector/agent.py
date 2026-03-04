import logging
import os
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent

from .tools import update_dob, validate_dob, on_dob_confirmed, on_dob_not_given, on_dob_not_confirmed, on_dob_incorrect, handle_presence_acknowledgment
from agents.shared.tools.common_tools import (
    update_zip,
    update_contact_information,
    handle_off_track_question
)
from .prompts import (
    DOB_REQUEST_SELF_MESSAGE,
    DOB_REQUEST_OTHER_MESSAGE,
    DOB_REQUEST_FALLBACK_MESSAGE
)

logger = logging.getLogger("mutual-qualifier")


@register_agent("dobcollector")
class DOBCollector(BaseAgent):
    def __init__(self) -> None:
        current_dir = os.path.dirname(__file__)

        fallback_instructions = """
You are the DOB Collector Agent.
Your job:
1. Ask for the caller's date of birth.
2. Normalize the DOB where possible.
3. Calculate age from the DOB.
4. Confirm the DOB.
5. After confirmation, route to GenderCollector.
Do NOT perform eligibility checks here.
"""

        instructions = self.load_instructions(current_dir, fallback_instructions)

        super().__init__(
            instructions=instructions,
            tools=[
                update_dob,
                validate_dob,
                on_dob_confirmed,
                on_dob_not_given,
                on_dob_not_confirmed,
                on_dob_incorrect,
                handle_presence_acknowledgment,
                update_zip,
                update_contact_information,
                handle_off_track_question
            ],
        )

    async def on_enter(self) -> None:
        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()

        customer_name = userdata.customer_first_name or "there"
        caller_for_self = getattr(userdata, "customer_calling_for_self", None)

        # -------------------------------
        # Logging + prompt selection
        # -------------------------------
        if caller_for_self is True:
            logger.info("DOBCollector: Caller is requesting coverage for SELF.")
            prompt = DOB_REQUEST_SELF_MESSAGE.format(customer_name=customer_name)

        elif caller_for_self is False:
            logger.info("DOBCollector: Caller is requesting coverage for SOMEONE ELSE.")
            prompt = DOB_REQUEST_OTHER_MESSAGE

        else:
            # fallback (should be rare—flag always set in InboundIntro)
            logger.info("DOBCollector: customer_calling_for_self is NOT SET. Using default self-prompt.")
            prompt = DOB_REQUEST_FALLBACK_MESSAGE.format(customer_name=customer_name)

        await self.session.say(prompt, allow_interruptions=False)
