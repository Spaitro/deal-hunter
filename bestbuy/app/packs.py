"""Ready-made watch bundles, installable in one click from the Watches tab."""

PARTS = "abcat0507000"     # Computer Cards & Components (GPU, CPU, RAM, mobo, PSU, case, cooling)
MONITORS = "abcat0509000"  # Monitors

# Watches on the same category share one fetch per scan, so splitting by part costs no extra API calls.
PACKS = {
    "pc-hardware": {
        "title": "🖥 PC Hardware",
        "watches": [
            {"name": "🎮 GPUs", "type": "category", "query": PARTS,
             "include_words": "graphics card|geforce|radeon|rtx|intel arc",
             "exclude_words": "riser,bracket,support,holder,cable,backplate,water block",
             "min_discount_pct": 8, "min_savings": 25},
            {"name": "🧠 CPUs", "type": "category", "query": PARTS,
             "include_words": "processor", "exclude_words": "cooler,fan,thermal,motherboard",
             "min_discount_pct": 8, "min_savings": 15},
            {"name": "🔌 Motherboards", "type": "category", "query": PARTS,
             "include_words": "motherboard", "min_discount_pct": 10, "min_savings": 15},
            {"name": "💾 RAM", "type": "category", "query": PARTS,
             "include_words": "ddr4|ddr5", "exclude_words": "gddr,graphics,laptop,so-dimm,sodimm,motherboard",
             "min_discount_pct": 10},
            {"name": "⚡ Power supplies", "type": "category", "query": PARTS,
             "include_words": "power supply", "exclude_words": "ups,battery",
             "min_discount_pct": 10, "min_rating": 4.3},
            {"name": "🧊 Cooling", "type": "category", "query": PARTS,
             "include_words": "cooler|cooling|liquid|aio|fan", "min_discount_pct": 15},
            {"name": "📦 Cases", "type": "category", "query": PARTS,
             "include_words": "case|tower|chassis", "exclude_words": "fan,cooler,carrying,sleeve",
             "min_discount_pct": 15},
            {"name": "💽 Internal SSDs", "type": "search", "query": "internal ssd",
             "exclude_words": "external,portable", "min_discount_pct": 10},
            {"name": "🖥 Gaming monitors", "type": "category", "query": MONITORS,
             "include_words": "gaming|oled|144hz|165hz|170hz|180hz|240hz|280hz|360hz|480hz|500hz",
             "min_discount_pct": 12, "min_savings": 30, "min_rating": 4.0},
            {"name": "🔥 PC part steals (score 75+)", "type": "category", "query": PARTS,
             "min_score": 75},
        ],
    },
}
