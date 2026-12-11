"""Caller lines for the Stage 6 scripted calls. Shared by make_fixtures.py and test_conversation.py."""

# Confirmation the harness sends when the agent reads a number back and asks if it is right.
CONFIRM = {"en": "Yes, that's correct.", "ar": "نعم، هذا صحيح."}

SCRIPTS = {
    "english_clean": {
        "lang": "en",
        "lines": [
            "English, please.",
            "Hi, it's Ahmed Al Balushi",
            "Muscat Logistics",
            "nine five four four three two one one",
            "our file server is encrypted and there's a ransom note",
            "about twenty minutes ago",
        ],
    },
    "arabic_clean": {
        "lang": "ar",
        "lines": [
            "عربي",
            "مرحبا، معك أحمد البلوشي",
            "من شركة مسقط للخدمات اللوجستية",
            "تسعة خمسة أربعة أربعة ثلاثة اثنين واحد واحد",
            "خادم الملفات عندنا مشفر وفيه رسالة فدية",
            "قبل حوالي عشرين دقيقة",
        ],
    },
    "code_switched": {
        "lang": "ar",
        "lines": [
            "عربي لو سمحت",
            "السلام عليكم، معك سالم الحارثي من شركة عمان للتأمين",
            "رقمي تسعة ثمانية سبعة ستة خمسة أربعة ثلاثة اثنين",
            "عندنا ransomware على الـ file server وكل الملفات صارت مشفرة",
            "بدأ الموضوع الصبح تقريبا الساعة ثمانية",
        ],
    },
    "digit_correction": {
        "lang": "en",
        "lines": [
            "English, please.",
            "Hi, it's Ahmed Al Balushi from Muscat Logistics",
            "nine five four four three two one one",
            "no, the fourth one is a seven",
        ],
    },
    # ROUTER: a bare name is not evidence of language -> ask once; still unclear -> default to Arabic.
    "router_unclear": {
        "lang": "ar",
        "lines": ["Ahmed", "Ahmed"],
    },
}


def all_lines() -> list[str]:
    seen, out = set(), []
    for s in SCRIPTS.values():
        for line in s["lines"]:
            if line not in seen:
                seen.add(line)
                out.append(line)
    for line in CONFIRM.values():
        if line not in seen:
            seen.add(line)
            out.append(line)
    return out
