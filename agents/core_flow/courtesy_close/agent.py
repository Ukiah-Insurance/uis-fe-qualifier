import logging
import asyncio
from livekit.agents import get_job_context
from livekit import api
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .prompts import COURTESY_CLOSE_MESSAGE

logger = logging.getLogger("mutual-qualifier")

@register_agent("courtesyclose")
class CourtesyClose(BaseAgent):
    def __init__(self):
        # Load instructions from the markdown file
        import os
        current_dir = os.path.dirname(__file__)

        fallback_instructions = """End the call courteously."""
        instructions = self.load_instructions(current_dir, fallback_instructions)

        super().__init__(
            instructions=instructions,
            tools=[]
        )

    async def on_enter(self) -> None:
        userdata = self.session.userdata
        # DATA-15285: Only use name when caller is calling for themselves
        caller_for_self = getattr(userdata, "customer_calling_for_self", True)
        name = userdata.customer_first_name or "" if caller_for_self else ""

        # Set call ending reason to stop silence monitor
        if not userdata.call_ending_reason:
            userdata.call_ending_reason = "Call ended via courtesy close"

        # Say the message and wait for completion
        speech_handle = await self.session.say(
            COURTESY_CLOSE_MESSAGE.format(name=name),
            allow_interruptions=False
        )
        await speech_handle  # Wait for speech to complete

        job_ctx = get_job_context()
        try:
            if job_ctx and job_ctx.room:
                room_name = job_ctx.room.name

                # Small delay to ensure audio is fully delivered
                await asyncio.sleep(1.0)

                # Disconnect from the room first
                await job_ctx.room.disconnect()

                # Then delete the room
                await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                    room=room_name
                ))
                logger.info(f"Successfully deleted room: {room_name}")
        except Exception as e:
            logger.error(f"Failed to delete room: {e}")