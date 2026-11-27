"""
Static reference data for the demo: hospitals, the ICMR drug catalogue and demo accounts.

HONESTY NOTES (kept in the data, not hidden):
* Hospitals are real public institutions with approximate bed counts (curated from public
  NHFR information); stock levels are SYNTHETIC and seeded deterministically.
* ``price_inr`` is an ILLUSTRATIVE per-unit procurement price, not an official tariff.
* ``baseline_per_bed_day`` is an ASSUMED non-outbreak consumption rate per bed per day.
"""
from __future__ import annotations

import uuid

_NS = uuid.UUID("5f0c3b5e-9d1a-4c5e-8b7e-0a1c2d3e4f50")

# name, district(census name), state, lat, lon, tier, beds, fixed_id (None -> deterministic uuid5)
HOSPITALS = [
    ("Rajiv Gandhi Government General Hospital", "Chennai", "Tamil Nadu", 13.0827, 80.2707, "State", 2600, "a4174db7-8319-4494-9585-c4777f408ed9"),
    ("Government Stanley Medical College Hospital", "Chennai", "Tamil Nadu", 13.1061, 80.2850, "State", 1500, None),
    ("Government District Headquarters Hospital Coimbatore", "Coimbatore", "Tamil Nadu", 11.0168, 76.9558, "District", 750, None),
    ("Erode Government District Hospital", "Erode", "Tamil Nadu", 11.3410, 77.7172, "District", 500, None),
    ("KEM Hospital Mumbai", "Mumbai", "Maharashtra", 19.0007, 72.8337, "State", 1800, "b1234567-0000-0000-0000-000000000002"),
    ("Pune District Hospital Sassoon", "Pune", "Maharashtra", 18.5158, 73.8569, "State", 1400, None),
    ("Nasik Civil Hospital", "Nashik", "Maharashtra", 19.9975, 73.7898, "District", 600, None),
    ("Balrampur Hospital Lucknow", "Lucknow", "Uttar Pradesh", 26.8467, 80.9462, "State", 1200, None),
    ("Government District Combined Hospital Varanasi", "Varanasi", "Uttar Pradesh", 25.3176, 82.9739, "District", 500, None),
    ("Government Medical College Gorakhpur", "Gorakhpur", "Uttar Pradesh", 26.7606, 83.3732, "District", 700, None),
    ("Government Medical College Thiruvananthapuram", "Thiruvananthapuram", "Kerala", 8.5241, 76.9366, "State", 1000, None),
    ("Kozhikode Government Medical College", "Kozhikode", "Kerala", 11.2588, 75.7804, "State", 1200, None),
    ("NRS Medical College and Hospital Kolkata", "Kolkata", "West Bengal", 22.5726, 88.3639, "State", 1500, None),
    ("Burdwan Medical College Hospital", "Barddhaman", "West Bengal", 23.2324, 87.8615, "State", 800, None),
    ("SMS Hospital Jaipur", "Jaipur", "Rajasthan", 26.9124, 75.7873, "State", 2000, None),
    ("Udaipur Government Hospital", "Udaipur", "Rajasthan", 24.5854, 73.7125, "District", 600, None),
    ("AIIMS New Delhi", "New Delhi", "Delhi", 28.5672, 77.2100, "State", 2484, "b1234567-0000-0000-0000-000000000001"),
    ("Victoria Hospital Bengaluru", "Bangalore", "Karnataka", 12.9634, 77.5755, "District", 1260, "b1234567-0000-0000-0000-000000000003"),
    ("PGIMER Chandigarh", "Chandigarh", "Chandigarh", 30.7649, 76.7765, "State", 2204, "b1234567-0000-0000-0000-000000000004"),
    # Malaria hotspots in the data (so the demo can show a real surge / a real burden):
    ("Sadar Hospital Godda", "Godda", "Jharkhand", 24.8267, 87.2133, "District", 200, None),
    ("District Hospital Budaun", "Budaun", "Uttar Pradesh", 28.0381, 79.1267, "District", 300, None),
    ("Sadar Hospital Chaibasa", "West Singhbhum", "Jharkhand", 22.5547, 85.8020, "District", 250, None),
]


def hospital_id(name: str, fixed: str | None) -> str:
    return fixed or str(uuid.uuid5(_NS, name))


# key -> name, generic, dose_mg, formulation, price_inr(per unit), icmr diseases, baseline units per bed per day
DRUGS = {
    "paracetamol_500mg_tablet":                  ("Paracetamol 500mg Tablet", "paracetamol", 500, "tablet", 1.2, ["dengue"], 0.60),
    "ors_sachet_27g":                            ("ORS Powder Sachet 27.9g (WHO Formula)", "oral rehydration salts", None, "sachet", 5.5, ["dengue", "cholera", "acute_diarrhoeal_disease"], 0.10),
    "ringer_lactate_500ml_iv_bag":               ("Ringer's Lactate Infusion 500ml", "ringer lactate", None, "iv_bag", 35.0, ["dengue", "malaria", "cholera", "acute_diarrhoeal_disease"], 0.12),
    "iv_normal_saline_500ml_bag":                ("Normal Saline 0.9% Infusion 500ml", "sodium chloride", None, "iv_bag", 28.0, ["dengue", "cholera"], 0.12),
    "iv_cannula_18g":                            ("IV Cannula 18G", "iv cannula", None, "other", 12.0, ["dengue"], 0.15),
    "artesunate_injection_60mg":                 ("Artesunate Injection 60mg", "artesunate", 60, "vial", 185.0, ["malaria"], 0.002),
    "artemether_lumefantrine_tablet_80_480mg":   ("Artemether-Lumefantrine 80/480mg Tablet", "artemether + lumefantrine", 80, "tablet", 6.5, ["malaria"], 0.02),
    "chloroquine_250mg_tablet":                  ("Chloroquine Phosphate 250mg Tablet", "chloroquine", 250, "tablet", 1.5, ["malaria"], 0.01),
    "primaquine_15mg_tablet":                    ("Primaquine 15mg Tablet", "primaquine", 15, "tablet", 2.5, ["malaria"], 0.01),
    "primaquine_45mg_tablet":                    ("Primaquine 45mg Tablet", "primaquine", 45, "tablet", 6.0, ["malaria"], 0.002),
    "dextrose_50pct_25ml":                       ("Dextrose 50% Injection 25ml", "dextrose", 12500, "vial", 22.0, ["malaria"], 0.01),
    "doxycycline_100mg_capsule":                 ("Doxycycline 100mg Capsule", "doxycycline", 100, "capsule", 3.0, ["cholera"], 0.03),
    "azithromycin_500mg_tablet":                 ("Azithromycin 500mg Tablet", "azithromycin", 500, "tablet", 22.0, ["cholera"], 0.04),
    "zinc_20mg_tablet":                          ("Zinc Sulphate 20mg Dispersible Tablet", "zinc sulphate", 20, "tablet", 3.0, ["cholera", "acute_diarrhoeal_disease"], 0.04),
    "cefixime_200mg_tablet":                     ("Cefixime 200mg Tablet", "cefixime", 200, "tablet", 12.0, ["acute_diarrhoeal_disease"], 0.05),
    "metronidazole_400mg_tablet":                ("Metronidazole 400mg Tablet", "metronidazole", 400, "tablet", 1.5, ["acute_diarrhoeal_disease"], 0.05),
}


def drug_id(key: str) -> str:
    return str(uuid.uuid5(_NS, f"drug:{key}"))


# Demo accounts: (email, facility label, hospital name). Passwords are NOT stored here: they come
# from the DEMO_PASSWORD secret at seed time.
_DEMO_USERS = [
    ("rajivgandhi@pharmasense.in", "Rajiv Gandhi Govt. General Hospital", "Rajiv Gandhi Government General Hospital"),
    ("aiims.delhi@pharmasense.in", "AIIMS New Delhi", "AIIMS New Delhi"),
    ("kem.mumbai@pharmasense.in", "KEM Hospital", "KEM Hospital Mumbai"),
    ("victoria.bangalore@pharmasense.in", "Victoria Hospital", "Victoria Hospital Bengaluru"),
    ("pgimer.chandigarh@pharmasense.in", "PGIMER Chandigarh", "PGIMER Chandigarh"),
    ("godda@pharmasense.in", "Sadar Hospital Godda", "Sadar Hospital Godda"),
    ("budaun@pharmasense.in", "District Hospital Budaun", "District Hospital Budaun"),
    ("chaibasa@pharmasense.in", "Sadar Hospital Chaibasa", "Sadar Hospital Chaibasa"),
]
_HOSP = {h[0]: h for h in HOSPITALS}
DEMO_USERS = [(email, facility, hospital_id(name, _HOSP[name][7])) for email, facility, name in _DEMO_USERS]

# Share of a district's cases that one hospital is assumed to treat, by tier (ASSUMPTION, tunable).
HOSPITAL_CASE_SHARE = {"State": 0.12, "District": 0.20, "CHC": 0.30, "PHC": 0.40}
