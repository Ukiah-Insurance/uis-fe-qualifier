import logging
from typing import Annotated
from pydantic import Field
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from livekit.agents import get_job_context
from livekit import api
from datetime import datetime

from agents.shared.user_data import UserData
from agents.registry import AgentRegistry

logger = logging.getLogger("gendercollector")

RunContext_T = RunContext[UserData]

# ----------------------------------------------------------------------
# AGE ELIGIBILITY MATRIX
# ----------------------------------------------------------------------
AGE_ELIGIBILITY_MATRIX = {
    "DC": {"min_age": 55, "max_age_male": 85, "max_age_female": 85},
    "MN": {"min_age": 50, "max_age_male": 75, "max_age_female": 75},
    "MO": {"min_age": 50, "max_age_male": 75, "max_age_female": 75},
    "NJ": {"min_age": 50, "max_age_male": 77, "max_age_female": 82},
    "PA": {"min_age": 56, "max_age_male": 85, "max_age_female": 85},
    "DEFAULT": {"min_age": 50, "max_age_male": 85, "max_age_female": 85},
}

# ----------------------------------------------------------------------
# UTILITY – CALCULATE AGE FROM DOB
# ----------------------------------------------------------------------
def calculate_age_from_dob(dob_string: str) -> int:
    """
    Calculate age from date of birth string.
    Expected format: YYYY-MM-DD
    """
    try:
        dob = datetime.strptime(dob_string, "%Y-%m-%d")
        today = datetime.now()
        age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
        logger.info(f"Calculated age: {age} from DOB: {dob_string}")
        return age
    except Exception as e:
        logger.error(f"Failed to calculate age from DOB '{dob_string}': {e}")
        return None

# ----------------------------------------------------------------------
# UTILITY – CHECK AGE ELIGIBILITY
# ----------------------------------------------------------------------
def check_age_eligibility(state: str, age: int, gender: str = None) -> bool:
    rules = AGE_ELIGIBILITY_MATRIX.get(state, AGE_ELIGIBILITY_MATRIX["DEFAULT"])

    min_age = rules["min_age"]

    if gender:
        g = gender.lower()
        if g in ("male", "m"):
            max_age = rules["max_age_male"]
        elif g in ("female", "f"):
            max_age = rules["max_age_female"]
        else:
            max_age = min(rules["max_age_male"], rules["max_age_female"])
    else:
        max_age = min(rules["max_age_male"], rules["max_age_female"])

    return min_age <= age <= max_age

# ----------------------------------------------------------------------
# UTILITY – UPDATE CUSTOMER_ELIGIBLE FLAG
# ----------------------------------------------------------------------
# ----------------------------------------------------------------------
# UTILITY – UPDATE CUSTOMER_ELIGIBLE FLAG (PURE LOGIC)
# ----------------------------------------------------------------------
def update_customer_eligible_flag(userdata: UserData):
    """
    Update customer_eligible flag based on:
    - customer_state_valid
    - customer_valid_age
    - customer_tcpa_consent

    Rules:
    - True  → ALL three are True
    - False → ANY one is False
    - None  → Otherwise (unknown / incomplete)
    """

    state_valid = getattr(userdata, "customer_state_valid", None)
    valid_age = getattr(userdata, "customer_valid_age", None)
    tcpa_consent = getattr(userdata, "customer_tcpa_consent", None)

    logger.info(
        f"Updating customer_eligible | "
        f"state_valid={state_valid}, valid_age={valid_age}, tcpa_consent={tcpa_consent}"
    )

    #  If ANY condition fails → NOT eligible
    if state_valid is False or valid_age is False or tcpa_consent is False:
        userdata.customer_eligible = False
        logger.info("customer_eligible = False")
        return

    #  If ALL conditions pass → Eligible
    if state_valid is True and valid_age is True and tcpa_consent is True:
        userdata.customer_eligible = True
        logger.info("customer_eligible = True")
        return

    # ⏳ Otherwise → Unknown / incomplete
    userdata.customer_eligible = None
    logger.info("customer_eligible = None (incomplete data)")

# ----------------------------------------------------------------------
# SHARED – SPEAK AGE-INELIGIBLE MESSAGE + END CALL
# ----------------------------------------------------------------------
async def _end_for_age_ineligible(session):
    """Speak ineligible verbiage and end call."""
    
    await session.say(
        "I've forwarded all the information you've provided me. "
        "You'll also receive product information and a Free Beneficiary Planner by mail within one to two weeks. "
        "Thank you again for your interest in Colonial Penn Life Insurance. Have a great day!",
        allow_interruptions=False
    )
    return AgentRegistry.get_agent("addresscollector")
    # End the room
    # job_ctx = get_job_context()
    # try:
    #     if job_ctx and job_ctx.room:
    #         await job_ctx.api.room.delete_room(
    #             api.DeleteRoomRequest(room=job_ctx.room.name)
    #         )
    # except Exception as e:
    #     logger.error(f"Failed to delete room: {e}")

    # return None

# ----------------------------------------------------------------------
# TOOLS
# ----------------------------------------------------------------------
@function_tool()
async def update_gender(
    gender: Annotated[str, Field(description="Pass 'm' for male, 'f' for female, or 'n' for non-binary/other/refusal. INTERPRET the response first - do NOT pass the full text")],
    context: RunContext_T
):
    """
    Store the customer's gender.
    
    CRITICAL: You must INTERPRET the user's response and pass ONLY 'm', 'f', or 'n'.
    
    MALE examples (pass 'm'):
    - "Male", "Man", "Gentleman", "Boy", "Guy"
    - "He/Him", "I'm a guy", "Masculine"
    
    FEMALE examples (pass 'f'):
    - "Female", "Woman", "Lady", "Girl", "Gal"
    - "She/Her", "I'm a gal", "Feminine"
    
    NON-BINARY/OTHER examples (pass 'n'):
    - "Non-binary", "Neither", "Other", "Both"
    - "Trans", "Transgender", "Genderfluid", "Genderqueer"
    - "They/Them", "Prefer not to say"
    - "I don't want to identify", "I don't want to identify my gender"
    - "I'd rather not say", "None of your business"
    - "Why do you need to know", "It's complicated"
    
    This function accepts ONLY lowercase 'm', 'f', or 'n' - nothing else.
    """
    logger.info("GenderCollector: update_gender called")
    userdata = context.userdata
    
    # Initialize retry counter if it doesn't exist
    if not hasattr(userdata, 'gender_retry_count'):
        userdata.gender_retry_count = 0

    user_input = gender.strip().lower()
    logger.info(f"GenderCollector: Raw input: '{user_input}'")
    
    # Parse gender
    if user_input in ("m"):
        userdata.customer_gender = "M"
        userdata.gender_retry_count = 0  # Reset on success
        logger.info(f"✅ Stored gender = Male")
        return "Gender stored as male."
        
    elif user_input in ("f"):
        userdata.customer_gender = "F"
        userdata.gender_retry_count = 0  # Reset on success
        logger.info(f"✅ Stored gender = Female")
        return "Gender stored as female."
        
    elif user_input in ("n"):
        # Non-binary gender - treat as not provided but say thank you
        userdata.customer_gender = "N"
        userdata.gender_retry_count = 0  # Reset on success
        logger.info(f"✅ Non-binary gender identified - treating as not provided")
        
        # Just say thank you and return success message to proceed to normal flow
        await context.session.say(
            "Thank you!",
            allow_interruptions=False
        )
        return "NON_BINARY_PROCEED"  # Special return value to indicate non-binary
        
    else:
        # Invalid or unrecognized input
        userdata.gender_retry_count += 1
        logger.warning(f"GenderCollector: Invalid gender input '{user_input}'. Retry count: {userdata.gender_retry_count}")
        
        if userdata.gender_retry_count >= 2:
            # On second retry of non-recognizable input, treat as undefined/non-binary
            logger.info("Gender attempt limit reached → treating as undefined/non-binary")
            userdata.customer_gender = "U"
            userdata.gender_retry_count = 0
            
            # Just say thank you
            await context.session.say(
                "Thank you!",
                allow_interruptions=False
            )
            return "NON_BINARY_PROCEED"  # Special return value to indicate non-binary
        
        # Progressive error messages
        if userdata.gender_retry_count == 1:
            return "I didn't catch that. Could you please confirm if you are male or female?"
        else:
            return "Could you please say 'male' or 'female'?"


@function_tool()
async def validate_gender(context: RunContext_T):
    """Validate and confirm the gender with the user."""
    logger.info("GenderCollector: validate_gender called")

    userdata = context.session.userdata
    gender = getattr(userdata, "customer_gender", None)
    
    # If gender is None (non-binary), skip validation and proceed directly
    if gender is None:
        logger.info("Non-binary/unspecified gender - skipping validation")
        # Directly call on_gender_confirmed since we don't need to validate non-binary
        return await on_gender_confirmed(context)
    
    if not gender:
        logger.error("validate_gender called but no gender found")
        await context.session.say(
            "I don't have your gender yet. Could you please provide it?",
            allow_interruptions=True
        )
        return None

    spoken_gender = {
        "M": "male",
        "F": "female",
        "U": "unspecified"
    }.get(gender, "unspecified")

    await context.session.say(
        f"So the gender is {spoken_gender}, correct?",
        allow_interruptions=True
    )
    
    return None


@function_tool()
async def on_gender_incorrect(context: RunContext_T) -> None:
    """Called when user says the gender is incorrect."""
    logger.info("User indicated gender is incorrect - requesting new gender")
    
    userdata = context.userdata
    userdata.gender_retry_count = 0  # Reset counter for correction
    
    await context.session.say(
        "I apologize. Could you please confirm your gender? Male or female?",
        allow_interruptions=True
    )
    
    return None


# ----------------------------------------------------------------------
# GENDER CONFIRMED – CHECK AGE AND TCPA CONSENT
# ----------------------------------------------------------------------
@function_tool()
async def on_gender_confirmed(context: RunContext_T):
    logger.info("GenderCollector: on_gender_confirmed called")

    userdata = context.userdata
    userdata.gender_confirmed = True
    userdata.gender_retry_count = 0

    # ------------------------------------------------------------
    # Calculate age if needed
    # ------------------------------------------------------------
    age = getattr(userdata, "customer_age", None)
    dob = getattr(userdata, "customer_date_of_birth", None)

    if age is None and dob:
        age = calculate_age_from_dob(dob)
        if age is not None:
            userdata.customer_age = age

    # ------------------------------------------------------------
    # Age handling
    # ------------------------------------------------------------
    if age is None:
        userdata.customer_valid_age = None
        update_customer_eligible_flag(userdata)
        return AgentRegistry.get_agent("addresscollector")

    state = getattr(userdata, "customer_state", None)
    gender = getattr(userdata, "customer_gender", None)

    eligible = check_age_eligibility(
        state or "DEFAULT",
        age,
        gender if state and gender else None
    )

    if not eligible:
        userdata.customer_valid_age = False
        update_customer_eligible_flag(userdata)
        # return await _end_for_age_ineligible(context.session)
        return AgentRegistry.get_agent("addresscollector")

    userdata.customer_valid_age = True

    # ------------------------------------------------------------
    # FINAL ELIGIBILITY GATE (ONLY PLACE FOR TRANSFER)
    # ------------------------------------------------------------
    update_customer_eligible_flag(userdata)

    if userdata.customer_eligible is True:
        logger.info(
            "ELIGIBLE (state + age + TCPA) → transferpermissionagent"
        )
        return AgentRegistry.get_agent("transferpermissionagent")

    logger.info(
        "NOT fully eligible → continuing normal flow"
    )
    return AgentRegistry.get_agent("addresscollector")

# ----------------------------------------------------------------------
# IF GENDER NOT GIVEN – STILL CHECK AGE WITH RESTRICTIVE RULES
# ----------------------------------------------------------------------
@function_tool()
async def on_gender_not_given(context: RunContext_T):
    """Called when user explicitly refuses or cannot provide gender."""
    logger.info("GenderCollector: on_gender_not_given called")

    userdata = context.userdata
    
    # Use a separate counter for refusals to avoid confusion with update_gender retry count
    if not hasattr(userdata, 'gender_refusal_count'):
        userdata.gender_refusal_count = 0
    
    # Increment refusal count
    userdata.gender_refusal_count += 1
    logger.info(f"Gender refusal - attempt {userdata.gender_refusal_count}")
    
    # If this is the first refusal, give them one more chance
    if userdata.gender_refusal_count == 1:
        logger.info("First refusal - asking for gender again")
        
        # Check caller_for_other to use correct pronouns
        if getattr(userdata, 'caller_for_other', False):
            await context.session.say(
                "I need to know if the person you're looking to insure is male or female. Can you please tell me their gender?",
                allow_interruptions=True
            )
        else:
            await context.session.say(
                "I need to know if you're male or female. Can you please tell me your gender?",
                allow_interruptions=True
            )
        
        # Stay in current agent for another attempt
        return None
    
    # After 2 refusals, proceed without gender
    logger.info("Gender refusal limit reached - proceeding without gender")
    
    userdata.customer_gender = "U"  # Treat as unspecified/unknown
    userdata.gender_retry_count = 0  # Reset retry counter
    userdata.gender_refusal_count = 0  # Reset refusal counter
    
    # Say the message but ensure we return the next agent immediately
    await context.session.say(
        "No problem, we can continue without the gender information.",
        allow_interruptions=False
    )

    # ------------------------------------------------------------
    # Calculate age if needed and route immediately
    # ------------------------------------------------------------
    age = getattr(userdata, "customer_age", None)
    dob = getattr(userdata, "customer_date_of_birth", None)

    if age is None and dob:
        age = calculate_age_from_dob(dob)
        if age is not None:
            userdata.customer_age = age

    if age is None:
        userdata.customer_valid_age = None
        update_customer_eligible_flag(userdata)
        logger.info("No age data - routing to addresscollector")
        return AgentRegistry.get_agent("addresscollector")

    state = getattr(userdata, "customer_state", None)
    eligible = check_age_eligibility(state or "DEFAULT", age, None)

    if not eligible:
        userdata.customer_valid_age = False
        update_customer_eligible_flag(userdata)
        # return await _end_for_age_ineligible(context.session) --> Remove based on DATA-14961
        return AgentRegistry.get_agent("addresscollector")

    userdata.customer_valid_age = True

    # ------------------------------------------------------------
    # FINAL ELIGIBILITY GATE - Immediate routing
    # ------------------------------------------------------------
    update_customer_eligible_flag(userdata)

    if userdata.customer_eligible is True:
        logger.info("ELIGIBLE (state + age + TCPA) → transferpermissionagent")
        return AgentRegistry.get_agent("transferpermissionagent")

    logger.info("NOT fully eligible → continuing to addresscollector")
    return AgentRegistry.get_agent("addresscollector")



@function_tool()
async def customer_service_yes_transfer(context: RunContext_T):
    """Transfer caller to customer service."""
    logger.info("Existing customer agreed to transfer")
    userdata = context.userdata
    userdata.call_ending_reason = "Existing customer transferred to customer service"

    return AgentRegistry.get_agent("customerservicetransferagent")