"""Riyadh districts customers may ask for that are not in our live inventory."""

OTHER_DISTRICT_KEYWORDS: dict[str, list[str]] = {
    "Al Narjis": ["narjis", "النرجس", "نرجس"],
    "Al Yasmin": ["yasmin", "الياسمين", "ياسمين"],
    "Al Aqiq": ["aqiq", "العقيق", "عقيق"],
    "Al Uraija": ["uraija", "urayja", "العريجاء", "عريجاء"],
    "Al Sulay": ["sulay", "sulai", "السلي", "سلي"],
    "Al Rawdah": ["rawdah", "rawda", "الروضة", "روضة"],
    "Al Sahafa": ["sahafa", "sahafah", "الصحافة", "صحافة"],
    "Al Rabwah": ["rabwah", "rabwa", "الربوة", "ربوة"],
    "Al Hamra": ["hamra", "الحمراء", "حمراء"],
    "Al Wurud": ["wurud", "woroud", "الورود", "ورود"],
}

OTHER_DISTRICT_AR: dict[str, str] = {
    "Al Narjis": "النرجس",
    "Al Yasmin": "الياسمين",
    "Al Aqiq": "العقيق",
    "Al Uraija": "العريجاء",
    "Al Sulay": "السلي",
    "Al Rawdah": "الروضة",
    "Al Sahafa": "الصحافة",
    "Al Rabwah": "الربوة",
    "Al Hamra": "الحمراء",
    "Al Wurud": "الورود",
}

# Closest served districts when the requested district has no inventory.
PROXIMITY_TO_SERVED: dict[str, list[str]] = {
    "Al Narjis": ["Al Izdihar", "Al Mursalat", "Al Nuzha"],
    "Al Yasmin": ["Al Izdihar", "Al Mursalat", "Al Nuzha"],
    "Al Aqiq": ["Al Olaya", "Al Izdihar"],
    "Al Uraija": ["Al Malaz", "Al Olaya"],
    "Al Sulay": ["Al Malaz", "Al Olaya"],
    "Al Rawdah": ["Al Olaya", "Al Malaz"],
    "Al Sahafa": ["Al Mursalat", "Al Nuzha", "Al Izdihar"],
    "Al Rabwah": ["Al Olaya", "Al Malaz"],
    "Al Hamra": ["Al Olaya", "Al Malaz"],
    "Al Wurud": ["Al Olaya", "Al Mursalat"],
}

SERVED_DISTRICT_AR: dict[str, str] = {
    "Al Olaya": "العليا",
    "Al Izdihar": "الازدهار",
    "Al Mursalat": "المرسلات",
    "Al Malaz": "الملز",
    "Al Nuzha": "النزهة",
    "Al Kharj (city)": "الخرج",
}
