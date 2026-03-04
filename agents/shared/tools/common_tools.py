import logging
import aiohttp
import os
import re
import pandas as pd
import pgeocode
from typing import Annotated
from pydantic import Field
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from ..user_data import UserData
from pathlib import Path
from llama_index.core import (
    SimpleDirectoryReader,
    StorageContext,
    VectorStoreIndex,
    load_index_from_storage,
    Settings,
    Document
)
from llama_index.embeddings.openai import OpenAIEmbedding

from livekit.agents import get_job_context
from livekit import api
import asyncio
from livekit import agents,rtc
import pytz
from datetime import datetime, timezone
    

logger = logging.getLogger("mutual-qualifier")

RunContext_T = RunContext[UserData]

Settings.embed_model = OpenAIEmbedding(model="text-embedding-3-small")

SIP_TRUNK_ID = os.getenv("LIVEKIT_SIP_OUTBOUND_TRUNK")  # SIP trunk for outbound calls
SUPERVISOR_PHONE_NUMBER = os.getenv("LIVEKIT_SUPERVISOR_PHONE_NUMBER") 

# Define paths early
THIS_DIR = Path(__file__).parent
DATA_DIR = THIS_DIR.parent.parent.parent / "data"

def create_faq_documents():
    """Parse FAQ file and create separate documents for each Q&A pair"""
    faq_docs = []
    # Use the correct path to data directory
    faq_file = DATA_DIR / "faqs.txt"
    
    if not faq_file.exists():
        logger.error(f"FAQ file not found: {faq_file}")
        return []
    
    with open(faq_file, 'r', encoding='utf-8') as f:
        content = f.read()
    
    # Split by numbered questions (1., 2., 3., etc.) and handle Q: A: format
    import re
    qa_pairs = re.split(r'\n(\d+)\.\s+', content)[1:]  # Skip first empty part
    
    # Process pairs: [number, question+answer, number, question+answer, ...]
    for i in range(0, len(qa_pairs), 2):
        if i + 1 < len(qa_pairs):
            number = qa_pairs[i]
            qa_content = qa_pairs[i + 1].strip()
            
            # Parse Q: A: format
            q_match = re.search(r'Q:\s*(.+?)(?=\s*A:|$)', qa_content, re.DOTALL)
            a_match = re.search(r'A:\s*(.+)', qa_content, re.DOTALL)
            
            if q_match and a_match:
                question = q_match.group(1).strip()
                answer = a_match.group(1).strip()
                
                # Clean up multi-line content
                question = ' '.join(question.split())
                answer = ' '.join(answer.split())
                
                # Create a clean Q&A document
                doc_text = f"Q: {question}\nA: {answer}"
                faq_docs.append(Document(
                    text=doc_text, 
                    metadata={
                        "source": f"faq_{number}",
                        "question": question,
                        "answer": answer
                    }
                ))
                logger.info(f"Created FAQ document {number}: {question[:50]}...")
            else:
                logger.warning(f"Could not parse Q&A format for FAQ {number}")
    
    logger.info(f"Created {len(faq_docs)} FAQ documents")
    return faq_docs

# Storage directory for RAG system
PERSIST_DIR = THIS_DIR / "query-engine-storage"

# RAG system - DISABLED (FAQ handling now via LLM node interception)
# Initialize minimal placeholder variables for backwards compatibility
index = None
query_engine = None
rag_cache = {}
logger.info("RAG system disabled - FAQ handling now via LLM node interception")

# FAQ System Prompt Builder for Pipeline Integration
def get_faq_instructions(userdata) -> str:
    """Get FAQ instructions to inject into agent system prompts"""
    faq_file = DATA_DIR / "faqs.md"
    
    if not faq_file.exists():
        logger.warning(f"FAQ markdown file not found: {faq_file}")
        return ""
    
    try:
        with open(faq_file, 'r', encoding='utf-8') as f:
            faq_content = f.read()
    except Exception as e:
        logger.error(f"Failed to read FAQ file: {e}")
        return ""

    # Build customer context for variable substitution
    customer_context = f"""
**CUSTOMER VARIABLES FOR FAQ SUBSTITUTION:**
- Customer First Name: {userdata.customer_first_name or '[Not provided]'}
- Customer Last Name: {userdata.customer_last_name or '[Not provided]'}  
- Customer Phone: {userdata.customer_phone or '[Not provided]'}
- Customer State: {userdata.customer_state or '[Not confirmed - ask if needed for state-specific questions]'}
- Campaign Phone: 800-364-4016
- Entity Name: TZ Insurance Solutions LLC
"""

    return f"""

**IMPORTANT: FAQ HANDLING SYSTEM**

{customer_context}

**FAQ DETECTION & RESPONSE PROTOCOL:**
Before responding to ANY user input, check if it matches these FAQ topics:

{faq_content}

**RESPONSE RULES:**
1. If user is asking an FAQ question → Use the EXACT scripted response with variable substitution + continue your primary task
2. If user is answering your question → Process normally (ignore FAQs)
3. Use EXACT FAQ language - do not paraphrase compliance content
4. After FAQ response, seamlessly continue with your agent's primary objective

**FAQ RESPONSE PROTOCOL:**
- Provide FAQ responses to ALL customers regardless of their state
- No state validation required - give the same answer to everyone
- Remove state-specific prefixes like "(California Resident)" when responding

**VARIABLE REPLACEMENT:**
- Replace `<Beneficiary Name>` with customer first name
- Replace `[Last Name]` with customer last name
- Replace `[Customer Phone Number]` with customer phone
- Replace `<Campaign Phone Number>` with 800-364-4016
- Replace `<Entity Name>` with TZ Insurance Solutions LLC
- Replace `<Consumer Name>` with customer first name
"""

# RAG helper functions (DEPRECATED - keeping for backwards compatibility)
async def query_rag(query: str) -> str:
    """DEPRECATED: RAG system disabled - FAQ handling now via LLM node interception"""
    logger.warning(f"query_rag is deprecated for query: '{query}' - FAQ handling now automatic via LLM node interception")
    return "I don't have specific information about that, but a licensed insurance agent can help you."

# has_faq_content removed - redundant with query_rag

# @function_tool()
# async def handle_faq_response(
#     faq_response: str,
#     should_end_call: bool = False,
#     context: RunContext_T = None
# ) -> str:
#     """Universal FAQ handler - use when user asks any FAQ question. Provide exact scripted response."""
#     await context.session.say(faq_response, allow_interruptions=True)
#     logger.info(f"FAQ response provided: {faq_response[:100]}...")
    
#     if should_end_call:
#         logger.info("Ending call due to FAQ response (e.g., DNC request)")
#         # Transition to courtesy close agent
#         from agents.registry import AgentRegistry
#         context.session.update_agent(AgentRegistry.get_agent("courtesyclose"))
    
#     # Return clear instruction to continue without repeating FAQ
#     return "FAQ question answered. Now continue with your primary agent task without repeating the FAQ response."

@function_tool()
async def ask_customer_state(context: RunContext_T) -> str:
    """Ask customer what state they're calling from for state-specific FAQ questions."""
    await context.session.say("What state are you calling from? This helps me provide you with the correct information for your state.", allow_interruptions=True)
    logger.info("Asked customer for their state for state-specific FAQ")
    return "State question asked. Wait for customer to respond with their state, then store it in customer_state field and provide the appropriate state-specific FAQ response."

@function_tool()
async def handle_user_question(user_input: str, context: RunContext_T) -> str:
    """Generic tool to handle user questions with FAQ responses"""
    # Process any questions and provide FAQ response
    rag_response = await query_rag(user_input)
    logger.info(f"RAG response: {rag_response}")
    
    if rag_response and "I don't have specific information" not in rag_response:
        # Make the agent actually SAY the FAQ response
        await context.session.say(rag_response, allow_interruptions=True)
        return "I answered the user's question. Now continue with your primary task (name collection, phone collection, etc.) based on what information they provided in their message."
    
    # If no FAQ content found, let normal conversation flow continue
    return "No FAQ question detected. Continue with your primary task."

# Removed redundant extraction functions - using existing proven methods in UserData

@function_tool
async def other_language_detected(query: str, context: RunContext) -> str:
    """Called when a language other than English detected.
    Transitions to LanguageConfirmationAgent to ask if user can continue in English."""
    logger.info(f"=== other_language_detected function called with query: {query}")
    try:
        logger.info(f"Language detection input: {query}")
        
        # Remove or lower the word count check - Spanish greetings are often short
        # "Hola" is 1 word but clearly Spanish
        # Only skip if it's just a single letter or number
        if len(query.strip()) < 2:
            logger.info("Input too short (< 2 characters) for language detection")
            return "Input too short for reliable language detection. Continuing conversation in English."

        # Inform user we're checking
        await context.session.say("Please wait for a minute", allow_interruptions=False)
        
        # Initialize detection variables
        azure_detected_language = None
        detected_iso_code = None
        confidence = 0.0
        
        try:
            # Get Azure Language Service credentials from environment
            language_key = os.getenv("AZURE_LANGUAGE_KEY")
            language_endpoint = os.getenv("AZURE_LANGUAGE_ENDPOINT", "https://api.cognitive.microsofttranslator.com")
            
            logger.info(f"language key: {language_key[:20]}..." if language_key else "NOT SET")
            logger.info(f"language_endpoint: {language_endpoint}")
            
            # Prepare request for Azure Language Detection
            headers = {
                "Ocp-Apim-Subscription-Key": language_key,
                "Content-Type": "application/json"
            }

            # Prepare the data payload
            data = {
                "kind": "LanguageDetection",
                "analysisInput": {"documents": [{"id": "1", "text": query}]}
            }

            # Make async request to Azure Language Detection
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"{language_endpoint}/language/:analyze-text?api-version=2024-11-15-preview",
                    headers=headers,
                    json=data,
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as response:
                    # Get HTTP status code
                    status_code = response.status
                    logger.info(f"Azure API status_code: {status_code}")

                    # Parse the JSON payload
                    json_body = await response.json()
                    logger.info(f"Azure API json_body: {json_body}")

                    # Extract the document result
                    docs = json_body.get("results", {}).get("documents", [])
                    if docs:
                        doc = docs[0]
                        logger.info(f"Azure API doc: {doc}")

                        # Pull out ISO code & confidence
                        detected_lang = doc.get("detectedLanguage", {})
                        azure_detected_language = detected_lang.get("name")
                        detected_iso_code = detected_lang.get("iso6391Name")
                        confidence = detected_lang.get("confidenceScore", 0.0)
                        
                        logger.info("="*60)
                        logger.info(f"LANGUAGE DETECTION RESULTS:")
                        logger.info(f"  detected_iso_code: {detected_iso_code}")
                        logger.info(f"  azure_detected_language: {azure_detected_language}")
                        logger.info(f"  confidence: {confidence}")
                        logger.info("="*60)
                    else:
                        logger.error("No documents in Azure response")

        except Exception as e:
            logger.error(f"Error in Azure language detection: {e}")
            import traceback
            logger.error(f"Traceback: {traceback.format_exc()}")

        # Check if we detected a non-English language with high confidence
        # Lowered confidence threshold to 0.7 for short phrases
        if detected_iso_code and detected_iso_code != "en" and confidence > 0.7:
            logger.info(f"✓ Non-English language confirmed: {detected_iso_code} ({azure_detected_language}) with {confidence} confidence")
            
            userdata: UserData = context.userdata
            userdata.prev_agent = context.session.current_agent

            # ⭐⭐⭐ CRITICAL: Store language in userdata for end_call() to use later ⭐⭐⭐
            userdata.language = detected_iso_code  # e.g., "es" for Spanish
            userdata.detected_language_name = azure_detected_language  # e.g., "Spanish"
            userdata.language_confidence = confidence
            
            logger.info(f"✓ STORED IN USERDATA:")
            logger.info(f"   userdata.language = '{userdata.language}'")
            logger.info(f"   userdata.detected_language_name = '{userdata.detected_language_name}'")
            logger.info(f"   userdata.language_confidence = {userdata.language_confidence}")
            logger.info(f"   userdata.prev_agent = {userdata.prev_agent.__class__.__name__}")

            # Transition to LanguageConfirmationAgent
            logger.info("✓ Transitioning to LanguageConfirmationAgent")
            from agents.registry import AgentRegistry
            return AgentRegistry.get_agent("languageconfirmationagent")
        
        # Language is English or confidence is too low
        logger.info(f"Language check passed. Continuing in English. Detected: {azure_detected_language} ({detected_iso_code}) with {confidence} confidence")
        return f"Language check passed. Continuing in English. Detected {azure_detected_language}."
        
    except Exception as e:
        logger.error(f"Error in language detection fallback: {e}")
        import traceback
        logger.error(f"Traceback: {traceback.format_exc()}")
        return f"Language detection error: {str(e)}"
    
@function_tool()
async def revoke_recording_consent(context: RunContext_T):
    """Called when a user revokes their Recording Consent mid-call."""
    # Use the registry to get the modular agent
    from agents.registry import AgentRegistry
    context.userdata.prev_agent = context.session.current_agent
    context.userdata.customer_recording_revocation_flow = True
    return AgentRegistry.get_agent("saverecordingconsentcollector")

@function_tool()
async def reenter_contact_name_details(context: RunContext_T):
    """
    Called when the user wants to change their first name or last name mid-call.
    This tool redirects to the NameCollector agent to recollect name info and then returns to the previous agent.
    """
    # Use the registry to get the modular agent
    from agents.registry import AgentRegistry
    context.userdata.prev_agent = context.session.current_agent
    context.userdata.customer_update_name_flow = True
    return AgentRegistry.get_agent("contactnamecollector")



# @function_tool()
# async def update_zip(
#     zip: Annotated[str, Field(description="The customer's zip code")],
#     context: RunContext_T,
# ) -> str:
#     """Called when the user provides their Zip Code."""
#     user_message = zip.strip()

#     # Clean up input
#     cleaned_text = re.sub(r'[,\-\.\(\)\s\+]+', '', user_message)

#     # Extract 5-digit ZIP
#     FIVE_DIGIT_RE = re.compile(r"(?<!\d)\d{5}(?!\d)")
#     zip_match = FIVE_DIGIT_RE.search(cleaned_text)
#     if not zip_match:
#         return "I couldn't find a valid 5-digit zip code in your response. Please provide your zip code again."

#     zip_code = zip_match.group(0)
#     userdata = context.userdata

#     # Always update ZIP and related state info
#     userdata.customer_zip = zip_code
#     nomi = pgeocode.Nominatim('us')
#     location = nomi.query_postal_code(zip_code)
#     userdata.customer_state = str(location.state_code) if not pd.isna(location.state_code) else None
#     logger.info(f"customer state: {userdata.customer_state}")

#     if userdata.customer_state and userdata.customer_state not in ["MT", "PR", "CT"]:
#         userdata.customer_state_valid = True
#     else:
#         userdata.customer_state_valid = False

#     return f"The zip code is updated to {zip_code}"


@function_tool()
async def update_zip(context: RunContext_T) -> str:
    """
    Called when the user wants to update their ZIP code mid-call.
    This redirects to SaveZipCodeCollector to recollect ZIP and then returns to previous agent.
    """
    from agents.registry import AgentRegistry
    
    logger.info("Customer requested ZIP code update")
    
    # Store the current agent to return to after ZIP update
    context.userdata.prev_agent = context.session.current_agent
    
    # Set flag to indicate this is an update flow
    context.userdata.customer_update_zipcode = False
    
    
    # Route to ZIP collector
    return AgentRegistry.get_agent("savezipcodecollector")

@function_tool()
async def update_contact_information(context: RunContext_T):
    """
    Called when the user wants to change their phone number mid-call.
    This tool redirects to the SavePhoneNumberCollector agent to recollect phone number and then returns to the previous agent.
    """
    # Use the registry to get the modular agent
    from agents.registry import AgentRegistry
    context.userdata.prev_agent = context.session.current_agent
    logger.info(f"Previous Agent: {context.userdata.prev_agent}")
    context.userdata.customer_update_phone_number = False
    return AgentRegistry.get_agent("savephonenumbercollector")

@function_tool()
async def update_date_of_birth(context: RunContext_T):
    """
    Called when the user wants to update their Date of Birth mid-call.
    Redirects to DOBCollector and then returns to the previous agent.
    """
    from agents.registry import AgentRegistry
    context.userdata.prev_agent = context.session.current_agent
    context.userdata.customer_update_dob = True
    return AgentRegistry.get_agent("dobcollector")


@function_tool()
async def update_gender(context: RunContext_T):
    """
    Called when the user wants to update their gender mid-call.
    Redirects to GenderCollector and then back to previous agent.
    """
    from agents.registry import AgentRegistry
    context.userdata.prev_agent = context.session.current_agent
    context.userdata.customer_update_gender = True
    return AgentRegistry.get_agent("gendercollector")


@function_tool()
async def update_email(context: RunContext_T):
    """
    Called when the user wants to update their email mid-call.
    Redirects to EmailCollector and then back to previous agent.
    """
    from agents.registry import AgentRegistry
    context.userdata.prev_agent = context.session.current_agent
    context.userdata.customer_update_email = True
    return AgentRegistry.get_agent("emailcollector")


@function_tool()
async def update_tcpa_consent(context: RunContext_T):
    """
    Called when the user wants to revoke or grant TCPA consent mid-call.
    This redirects to CallbackPermission agent to handle the consent change.
    """
    from agents.registry import AgentRegistry
    context.userdata.prev_agent = context.session.current_agent
    context.userdata.customer_update_tcpa_consent = True
    
    logger.info(f"Customer requested TCPA consent change. Previous agent: {context.userdata.prev_agent.__class__.__name__}")
    
    # Clear any existing consent status to force re-collection
    context.userdata.customer_tcpa_consent = None
    context.userdata.customer_tcpa_authorization = None
    
    return AgentRegistry.get_agent("callbackpermission")


@function_tool()
async def update_address(context: RunContext_T):
    """
    Called when the user wants to update their address mid-call.
    Redirects to AddressCollector and then back to previous agent.
    """
    from agents.registry import AgentRegistry
    context.userdata.prev_agent = context.session.current_agent
    context.userdata.customer_update_address = True
    return AgentRegistry.get_agent("addresscollector")

@function_tool()
async def update_customer_calling_for_self(
    calling_for_self: Annotated[bool, Field(description="""CRITICAL: Interpret the user's statement to determine if they're calling for themselves or someone else.
    
    Pass True when user says:
    - "I'm actually calling for myself"
    - "Actually, it's for me"
    - "Sorry, I meant for myself"
    - "This is for my own insurance"
    - "I need insurance for myself"
    - "Not for someone else, for me"
    
    Pass False when user says:
    - "I'm actually calling for someone else"
    - "Actually, it's for my mother/father/spouse"
    - "Sorry, I meant for someone else"
    - "This is for another person"
    - "I'm calling on behalf of someone"
    - "Not for me, for someone else"
    """)],
    context: RunContext_T,
):
    """
    Handle when caller changes who they're calling for mid-flow.
    This resets all collected personal information and restarts from name collection.
    
    IMPORTANT: The LLM must interpret the user's statement and pass:
    - True if calling for themselves
    - False if calling for someone else
    """
    userdata = context.userdata
    
    # Check if this is actually a change
    current_calling_for_self = getattr(userdata, 'customer_calling_for_self', None)
    
    # If no change, just acknowledge and continue
    if current_calling_for_self == calling_for_self:
        logger.info(f"No change in calling_for_self status: {calling_for_self}")
        if calling_for_self:
            await context.session.say(
                "You're already set as calling for yourself. Let's continue.",
                allow_interruptions=False
            )
        else:
            await context.session.say(
                "You're already set as calling for someone else. Let's continue.",
                allow_interruptions=False
            )
        # Return None to stay in current agent when no change
        return None
    
    logger.info(f"Changing calling_for_self from {current_calling_for_self} to {calling_for_self}")
    
    # Update the flag
    userdata.customer_calling_for_self = calling_for_self
    
    # Reset all personal information that may have been collected
    logger.info("Resetting all collected personal information due to calling_for_self change")
    
    # Reset name information
    userdata.customer_first_name = None
    userdata.customer_last_name = None
    userdata.customer_full_name = None
    userdata.name_confirmed = False
    
    # Reset contact information
    userdata.customer_phone = None
    userdata.phone_confirmed = False
    
    # Reset demographic information
    userdata.customer_date_of_birth = None
    userdata.customer_age = None
    userdata.customer_valid_age = None
    userdata.dob_confirmed = False
    
    userdata.customer_gender = None
    userdata.gender_confirmed = False
    userdata.gender_retry_count = 0
    userdata.gender_refusal_count = 0
    
    # Reset location information
    userdata.customer_zip = None
    userdata.customer_state = None
    userdata.customer_state_valid = None
    userdata.zip_confirmed = False
    
    # Reset address information
    userdata.customer_address = None
    userdata.customer_city = None
    userdata.address_confirmed = False
    
    # Reset email
    userdata.customer_email = None
    userdata.email_confirmed = False
    
    # Reset eligibility flags that depend on personal info
    userdata.customer_eligible = None
    
    # Inform the user about the change
    if calling_for_self:
        message = "I understand you're now calling about insurance for yourself. Let me start over and collect your information."
    else:
        message = "I understand you're now calling about insurance for someone else. Let me start over and collect information about the person you're calling for."
    
    await context.session.say(message, allow_interruptions=False)
    
    # Route to ContactNameCollector to restart information collection
    from agents.registry import AgentRegistry
    logger.info("Routing to ContactNameCollector to restart information collection")
    return AgentRegistry.get_agent("contactnamecollector")


def is_within_business_hours() -> tuple[bool, str]:
    """
    Check if current time is within business hours.
    Returns: (is_open, message)
    """
    try:
        # Get business hours configuration from environment
        working_start = int(os.getenv("WORKING_HOURS_START", "9"))
        working_end = int(os.getenv("WORKING_HOURS_END", "21"))
        working_timezone = os.getenv("WORKING_TIMEZONE", "US/Eastern")

        logger.info(f"working start time: {working_start}")
        logger.info(f"working end time: {working_end}")

        # Get current time in the working timezone
        tz = pytz.timezone(working_timezone)
        logger.info(f"working timezone: {tz}")
        current_time = datetime.now(tz)
        logger.info(f"current time: {current_time}")
        current_hour = current_time.hour
        logger.info(f"current hour: {current_hour}")

        # Helper function to convert 24-hour to 12-hour format
        def format_12hour(hour_24):
            if hour_24 == 0:
                return "12:00 AM"
            elif hour_24 < 12:
                return f"{hour_24}:00 AM"
            elif hour_24 == 12:
                return "12:00 PM"
            else:
                return f"{hour_24 - 12}:00 PM"
            
        start_12h = format_12hour(working_start)
        end_12h = format_12hour(working_end)

        # Check if within working hours
        if working_start <= current_hour < working_end:
            return True, f"within business hours ({start_12h} - {end_12h} {working_timezone})"
        else:
            # Format the message about when agents are available
            return False, f"Our licensed agents are available from {start_12h} to {end_12h} {working_timezone}. "

    except Exception as e:
        logger.error(f"Error checking business hours: {e}")
        # Default to allowing transfer if there's an error
        return True, "business hours check unavailable"

@function_tool
async def request_customer_service(context: RunContext_T) -> str:
    """Called when the customer explicitly asks to speak with customer service or a human representative.
    This initiates a cold transfer to customer service.
    """
    logger.info("Customer requested transfer to customer service")
    if hasattr(context.session, "session_manager"):
        context.session.session_manager = None
    userdata = context.userdata
    userdata.transfer_customer_service = True
    userdata.call_ending_reason = "Customer requested customer service transfer"
    
    # Check business hours
    is_open, hours_message = is_within_business_hours()
    
    if not is_open:
        await context.session.say(
            f"I understand you'd like to speak with customer service. {hours_message}"
            "A representative will contact you during business hours. "
            "Thank you for your patience.",
            allow_interruptions=False
        )
        userdata.call_ending_reason = "Customer service transfer - after hours callback scheduled"
        
        # End call after hours
        job_ctx = get_job_context()
        if job_ctx and job_ctx.room:
            await asyncio.sleep(2.0)
            await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                room=job_ctx.room.name
            ))
        return "Transfer scheduled for business hours"
    
    # Within business hours - initiate cold transfer
    await context.session.say(
        "I understand. Let me transfer you to customer service right away. "
        "Please hold while I connect you.",
        allow_interruptions=False
    )
    
    # Perform cold transfer
    await perform_cold_transfer(context)
    
    return "Initiating cold transfer to customer service"


async def perform_cold_transfer(context: RunContext_T):
    """Perform a cold transfer to customer service using SIP REFER.
    
    Cold transfer means:
    1. AI assistant informs customer
    2. AI uses TransferSIPParticipant API to forward the call
    3. Customer is directly connected to customer service
    4. AI disconnects from the call
    """
    userdata = context.userdata
    session = context.session
    
    try:
        # Get customer information for logging
        customer_number = userdata.customer_phone or userdata.customer_ani or ""
        customer_zipcode = userdata.customer_zip or ""
        
        # Ensure phone number is in E.164 format for logging
        if customer_number and not customer_number.startswith('+'):
            if len(customer_number) == 10:
                customer_number = f"+1{customer_number}"
            else:
                customer_number = f"+{customer_number}"
        
        logger.info(f"Cold transfer - Customer number: {customer_number}")
        logger.info(f"Cold transfer - Destination: {SUPERVISOR_PHONE_NUMBER}")
        
        # Mark transfer as attempted
        userdata.transfer_attempted = True
        userdata.business_hours = True
        
        # Post lead data before transfer
        job_ctx = get_job_context()
        if hasattr(job_ctx, 'finish_call_func') and job_ctx.finish_call_func:
            try:
                await job_ctx.finish_call_func()
            except Exception as e:
                logger.error(f"Error posting lead data before cold transfer: {e}")
        
        # Get LiveKit API instance
        lkapi = api.LiveKitAPI()
        
        # Get the SIP participant identity
        # Find the SIP participant in the room
        sip_participant_identity = None
        for participant in job_ctx.room.remote_participants.values():
            if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP:
                sip_participant_identity = participant.identity
                break
        
        if not sip_participant_identity:
            logger.error("No SIP participant found in room")
            raise Exception("No SIP participant found")
        
        logger.info(f"Found SIP participant: {sip_participant_identity}")
        
        # Prepare transfer destination (customer service number)
        # Format: tel:+15105550100 or sip:+15105550100@sip.provider.com
        transfer_to = f"tel:{SUPERVISOR_PHONE_NUMBER}"
        
        logger.info(f"Transferring to: {transfer_to}")
        
        # Perform the cold transfer using TransferSIPParticipant API
        await lkapi.sip.transfer_sip_participant(
            api.TransferSIPParticipantRequest(
                room_name=job_ctx.room.name,
                participant_identity=sip_participant_identity,
                transfer_to=transfer_to,
                play_dialtone=False  # Don't play dialtone during transfer
            )
        )
        
        logger.info("Cold transfer initiated successfully via SIP REFER")
        
        # Mark transfer as successful
        userdata.transfer_successful = True
        
        # The SIP participant will be automatically disconnected from LiveKit
        # and connected to the new destination by the SIP provider
        
        logger.info("Cold transfer completed - caller forwarded to customer service")
        
    except Exception as e:
        logger.error(f"Cold transfer failed: {e}")
        userdata.transfer_successful = False
        
        # Inform customer of failure
        await session.say(
            "I apologize, but I'm unable to complete the transfer right now. "
            "You can reach customer service directly by calling 800-364-4016. "
            "Have a great day.",
            allow_interruptions=False
        )
        
        # End call
        if job_ctx and job_ctx.room:
            await asyncio.sleep(2.0)
            await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                room=job_ctx.room.name
            ))

@function_tool()
async def existing_customer_detected(context: RunContext_T):
    """
    ONLY triggered when caller EXPLICITLY states they are an existing customer wanting account support.

    Valid triggers:
      - "I'm already a customer" (existing customer identification)
      - "I'm an existing customer" (existing customer identification)
      - "I need customer service" (ONLY when clearly about existing account)
      - "I want to talk to customer service about my policy/account"

    DO NOT trigger for:
      - Complaints ("I have a complaint", "I'm not happy")
      - General questions or concerns
      - FAQ questions
      - Any statement that doesn't explicitly identify as an existing customer
    Routes to CustomerServiceTransferAgent which handles the verbiage and transfer.
    """
    logger.info("Customer wants to talk with customer service")
    userdata = context.userdata
    # Reset beneficiary retry counter
    userdata.beneficiary_retry_count = 0

    # Route to CustomerServiceTransferAgent - it will handle the verbiage and yes/no/repeat flow
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("customerservicetransferagent")


@function_tool()
async def handle_off_track_question(context: RunContext_T):
    """
    Handles off-track questions:
    - Ask interest confirmation
    - If Yes → return to previous agent
    - If No → Courtesy Close (hard stop)
    """
    userdata = context.userdata
    chat_ctx = context.session.current_agent.chat_ctx

    # === HARD GUARD: if call is already ending, do NOTHING ===
    if userdata.call_ending_reason:
        logger.info("Call already ending. Suppressing off-track handling.")
        return

    # ---------- STEP 1: Ask confirmation ----------
    if not userdata.pending_offtrack_confirmation:
        userdata.pending_offtrack_confirmation = True
        userdata.prev_agent = context.session.current_agent

        logger.info("Off-track detected. Asking interest confirmation.")

        await context.session.say(
            "Just to confirm, are you interested in a Colonial Penn Insurance Plans?",
            allow_interruptions=True,
        )
        return

    # ---------- STEP 2: Evaluate response ----------
    logger.info("Evaluating off-track confirmation response.")
    userdata.pending_offtrack_confirmation = False

    last_user_message = ""

    for item in reversed(chat_ctx.items):
        if item.type == "message" and item.role == "user":
            content = item.content

            # 🔒 SAFE NORMALIZATION
            if isinstance(content, str):
                last_user_message = content.lower().strip()
            elif isinstance(content, list):
                last_user_message = " ".join(
                    part.text for part in content if hasattr(part, "text")
                ).lower().strip()
            break

    logger.info(f"Off-track confirmation response: '{last_user_message}'")

    YES = {"yes", "yeah", "yep", "sure", "ok", "okay"}

    # ---------- YES → RETURN TO PREVIOUS AGENT ----------
    if last_user_message in YES:
        logger.info("Caller confirmed interest. Returning to previous agent.")

        if userdata.prev_agent:
            class_name = userdata.prev_agent.__class__.__name__.lower()
            userdata.prev_agent = None

            from agents.shared.base_agent import BaseAgent
            return await BaseAgent()._transfer_to_agent(class_name, context)

        logger.warning("Previous agent missing. Flow ends.")
        return

    # ---------- NO / UNCLEAR → HARD END ----------
    logger.info("Caller declined interest after off-track question.")

    userdata.call_ending_reason = "Off-track question – caller not interested"

    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("courtesyclose")





