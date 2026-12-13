"""Product page text for POD items (v24.54): what it is, material/care, size chart for clothes, how long it takes. Plain facts that are true for any print-on-demand
item; no made-up claims (no "100% cotton" etc., because the real blank depends on the supplier's product)."""
from __future__ import annotations

SIZE_CHART = {  # generic chest widths in cm for a regular unisex tee/hoodie; the supplier's own chart is the authority
    "S": "46", "M": "51", "L": "56", "XL": "61", "2XL": "66"}

_ABOUT = {
    "tshirt": ("T-shirt", "Print aapke order ke baad banta hai, isliye har piece fresh print hota hai.", "Ulta karke thande paani mein dhoyein, seedha iron print par na karein."),
    "hoodie": ("Hoodie", "Print order ke baad banta hai, har piece fresh print hota hai.", "Ulta karke thande paani mein dhoyein, tumble dry na karein."),
    "mug": ("Mug", "Design order ke baad print hota hai.", "Haath se dhona sabse achha rehta hai; microwave aur dishwasher ke liye supplier ki guideline dekhein."),
    "phone_case": ("Phone case", "Design order ke baad print hota hai. Apna phone model order se pehle jaanch lein.", "Geele kapde se saaf karein, tez chemical se bachayein."),
    "poster": ("Poster", "Design order ke baad print hota hai.", "Dhoop aur nami se door rakhein."),
    "tote": ("Tote bag", "Design order ke baad print hota hai.", "Thande paani mein haath se dhoyein."),
    "bottle": ("Bottle", "Design order ke baad print hota hai.", "Haath se dhoyein."),
    "mousepad": ("Mouse pad", "Design order ke baad print hota hai.", "Geele kapde se saaf karein."),
    "sticker": ("Sticker", "Design order ke baad print hota hai.", "Chipkane se pehle surface saaf aur sookhi rakhein."),
}


def description(ptype: str, text: str, niche: str = "", ship_note: str = "") -> str:
    name, how, care = _ABOUT.get(ptype, ("Product", "Design order ke baad print hota hai.", ""))
    lines = [f'{name} with the design "{text}".', how, "Original design, sirf yahin milta hai."]
    if care:
        lines.append(f"Dekhbhaal: {care}")
    if ptype in ("tshirt", "hoodie"):
        lines.append("Size guide (chest, cm, andaaza): " + ", ".join(f"{k} {v}" for k, v in SIZE_CHART.items()) + ". Sahi naap ke liye product ka size chart dekhein.")
    lines.append("Delivery: print + shipping mein aam taur par 5-12 working din lagte hain (jagah ke hisaab se badal sakta hai).")
    if ship_note:
        lines.append(ship_note)
    return "\n".join(lines)
