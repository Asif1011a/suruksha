// UI chrome strings in English, Tamil and Hindi. Everything the *server*
// produces (verdict message, reasons, evidence checklist) is already rendered
// in the right language by the API; this only covers the page's own labels.
//
// Reporting-channel names, phone numbers and URLs are deliberately NOT here:
// they come from the API verbatim (OFFICIAL_CHANNELS) and are never translated.
//
// The Tamil and Hindi text has not been reviewed by a native speaker.

export const LANGUAGE_OPTIONS = [
  { value: "auto", labels: { en: "Auto-detect", hi: "अपने आप पहचानें", ta: "தானாகக் கண்டறி" } },
  { value: "en", labels: { en: "English", hi: "English", ta: "English" } },
  { value: "ta", labels: { en: "தமிழ் (Tamil)", hi: "தமிழ் (Tamil)", ta: "தமிழ்" } },
  { value: "hi", labels: { en: "हिन्दी (Hindi)", hi: "हिन्दी", ta: "हिन्दी (Hindi)" } },
];

export const STRINGS = {
  en: {
    tagline: "Paste a suspicious message (or a screenshot of one) and check it for known scam patterns.",
    messageLabel: "Message to check",
    placeholder: "Paste the SMS, WhatsApp message, or email here...",
    languageLabel: "Language",
    visionOff:
      "Screenshot checking isn't available right now (no image model configured). Paste the message text above instead.",
    attach: "Attach a screenshot",
    change: "Change screenshot",
    pasteHint: "or paste a screenshot anywhere on this page (Ctrl+V / Cmd+V)",
    removeImage: "Remove image",
    previewAlt: "Selected screenshot preview",
    moneyLost: "I have already lost money because of this",
    check: "Check message",
    checking: "Checking...",
    why: "Why",
    noFlags: "No specific red flags were matched.",
    reportTitle: "Where to report this",
    reportHere: "Report here",
    alsoConsider: "Also consider",
    phone: "Phone:",
    evidence: "Evidence to keep",
    sources: "Sources checked",
    checksRun: "Checks run:",
    none: "none",
    aiMissing: "AI pattern analysis was not available for this check, rule-based detection only.",
    progressLabel: "Progress of the checks",
    st_running: "checking...",
    st_done: "done",
    st_failed: "couldn't complete",
    st_skipped: "not needed for this message",
    confirming: "Confirming with the remaining checks...",
    checks: {
      rules: "rule-based detection",
      pattern: "AI pattern analysis",
      verification: "official-guidance check",
      vision: "screenshot reading",
    },
    verdicts: { SCAM: "SCAM", CAUTION: "CAUTION", SAFE: "SAFE" },
    errTimeout: "This is taking longer than expected. Check your connection and try again.",
    errNetwork: "Can't reach the server right now. Check your connection and try again in a moment.",
    errGeneric: "Something went wrong. Please try again.",
    errEnded: "The check ended before it finished. Please try again.",
    errHttp: "Something went wrong checking this message. Please try again in a moment.",
  },
  hi: {
    tagline: "कोई संदिग्ध संदेश (या उसका स्क्रीनशॉट) पेस्ट करें और जाँचें कि कहीं वह जानी-पहचानी ठगी जैसा तो नहीं।",
    messageLabel: "जाँचने के लिए संदेश",
    placeholder: "SMS, WhatsApp संदेश या ईमेल यहाँ पेस्ट करें...",
    languageLabel: "भाषा",
    visionOff:
      "स्क्रीनशॉट की जाँच अभी उपलब्ध नहीं है (कोई इमेज मॉडल कॉन्फ़िगर नहीं है)। कृपया संदेश का टेक्स्ट ऊपर पेस्ट करें।",
    attach: "स्क्रीनशॉट जोड़ें",
    change: "स्क्रीनशॉट बदलें",
    pasteHint: "या इस पेज पर कहीं भी स्क्रीनशॉट पेस्ट करें (Ctrl+V / Cmd+V)",
    removeImage: "तस्वीर हटाएँ",
    previewAlt: "चुने गए स्क्रीनशॉट का पूर्वावलोकन",
    moneyLost: "इस वजह से मेरे पैसे पहले ही जा चुके हैं",
    check: "संदेश जाँचें",
    checking: "जाँच हो रही है...",
    why: "क्यों",
    noFlags: "कोई विशेष चेतावनी संकेत नहीं मिला।",
    reportTitle: "इसकी शिकायत कहाँ करें",
    reportHere: "यहाँ शिकायत करें",
    alsoConsider: "इन्हें भी देखें",
    phone: "फ़ोन:",
    evidence: "सबूत संभालकर रखें",
    sources: "जाँचे गए स्रोत",
    checksRun: "की गई जाँचें:",
    none: "कोई नहीं",
    aiMissing: "इस जाँच के लिए AI पैटर्न विश्लेषण उपलब्ध नहीं था, केवल नियम-आधारित पहचान हुई।",
    progressLabel: "जाँचों की प्रगति",
    st_running: "जाँच जारी है...",
    st_done: "पूरी",
    st_failed: "पूरी नहीं हो सकी",
    st_skipped: "इस संदेश के लिए ज़रूरी नहीं",
    confirming: "बाकी जाँचों से पुष्टि हो रही है...",
    checks: {
      rules: "नियम-आधारित पहचान",
      pattern: "AI पैटर्न विश्लेषण",
      verification: "आधिकारिक दिशानिर्देशों की जाँच",
      vision: "स्क्रीनशॉट पढ़ना",
    },
    verdicts: { SCAM: "ठगी", CAUTION: "सावधान", SAFE: "सुरक्षित" },
    errTimeout: "इसमें अपेक्षा से ज़्यादा समय लग रहा है। अपना कनेक्शन जाँचें और फिर कोशिश करें।",
    errNetwork: "अभी सर्वर तक नहीं पहुँच पा रहे। अपना कनेक्शन जाँचें और थोड़ी देर बाद फिर कोशिश करें।",
    errGeneric: "कुछ गड़बड़ हो गई। कृपया फिर कोशिश करें।",
    errEnded: "जाँच पूरी होने से पहले ही रुक गई। कृपया फिर कोशिश करें।",
    errHttp: "इस संदेश की जाँच में कुछ गड़बड़ हो गई। कृपया थोड़ी देर बाद फिर कोशिश करें।",
  },
  ta: {
    tagline:
      "சந்தேகத்திற்குரிய செய்தியை (அல்லது அதன் ஸ்கிரீன்ஷாட்டை) ஒட்டி, அது அறியப்பட்ட மோசடி முறைகளுடன் ஒத்துப்போகிறதா என்று சரிபார்க்கவும்.",
    messageLabel: "சரிபார்க்க வேண்டிய செய்தி",
    placeholder: "SMS, WhatsApp செய்தி அல்லது மின்னஞ்சலை இங்கே ஒட்டவும்...",
    languageLabel: "மொழி",
    visionOff:
      "ஸ்கிரீன்ஷாட் சரிபார்ப்பு இப்போது கிடைக்கவில்லை (பட மாதிரி அமைக்கப்படவில்லை). செய்தியின் உரையை மேலே ஒட்டவும்.",
    attach: "ஸ்கிரீன்ஷாட்டை இணைக்கவும்",
    change: "ஸ்கிரீன்ஷாட்டை மாற்றவும்",
    pasteHint: "அல்லது இந்தப் பக்கத்தில் எங்கு வேண்டுமானாலும் ஸ்கிரீன்ஷாட்டை ஒட்டவும் (Ctrl+V / Cmd+V)",
    removeImage: "படத்தை நீக்கு",
    previewAlt: "தேர்ந்தெடுத்த ஸ்கிரீன்ஷாட்டின் முன்னோட்டம்",
    moneyLost: "இதனால் நான் ஏற்கனவே பணத்தை இழந்துவிட்டேன்",
    check: "செய்தியைச் சரிபார்",
    checking: "சரிபார்க்கிறது...",
    why: "ஏன்",
    noFlags: "குறிப்பிடத்தக்க எச்சரிக்கை அறிகுறிகள் எதுவும் இல்லை.",
    reportTitle: "இதை எங்கே புகாரளிப்பது",
    reportHere: "இங்கே புகாரளிக்கவும்",
    alsoConsider: "இவற்றையும் பாருங்கள்",
    phone: "தொலைபேசி:",
    evidence: "பாதுகாக்க வேண்டிய ஆதாரங்கள்",
    sources: "சரிபார்த்த ஆதாரங்கள்",
    checksRun: "செய்த சரிபார்ப்புகள்:",
    none: "எதுவுமில்லை",
    aiMissing: "இந்தச் சரிபார்ப்புக்கு AI முறை பகுப்பாய்வு கிடைக்கவில்லை; விதி அடிப்படையிலான கண்டறிதல் மட்டுமே.",
    progressLabel: "சரிபார்ப்புகளின் முன்னேற்றம்",
    st_running: "சரிபார்க்கிறது...",
    st_done: "முடிந்தது",
    st_failed: "முடிக்க இயலவில்லை",
    st_skipped: "இந்தச் செய்திக்குத் தேவையில்லை",
    confirming: "மீதமுள்ள சரிபார்ப்புகளுடன் உறுதிசெய்கிறது...",
    checks: {
      rules: "விதி அடிப்படையிலான கண்டறிதல்",
      pattern: "AI முறை பகுப்பாய்வு",
      verification: "அதிகாரப்பூர்வ வழிகாட்டுதல் சரிபார்ப்பு",
      vision: "ஸ்கிரீன்ஷாட் வாசிப்பு",
    },
    verdicts: { SCAM: "மோசடி", CAUTION: "எச்சரிக்கை", SAFE: "பாதுகாப்பானது" },
    errTimeout: "எதிர்பார்த்ததை விட அதிக நேரம் ஆகிறது. உங்கள் இணைப்பைச் சரிபார்த்து மீண்டும் முயற்சிக்கவும்.",
    errNetwork:
      "இப்போது சேவையகத்தை அடைய முடியவில்லை. உங்கள் இணைப்பைச் சரிபார்த்து சிறிது நேரம் கழித்து மீண்டும் முயற்சிக்கவும்.",
    errGeneric: "ஏதோ தவறு ஏற்பட்டது. மீண்டும் முயற்சிக்கவும்.",
    errEnded: "சரிபார்ப்பு முடிவதற்கு முன்பே நின்றுவிட்டது. மீண்டும் முயற்சிக்கவும்.",
    errHttp: "இந்தச் செய்தியைச் சரிபார்ப்பதில் ஏதோ தவறு ஏற்பட்டது. சிறிது நேரம் கழித்து மீண்டும் முயற்சிக்கவும்.",
  },
};

export const SUPPORTED = ["en", "ta", "hi"];

// "mixed" (code-mixed romanised text) is rendered in English by the server.
export function renderLanguage(code) {
  return SUPPORTED.includes(code) ? code : "en";
}
