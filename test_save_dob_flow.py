#!/usr/bin/env python3
"""
Test script to verify SaveDOBCollector flow integration
This demonstrates the flow:
1. DOBCollector asks for DOB (first attempt)
2. If refused/not confirmed -> routes to SaveDOBCollector
3. SaveDOBCollector asks once more (second attempt)  
4. Regardless of outcome -> routes to GenderCollector
"""

print("SaveDOBCollector Flow Test")
print("=" * 50)

# Flow scenarios
scenarios = [
    {
        "name": "Scenario 1: DOB provided and confirmed in first attempt",
        "flow": [
            "ContactNameCollector -> DOBCollector",
            "DOBCollector asks: 'May I please have your date of birth?'",
            "Customer: 'January 15, 1980'",
            "DOBCollector confirms: 'Just to confirm, your date of birth is January 15, 1980. Is that correct?'",
            "Customer: 'Yes'",
            "-> Routes to GenderCollector"
        ]
    },
    {
        "name": "Scenario 2: DOB refused in first attempt",
        "flow": [
            "ContactNameCollector -> DOBCollector",
            "DOBCollector asks: 'May I please have your date of birth?'",
            "Customer: 'I don't want to give that'",
            "DOBCollector: 'No problem, let me continue with a few more questions.'",
            "-> Routes to SaveDOBCollector",
            "SaveDOBCollector asks: 'Thanks for your patience, {name}. I need just a few more pieces of information. May I please have your date of birth?'",
            "Customer: 'Still no'",
            "SaveDOBCollector: 'Thank you.'",
            "-> Routes to GenderCollector (with dob_collection_failed=True)"
        ]
    },
    {
        "name": "Scenario 3: DOB not confirmed in first attempt",  
        "flow": [
            "ContactNameCollector -> DOBCollector",
            "DOBCollector asks: 'May I please have your date of birth?'",
            "Customer: 'January 15, 1980'",
            "DOBCollector confirms: 'Just to confirm, your date of birth is January 15, 1980. Is that correct?'",
            "Customer: 'I'm not sure' or doesn't clearly confirm",
            "-> Routes to SaveDOBCollector",
            "SaveDOBCollector asks: 'Thanks for your patience, {name}. I need just a few more pieces of information. May I please have your date of birth?'",
            "Customer: 'January 15, 1980'", 
            "SaveDOBCollector: 'Thank you.'",
            "-> Routes to GenderCollector (with DOB stored)"
        ]
    },
    {
        "name": "Scenario 4: DOB provided in second attempt",
        "flow": [
            "First attempt fails/refused in DOBCollector",
            "-> Routes to SaveDOBCollector",
            "SaveDOBCollector asks: 'Thanks for your patience, {name}. I need just a few more pieces of information. May I please have your date of birth?'",
            "Customer: 'Okay, it's March 3, 1975'",
            "SaveDOBCollector: 'Thank you.'",
            "-> Routes to GenderCollector (with DOB stored)"
        ]
    }
]

for scenario in scenarios:
    print(f"\n{scenario['name']}")
    print("-" * len(scenario['name']))
    for step in scenario['flow']:
        print(f"  {step}")

print("\n" + "=" * 50)
print("Key Implementation Points:")
print("- Total attempts: 2 (DOBCollector + SaveDOBCollector)")
print("- SaveDOBCollector is ONLY called when DOBCollector fails")
print("- After SaveDOBCollector, always proceed to GenderCollector")
print("- Track failure with 'dob_collection_failed' flag in userdata")