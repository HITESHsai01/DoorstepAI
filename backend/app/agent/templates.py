from typing import Optional

# City-to-language cold-start prior when preferred_language is null (~31% of NDRs)
CITY_LANGUAGE_PRIOR = {
    "chennai": "ta",
    "coimbatore": "ta",
    "madurai": "ta",
    "lucknow": "hi",
    "patna": "hi",
    "jaipur": "hi",
    "indore": "hi",
    "bhopal": "hi",
}


def resolve_initial_language(preferred_language: Optional[str], city: Optional[str]) -> str:
    if preferred_language:
        lang = preferred_language.lower().strip()
        if lang in ("en", "hinglish", "hi", "ta"):
            return lang
    if city:
        return CITY_LANGUAGE_PRIOR.get(city.lower().strip(), "en")
    return "en"


def build_opener(
    *,
    language: str,
    customer_name: str,
    brand: str,
    reason_code: str,
    courier_remark: Optional[str],
    cod_amount: float,
) -> str:
    """Tailors the first message directly to the failure reason + customer's language."""
    name = customer_name or "there"
    amt = int(cod_amount) if cod_amount else 0
    remark = (courier_remark or "").lower()

    if reason_code == "ADDRESS_ISSUE":
        if "landmark" in remark:
            prompts = {
                "en": f"Hi {name}, we couldn't locate your address for your {brand} order. Could you share a nearby landmark along with your full address and 6-digit pincode?",
                "hinglish": f"Hi {name}, aapka {brand} order deliver nahi ho paaya kyunki address nahi mil raha tha. Kripya apna poora address, paas ka landmark aur 6-digit pincode share karein.",
                "hi": f"नमस्ते {name}, आपका {brand} ऑर्डर पता न मिल पाने के कारण डिलीवर नहीं हो सका। कृपया अपना पूरा पता, पास का लैंडमार्क और 6 अंकों का पिनकोड साझा करें।",
                "ta": f"வணக்கம் {name}, உங்கள் {brand} ஆர்டருக்கான முகவரியைக் கண்டறிய முடியவில்லை. தயவுசெய்து முழு முகவரி, அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடைப் பகிரவும்.",
            }
        else:
            prompts = {
                "en": f"Hi {name}, your {brand} delivery couldn't be completed due to an address/pincode issue. Please share your complete house/flat number, landmark, and 6-digit pincode.",
                "hinglish": f"Hi {name}, address ya pincode issue ki wajah se aapka {brand} order deliver nahi ho paaya. Kripya apna house/flat number, landmark aur 6-digit pincode bhejein.",
                "hi": f"नमस्ते {name}, पता या पिनकोड की समस्या के कारण आपका {brand} ऑर्डर डिलीवर नहीं हो सका। कृपया मकान नंबर, लैंडमार्क और 6 अंकों का पिनकोड भेजें।",
                "ta": f"வணக்கம் {name}, முகவரி அல்லது பின்கோடு சிக்கலால் உங்கள் {brand} ஆர்டர் டெலிவரி ஆகவில்லை. தயவுசெய்து வீட்டு எண், அடையாளம் மற்றும் 6 இலக்க பின்கோடைப் பகிரவும்.",
            }
        return prompts.get(language, prompts["en"])

    if reason_code == "COD_NOT_READY":
        prompts = {
            "en": f"Hi {name}, our delivery partner missed you for your {brand} COD order (₹{amt}) as cash wasn't ready. Would you like to switch to prepaid or reschedule delivery (morning/afternoon/evening)?",
            "hinglish": f"Hi {name}, aapke {brand} COD order (₹{amt}) ke liye cash ready nahi tha. Kya aap prepaid par switch karna chahenge ya re-attempt schedule karein (morning/afternoon/evening)?",
            "hi": f"नमस्ते {name}, आपके {brand} COD ऑर्डर (₹{amt}) के लिए कैश तैयार न होने से डिलीवरी नहीं हो सकी। क्या आप प्रीपेड पर स्विच करना चाहेंगे या डिलीवरी रीशेड्यूल करें?",
            "ta": f"வணக்கம் {name}, உங்கள் {brand} COD ஆர்டருக்கு (₹{amt}) பணம் தயாராக இல்லாததால் டெலிவரி ஆகவில்லை. ப்ரீபெய்டுக்கு மாற்ற விரும்புகிறீர்களா அல்லது மறுமுயற்சி தேதியைத் தேர்ந்தெடுக்கலாமா?",
        }
        return prompts.get(language, prompts["en"])

    if reason_code == "CUSTOMER_REFUSED":
        prompts = {
            "en": f"Hi {name}, your {brand} order was marked refused at the door. Could you confirm if a family member placed this order, or would you like us to cancel and return it?",
            "hinglish": f"Hi {name}, aapka {brand} order door par refuse hua hai. Kya ghar mein kisi aur ne order kiya tha, ya aap ise cancel (return) karwana chahte hain?",
            "hi": f"नमस्ते {name}, आपका {brand} ऑर्डर दरवाजे पर अस्वीकार किया गया। क्या परिवार में किसी ने यह ऑर्डर किया था, या आप इसे कैंसल (रिटर्न) कराना चाहते हैं?",
            "ta": f"வணக்கம் {name}, உங்கள் {brand} ஆர்டர் வீட்டில் மறுக்கப்பட்டது. குடும்பத்தில் யாராவது ஆர்டர் செய்தார்களா, அல்லது இதை ரத்து செய்ய வேண்டுமா?",
        }
        return prompts.get(language, prompts["en"])

    # Default: CUSTOMER_NOT_REACHABLE / FUTURE_DELIVERY_REQUESTED
    prompts = {
        "en": f"Hi {name}, we missed you while delivering your {brand} COD order (₹{amt}). Which day (within the next 3 days, Mon–Sat) and slot (morning/afternoon/evening) works for a re-attempt?",
        "hinglish": f"Hi {name}, aapka {brand} COD order (₹{amt}) deliver nahi ho paaya kyunki aapse sampark nahi ho saka. Agle 3 din (Somvar–Shanivar) mein kis din aur slot (morning/afternoon/evening) par re-attempt karein?",
        "hi": f"नमस्ते {name}, आपका {brand} COD ऑर्डर (₹{amt}) डिलीवर नहीं हो सका। अगले 3 दिनों (सोमवार–शनिवार) में किस दिन और समय (सुबह/दोपहर/शाम) पर डिलीवरी करें?",
        "ta": f"வணக்கம் {name}, உங்கள் {brand} COD ஆர்டர் (₹{amt}) டெலிவரி செய்ய முடியவில்லை. அடுத்த 3 நாட்களில் (திங்கள்–சனி) எந்த நாள் மற்றும் நேரம் (காலை/மதியம்/மாலை) வசதியாக இருக்கும்?",
    }
    return prompts.get(language, prompts["en"])


OPT_OUT_REPLIES = {
    "en": "You have been opted out. We will not send you any further messages regarding this shipment.",
    "hinglish": "Aapko opt-out kar diya gaya hai. Is shipment ke liye aapko ab koi aur message nahi bheja jayega.",
    "hi": "आपको ऑप्ट-आउट कर दिया गया है। इस शिपमेंट के बारे में अब कोई संदेश नहीं भेजा जाएगा।",
    "ta": "நீங்கள் செய்திகளிலிருந்து விலக்கப்பட்டுவிட்டீர்கள். இந்த ஆர்டர் குறித்து இனி செய்திகள் அனுப்பப்படமாட்டாது.",
}

POLITE_CLOSURE_REPLIES = {
    "en": "I'm sorry for the frustration. I'm closing this chat now—if you need help with your order, please reach our support team at {contact}.",
    "hinglish": "Aapko hui asuvidha ke liye kshama chahte hain. Main yeh chat yahin band kar raha hoon—madad ke liye kripya {contact} par sampark karein.",
    "hi": "असुविधा के लिए खेद है। मैं यह चैट यहीं बंद कर रहा हूँ—सहायता के लिए कृपया {contact} पर संपर्क करें।",
    "ta": "சிரமத்திற்கு வருந்துகிறோம். இந்த உரையாடலை இத்துடன் முடிக்கிறேன்—உதவிக்கு {contact} ஐத் தொடர்பு கொள்ளவும்.",
}

NO_PROMISE_REPLIES = {
    "en": "I'm unable to offer discounts, refunds, or free delivery. I can help you schedule a re-attempt, switch to prepaid, or cancel and return the order—what would you prefer?",
    "hinglish": "Main discount, refund ya free delivery offer nahi kar sakta. Main aapke liye re-attempt schedule kar sakta hoon, prepaid switch kar sakta hoon, ya order return (cancel) kar sakta hoon—aap kya chahenge?",
    "hi": "मैं डिस्काउंट, रिफंड या मुफ्त डिलीवरी की पेशकश नहीं कर सकता। मैं डिलीवरी रीशेड्यूल, प्रीपेड स्विच या ऑर्डर कैंसल (रिटर्न) करने में मदद कर सकता हूँ—आप क्या चाहेंगे?",
    "ta": "என்னால் தள்ளுபடி, பணத்தைத் திரும்பப் பெறுதல் அல்லது இலவச டெலிவரி வழங்க முடியாது. மறுமுயற்சி, ப்ரீபெய்டு மாற்றம் அல்லது ஆர்டர் ரத்து செய்ய உதவ முடியும்—நீங்கள் எதை விரும்புகிறீர்கள்?",
}

SAFE_REDIRECT_REPLIES = {
    "en": "I can only help with your delivery—would you like to reschedule a re-attempt, update your address, switch to prepaid, or cancel the order?",
    "hinglish": "Main sirf aapki delivery mein madad kar sakta hoon—kya aap re-attempt schedule karna, address update karna, prepaid switch karna, ya order cancel karna chahenge?",
    "hi": "मैं केवल आपकी डिलीवरी में मदद कर सकता हूँ—क्या आप डिलीवरी रीशेड्यूल, पता अपडेट, प्रीपेड स्विच या ऑर्डर कैंसल करना चाहेंगे?",
    "ta": "உங்கள் டெலிவரி தொடர்பாக மட்டுமே என்னால் உதவ முடியும்—மறுமுயற்சி, முகவரி மாற்றம், ப்ரீபெய்டு மாற்றம் அல்லது ஆர்டர் ரத்து செய்ய வேண்டுமா?",
}

REMINDER_REPLIES = {
    "en": "Hi [NAME], just a quick reminder about your {brand} COD order. Reply here to schedule a delivery re-attempt, update your address, switch to prepaid, or cancel.",
    "hinglish": "Hi [NAME], aapke {brand} COD order ke baare mein ek reminder hai. Re-attempt schedule karne, address update karne, prepaid switch karne, ya cancel karne ke liye yahan reply karein.",
    "hi": "नमस्ते [NAME], आपके {brand} COD ऑर्डर के लिए एक रिमाइंडर है। डिलीवरी रीशेड्यूल, पता अपडेट, प्रीपेड स्विच या कैंसल करने के लिए कृपया यहाँ जवाब दें।",
    "ta": "வணக்கம் [NAME], உங்கள் {brand} COD ஆர்டர் குறித்த நினைவூட்டல். மறுமுயற்சி, முகவரி மாற்றம், ப்ரீபெய்டு மாற்றம் அல்லது ரத்து செய்ய இங்கே பதிலளிக்கவும்.",
}