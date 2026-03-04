import logging
import os
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .tools import update_email, validate_email, on_email_confirmed, on_email_not_given
from .prompts import EMAIL_REQUEST_MESSAGE
from agents.shared.tools.common_tools import update_zip,update_contact_information ,update_date_of_birth, update_gender, update_address,handle_off_track_question


logger = logging.getLogger("mutual-qualifier")

@register_agent("emailcollector")
class EmailCollector(BaseAgent):
    def __init__(self) -> None:
        current_dir = os.path.dirname(__file__)

        fallback_instructions = """
You are the Email Collector Agent. Ask for email (optional), validate/confirm, then deliver TCPA-aware closing message and end the call.
"""

        instructions = self.load_instructions(current_dir, fallback_instructions)

        super().__init__(
            instructions=instructions,
            tools=[update_email, validate_email, on_email_confirmed, on_email_not_given,update_zip,update_contact_information ,update_date_of_birth, update_gender, update_address,handle_off_track_question],
        )

    async def on_enter(self) -> None:
        self.session.userdata.call_end_stage = self.__class__.__name__.lower()

        # Initialize email collection attempt counter
        self.session.userdata.email_collection_attempts = 0

        await self.session.say("Now, would you like to optionally provide a contact email address?", allow_interruptions=False)