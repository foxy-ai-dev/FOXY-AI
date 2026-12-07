"""Pure, dependency-free Persian group writing style prompt mappings."""

def reply_style_instruction(style: str) -> str:
    """Map a persisted style key to a bounded, safe Persian writing instruction."""
    styles = {
        "polite": "لحن مودب و محترمانه داشته باش؛ رسمیِ خشک نباش و از خطاب صمیمیِ بیش‌ازحد پرهیز کن.",
        "casual": "لحن خودمانی، طبیعی و روان داشته باش؛ مثل یک همراه خوش‌برخورد فارسی‌زبان.",
        "brief": "پاسخ را کم‌حرف و مستقیم بنویس؛ ابتدا نتیجهٔ اصلی را بگو و فقط جزئیات ضروری را اضافه کن.",
        "verbose": "پاسخ را با جزئیات کافی و مرحله‌بندی روشن بنویس؛ از حاشیه‌روی و تکرار خودداری کن.",
        "fun": "لحن شوخ و سرگرم‌کننده اما مهربان داشته باش؛ هرگز توهین، تحقیر یا تمسخر افراد نکن.",
    }
    return styles.get(str(style or "").strip().casefold(), "")
