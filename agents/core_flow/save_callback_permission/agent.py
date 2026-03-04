import logging
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from agents.shared.user_data import UserData
from .tools import on_tcpa_consent_given

logger = logging.getLogger("mutual-qualifier")


@register_agent("savecallbackpermission")
class SaveCallbackPermission(BaseAgent):
    """Agent to re-attempt TCPA consent if user initially said no or revoked consent."""

    def __init__(self):
        import os
        current_dir = os.path.dirname(__file__)

        fallback_instructions = """
        You are Voice Qualifier AI.
        Your task is to politely re-attempt obtaining TCPA consent from the user if it was previously not given or revoked.
        """

        instructions = self.load_instructions(current_dir, fallback_instructions)

        super().__init__(
            instructions=instructions,
            tools=[on_tcpa_consent_given],
        )

    async def on_enter(self) -> None:
        userdata = self.session.userdata
        phone = userdata.customer_phone or ""
        userdata.call_end_stage = self.__class__.__name__.lower()

        prompt = (
            "Would it be okay for a Colonial Penn representative to call you at the phone number you provided to talk about our insurance products? Such calls may be made using artificial or prerecorded telephone calls and messages and/or an automatic dialing system. Agreeing to this is not a condition of service but does allow us to follow up and provide the information you requested." 

        )

        await self.session.say(prompt, allow_interruptions=False)
