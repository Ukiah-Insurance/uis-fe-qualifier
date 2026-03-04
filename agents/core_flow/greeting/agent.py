import logging
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .prompts import GREETING_MESSAGE
from .tools import proceed_to_intent

logger = logging.getLogger("mutual-qualifier")

@register_agent("greetingagent")
class GreetingAgent(BaseAgent):
    """
    Agent that greets the caller by name and asks how they are
    Then transitions directly to IntentQualifier
    """
    def __init__(self):
        # Load instructions from the markdown file
        import os
        current_dir = os.path.dirname(__file__)
        
        fallback_instructions = """You are greeting the caller after collecting their name."""
        instructions = self.load_instructions(current_dir, fallback_instructions)
            
        super().__init__(
            instructions=instructions,
            tools=[proceed_to_intent]
        )

    async def on_enter(self) -> None:
        """Greet the caller by first name and ask how they are"""
        userdata = self.session.userdata
        first_name = userdata.customer_first_name or "there"
        
        await self.session.say(
            GREETING_MESSAGE.format(first_name=first_name),
            allow_interruptions=False
        )