import logging
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .prompts import ZIPCODE_REQUEST_MESSAGE, ZIPCODE_REQUEST_OTHER_MESSAGE
from .tools import (
    update_zip,
    confirm_zip,
    deny_zip
)

from agents.shared.tools.common_tools import (handle_off_track_question)
logger = logging.getLogger("mutual-qualifier")


@register_agent("zipcodecapture")
class ZipCodeCapture(BaseAgent):
    def __init__(self) -> None:
        import os
        current_dir = os.path.dirname(__file__)

        fallback_instructions = """
You are a Voice AI Qualifier.
Your single objective is to obtain and confirm the caller's 5-digit U.S. ZIP code.
"""

        instructions = self.load_instructions(current_dir, fallback_instructions)

        super().__init__(
            instructions=instructions,
            tools=[
                update_zip,
                confirm_zip,
                deny_zip,
                handle_off_track_question
            ]
        )

    async def on_enter(self) -> None:
        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()

        # Don't ask again if ZIP already collected and confirmed
        if getattr(userdata, "zip_confirmed", False):
            return

        # Simple prompt selection
        caller_for_self = getattr(userdata, "customer_calling_for_self", None)
        
        if caller_for_self is False:
            prompt = ZIPCODE_REQUEST_OTHER_MESSAGE
        else:
            prompt = ZIPCODE_REQUEST_MESSAGE

        logger.info(f"Asking for ZIP code: {prompt}")
        await self.session.say(prompt, allow_interruptions=True)
