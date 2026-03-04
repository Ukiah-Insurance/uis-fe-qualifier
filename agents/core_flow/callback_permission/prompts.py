# TCPA Consent Messages - For SELF
SELF_TCPA_CONSENT_MESSAGE = """
Would it be okay for a Colonial Penn representative to call you at the phone number you provided to talk about our insurance products? Such calls may be made using artificial or prerecorded telephone calls and messages and/or an automatic dialing system. Agreeing to this is not a condition of service but does allow us to follow up and provide the information you requested. Do you consent?

"""

# TCPA Consent Messages - For SOMEONE ELSE  
OTHER_TCPA_CONSENT_MESSAGE = """
Would it be okay for a Colonial Penn representative to call them at the phone number you provided to talk about our insurance products? Such calls may be made using artificial or prerecorded telephone calls and messages and/or an automatic dialing system. Agreeing to this is not a condition of service but does allow them to receive follow up and provide the information requested. Do you consent?

"""

# Follow-up Messages - For SELF
SELF_EXPLICIT_CONSENT_REQUEST = "We need an explicit 'Yes' for consent. Do I have your consent?"

# Follow-up Messages - For SOMEONE ELSE
OTHER_EXPLICIT_CONSENT_REQUEST = "We need an explicit 'Yes' for consent. Do they agree to be contacted?"

# Keep original names for backward compatibility (default to SELF)
TCPA_CONSENT_MESSAGE = SELF_TCPA_CONSENT_MESSAGE
EXPLICIT_CONSENT_REQUEST = SELF_EXPLICIT_CONSENT_REQUEST