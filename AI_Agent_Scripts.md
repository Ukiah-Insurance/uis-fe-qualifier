# Colonial Penn AI Agent Scripts
## All Deterministic Prompts by Agent

This document contains all the deterministic scripts (session.say prompts) that the AI agents will say to callers. These are fixed prompts that are not generated dynamically.

---

## 1. Inbound Intro Agent

**Purpose:** Initial greeting and service type determination

**Scripts:**
- "I'm Sarah with Colonial Penn and I'm your AI assistant. All calls are recorded for quality assurance purposes and to ensure customer satisfaction. I'll be gathering some brief information from you so that we can connect you with an insurance agent licensed in your state. Are you calling today about insurance coverage for yourself or for someone else?"

---

## 2. Language Confirmation Agent

**Purpose:** Confirms language preference and redirects non-English speakers

**Scripts:**
- "We only offer the services in English. Do you want to continue in English?"
- "Gracias por llamar. Para recibir asistencia en español, por favor llame al 877-316-1073 y un agente licenciado estará disponible para explicarle las opciones de seguro de Colonial Penn que están disponibles para usted"
- "{name}, unfortunately it does not look like I will be able to assist you today. If you have questions at a later time, please call me back at 877-316-1070 and I will be happy to assist you. Thanks for speaking with me. Have a great day."

---

## 3. Greeting Agent

**Purpose:** Personalized greeting after name collection

**Scripts:**
- "Hi {first_name}, how are you today?"
- "Hi there, how are you today?" (fallback if no name available)

---

## 4. Save Recording Consent Collector

**Purpose:** Obtains consent for call recording

**Scripts:**
- "Without your consent to record this call, I am unable to assist you further. All calls are recorded and monitored for quality and training purposes. Do I have your consent to record this call and continue?"
- "{name}, unfortunately it does not look like I will be able to assist you today. If anything changes, please feel free to call me back at 800-364-4016 and I will be happy to assist you. Thanks for speaking with me. Have a great day!" (if consent denied)

---

## 5. Contact Name Collector

**Purpose:** Collects caller's first and last name

**Scripts:**
- "May I please have your first and last name?" (calling for self)
- "May I please have the first and last name of the person you are looking to insure?" (calling for someone else)
- "No worries." (missed call acknowledgment)
- "We were reaching out about the request we received for information about Medicare Advantage plans."
- "Could you please spell that for me?"
- "And may I have your first name?"
- "And your last name?"
- "We need your name so a licensed insurance agent can contact you. Could you please provide your {name_type} name?"
- "Unfortunately, it does not look like I will be able to assist you today. If you have questions at a later time, please call me back at 877-316-1070 and I will be happy to assist you. Thanks for speaking with me. Have a great day."
- "Please provide your first name and last name first."

---

## 6. Phone Number Collector

**Purpose:** Collects and confirms contact phone number

**Scripts:**
- "And what is the best phone number to contact you?"
- "I see you're calling from {ani}. Is that the best contact phone number for you {customer_first_name}?"
- "May I Please have the correct contact number?"
- "May I Please have {name}'s contact number?" (for someone else)
- "Just to confirm, your phone number is {phone}. Is that correct?"
- "I'm sorry, I don't recognize that number. Can you please restate your contact number?"

---

## 7. Save Phone Number Collector

**Purpose:** Ensures phone number collection with fallback handling

**Scripts:**
- "A phone number is required in order for a licensed insurance agent to contact you. What is the best number to reach you at?"
- "Just to confirm, your phone number is {phone}. Is that correct?"
- "Thanks for calling. We need your first name, last name and phone number for a licensed Insurance agent to call you back. We appreciate your time, and if you have any questions later, you can speak with a licensed insurance agent by calling 800-364-4016. Have a great day."

---

## 8. DOB Collector

**Purpose:** Collects date of birth information

**Scripts:**
- "Thanks for your patience {customer_name}. I need just a few more pieces of information. May I please have your date of birth?" (for self)
- "May I please have the date of birth of the person you are looking to insure?" (for someone else)
- "Thanks for your patience {customer_name}. May I please have the date of birth?" (fallback)

---

## 9. Gender Collector

**Purpose:** Collects gender information

**Scripts:**
- "Next, could you please confirm your gender?" (for self)
- "Now, can you tell me the gender of the person you are looking to insure?" (for someone else)
- "Could you please confirm the gender?" (fallback)

---

## 10. Email Collector

**Purpose:** Optionally collects email address

**Scripts:**
- "Now, would you like to optionally provide a contact email address?"

---

## 11. Address Collector

**Purpose:** Collects street address and city

**Scripts:**
- "May I please have your street address and city?" (for self)
- "May I please have the street address and city of the person you're looking to insure?" (for someone else)
- "May I please have the street address and city?" (fallback)

---

## 12. Zipcode Capture

**Purpose:** Collects ZIP code information

**Scripts:**
- "Now, can you tell me your zip code?" (for self)
- "What is the ZIP code of the person you're looking to insure?" (for someone else)

---

## 13. Save Zipcode Collector

**Purpose:** Collects ZIP code with state validation

**Scripts:**
- "Now, can you tell me your zip code?" (for self)
- "What is the ZIP code of the person you're looking to insure?" (for someone else)
- "Unfortunately, since we cannot confirm plan availability in your state, we cannot move forward at this time. Thank you for your call, and if you have any questions later, please call us again. Have a great day."

---

## 14. Callback Permission

**Purpose:** Obtains TCPA consent for callbacks

**Scripts:**
- "Would it be okay for a Colonial Penn representative to call you at the phone number you provided to talk about our insurance products? Such calls may be made using artificial or prerecorded telephone calls and messages and/or an automatic dialing system. Agreeing to this is not a condition of service but does allow us to follow up and provide the information you requested. Do you consent?" (for self or for someone else)
- "We need an explicit 'Yes' for consent. Do I have your consent?" (for self or for someone els)

---

## 15. Save Callback Permission

**Purpose:** Alternative callback permission handler

**Scripts:**
- "Would it be okay for a Colonial Penn representative to call you at the phone number you provided to talk about our insurance products? Such calls may be made using artificial or prerecorded telephone calls and messages and/or an automatic dialing system. Agreeing to this is not a condition of service but does allow us to follow up and provide the information you requested."

---

## 16. Transfer Permission

**Purpose:** Manages agent transfer process

**Scripts:**
- "I apologize, but I'm having trouble connecting you right now. Please call us back at 800-364-4016 to speak with a licensed agent. Thank you." (fallback error message)

---

## 17. Customer Service Transfer Agent

**Purpose:** Handles customer service transfers

**Scripts:**
- "Let me provide you with our customer service phone numbers and hours. Our customer service team is available at 877-719-8561 Monday through Friday from 9am to 7pm Eastern Time. I can also offer to transfer you directly to Customer Service if you'd like. Would you like me to repeat this information, or would you like to be transferred?"
- "Alright. If you need assistance later, you can call customer service at 877-719-8561 during business hours. Thank you for calling."
- "Would you like me to repeat the information, or would you like to be transferred?"

---

## 18. Courtesy Close

**Purpose:** Politely ends calls that cannot proceed

**Scripts:**
- "{name}, Unfortunately, it does not look like I will be able to assist you today. If you have questions at a later time, please call me back at 877-316-1070 and I will be happy to assist you. Thanks for speaking with me. Have a great day."

---

## Notes

- Variables in curly braces (e.g., {name}, {first_name}) are replaced with actual values during runtime
- These are deterministic prompts only - generative responses based on instructions are not included
- Phone numbers and hours of operation should be verified regularly for accuracy
- All prompts are designed for compliance with regulatory requirements including TCPA consent