import logging
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .tools import on_english_confirmed, end_call
from .prompts import LANGUAGE_CONFIRMATION_MESSAGE


logger = logging.getLogger("mutual-qualifier")

@register_agent("languageconfirmationagent")
class LanguageConfirmationAgent(BaseAgent):
    def __init__(self):
        # Load instructions from the markdown file
        import os
        current_dir = os.path.dirname(__file__)
        
        fallback_instructions = """You are a voice AI agent. A foreign language was detected.
        Your job is to confirm if the caller is willing to continue the call in English.
        Ask: 'We only offer the service in English. Do you want to continue in English?'
        If The Caller agrees to continue in English by saying "yes" or something do not say anything and transfer to the previous agent using the tool `on_english_confirmed`. Remember do not say anything to the caller.
        if they say anything else, use `end_call`."""
        instructions = self.load_instructions(current_dir, fallback_instructions)
            
        super().__init__(
            instructions=instructions,
            tools=[on_english_confirmed,end_call]
        )


    async def on_enter(self) -> None:
        self.session.userdata.call_end_stage = self.__class__.__name__.lower()
        await self.session.say(LANGUAGE_CONFIRMATION_MESSAGE)