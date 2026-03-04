import logging
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext, Agent
from livekit.agents import get_job_context
from livekit import api
from agents.shared.base_agent import BaseAgent
from agents.shared.user_data import UserData
from agents.registry import register_agent
from .prompts import CONSENT_REQUEST_MESSAGE, CONSENT_DENIED_MESSAGE

logger = logging.getLogger("mutual-qualifier")
RunContext_T = RunContext[UserData]

@register_agent("saverecordingconsentcollector")
class SaveRecordingConsentCollector(BaseAgent):
    def __init__(self):
        # Load instructions from the markdown file
        import os
        current_dir = os.path.dirname(__file__)
        
        fallback_instructions = """You are Voice Qualifier AI collecting recording consent."""
        instructions = self.load_instructions(current_dir, fallback_instructions)
            
        super().__init__(
            instructions=instructions,
            tools=[]
        )

    async def on_enter(self) -> None:
        self.session.userdata.call_end_stage = self.__class__.__name__.lower()
        await self.session.say(CONSENT_REQUEST_MESSAGE, allow_interruptions=False)

    @function_tool()
    async def on_recording_consent_given(self, context: RunContext_T) -> Agent:
        userdata = context.userdata
        userdata.customer_recording_consent = True

        # Handle mid-call consent revocation scenario
        if userdata.customer_recording_revocation_flow:
            userdata.customer_recording_revocation_flow = None
            
            # Return to the previous agent if one was stored
            if userdata.prev_agent:
                class_name = userdata.prev_agent.__class__.__name__.lower()
                userdata.prev_agent = None
                return await self._transfer_to_agent(class_name, context)
            
            # Fallback to ContactNameCollector if no previous agent
            from agents.registry import AgentRegistry
            return AgentRegistry.get_agent("contactnamecollector")

        # Normal flow - new call, go to ContactNameCollector
        from agents.registry import AgentRegistry
        return AgentRegistry.get_agent("contactnamecollector")

    @function_tool()
    async def end_call(self) -> None:
        """Use this tool to indicate that consent has not been given and the call should end."""
        userdata = self.session.userdata
        reason = "unknown"

        name = userdata.customer_first_name or ""

        if userdata.customer_recording_revocation_flow:
            userdata.customer_recording_consent = False
            reason = "Recording consent revoked"
        elif not userdata.customer_recording_consent:
            userdata.customer_recording_consent = False
            reason = "Recording consent not given"
        else:
            userdata.customer_recording_consent = False
            reason = "Call ended without recording consent"

        userdata.call_ending_reason = reason

        await self.session.say(
            CONSENT_DENIED_MESSAGE.format(name=name), 
            allow_interruptions=False
        )
        
        try:
            job_ctx = get_job_context()
            if job_ctx and job_ctx.room:
                logger.error(f"Room Name: {job_ctx.room.name}")
                await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                    room=job_ctx.room.name
                ))
        except Exception as e:
            logger.error(f"Failed to delete room: {e}")
        
        await self.session.end()