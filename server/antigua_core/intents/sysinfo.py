"""Internet and server-health questions, answered by antigua_core/sysinfo.py.

Every pattern names the internet/Wi-Fi/connection or the server/system/CPU/
GPU/disk, so "how are you doing" and "is everything okay?" stay chat, and
"temperature inside" stays the thermostat's.
"""

import re

_NET = r"(?:the\s+)?(?:internet|wi-?fi|network|connection|internet\s+connection)"
_BOX = r"(?:the\s+)?(?:server|system|computer|box)"

# The language model itself: "what model are you", "are you Qwen", "who made Qwen".
_MODEL = r"(?:(?:language|ai|a\.i\.)\s+)?(?:model|llm)"
_YOUR_MODEL = rf"(?:your|the|antigua'?s)\s+(?:{_MODEL}|brain)"

# Electricity per question (energy.py). Always names power/energy/electricity
# and you/that/this, so "how much power does a fridge use" stays a question.
_POWER = r"(?:power|energy|electricity|juice|watts?)"
_THAT = r"(?:that|this|it|you|that\s+(?:answer|question|one)|the\s+last\s+(?:one|answer|question))"

_SYSINFO_RE = [
    ("energy_month", re.compile(
        rf"\bhow\s+much\s+{_POWER}\s+(?:have|did)\s+(?:you|we|your\s+questions)\s+(?:use|used|burn|burned)\b.{{0,20}}\bthis\s+month\b|"
        rf"\byour\s+{_POWER}\s+(?:use|usage|cost)\s+(?:for\s+)?this\s+month\b|"
        r"\bwhat\s+(?:have|did)\s+(?:you|your\s+questions)\s+cost\s+(?:in\s+(?:power|energy|electricity)\s+)?this\s+month\b|"
        r"\bhow\s+much\s+(?:do|did)\s+(?:you|your\s+questions|our\s+questions)\s+cost\b|"
        r"\bwhat\s+(?:do|does)\s+(?:it|you)\s+cost\s+to\s+run\s+you\b|"
        r"\bwhat\s+(?:do\s+you|does\s+antigua)\s+cost\s+to\s+run\b|"
        r"\bhow\s+much\s+(?:does|do)\s+(?:it|you)\s+cost\s+to\s+run\s+(?:you|antigua)\b|"
        r"\byour\s+(?:electric(?:ity)?|power)\s+bill\b", re.I)),
    ("energy_today", re.compile(
        rf"\bhow\s+much\s+{_POWER}\s+(?:have|did)\s+(?:you|we|your\s+questions)\s+(?:use|used|burn|burned)\b(?:.{{0,20}}\btoday\b)?|"
        rf"\byour\s+{_POWER}\s+(?:use|usage|cost)\s+(?:for\s+)?today\b|"
        rf"\bhow\s+much\s+{_POWER}\s+(?:does|do)\s+(?:you|the\s+server|antigua)\s+(?:use|need|draw)\b", re.I)),
    ("energy_last", re.compile(
        rf"\bhow\s+much\s+{_POWER}\s+(?:did|does)\s+{_THAT}\s+(?:use|take|cost|need|burn)\b|"
        rf"\bwhat\s+(?:did|does)\s+{_THAT}\s+cost\s+in\s+(?:power|energy|electricity)\b|"
        rf"\bhow\s+much\s+(?:did|does)\s+{_THAT}\s+cost\s+in\s+(?:power|energy|electricity)\b|"
        rf"\b(?:power|energy|electricity)\s+(?:cost|use|usage)\s+(?:of|for)\s+{_THAT}\b", re.I)),
    ("model_maker", re.compile(
        rf"\bwho\s+(?:made|makes|built|trained|created|develops|developed)\s+(?:qwen|{_YOUR_MODEL})\b|"
        r"\bwhere\s+(?:does|did)\s+qwen\s+come\s+from\b|\bwhat\s+company\s+(?:made|makes)\s+qwen\b", re.I)),
    ("model_size", re.compile(
        rf"\bhow\s+(?:big|large|smart|many\s+parameters)\s+(?:is|are|does)\s+(?:{_YOUR_MODEL}|you|qwen)\b|"
        rf"\bhow\s+many\s+parameters\s+(?:do\s+you|does\s+(?:{_YOUR_MODEL}|qwen|it))\b|"
        rf"\b(?:size\s+of\s+{_YOUR_MODEL}|your\s+(?:model|parameter)\s+size)\b", re.I)),
    ("model_where", re.compile(
        r"\b(?:are|is)\s+(?:you|this|it|antigua|everything)\s+(?:running\s+)?"
        r"(?:in\s+the\s+cloud|on\s+the\s+cloud|local(?:ly)?|cloud[-\s]based|on\s+the\s+internet)\b|"
        r"\bdo(?:es)?\s+(?:you|my\s+voice|what\s+i\s+say)\s+(?:go|get\s+sent|leave)\s+(?:to\s+the\s+cloud|the\s+house)\b|"
        r"\bwhich\s+server\s+(?:are\s+you|is\s+(?:answering|running))\b|"
        r"\bare\s+you\s+on\s+the\s+(?:backup|main|primary)\b", re.I)),
    ("model", re.compile(
        rf"\bwhat\s+(?:kind\s+of\s+)?{_MODEL}\s+(?:are\s+you|is\s+this|do\s+you|are\s+you\s+(?:running|using|on|based\s+on))\b|"
        rf"\bwhat(?:'s|\s+is)\s+{_YOUR_MODEL}\b|"
        rf"\bwhich\s+(?:{_MODEL}|ai)\s+(?:are\s+you|do\s+you|is\s+(?:this|antigua|running)|runs\s+you)\b|"
        r"\bwhat\s+(?:are\s+you|is\s+antigua)\s+(?:running\s+on|built\s+on|based\s+on|powered\s+by)\b|"
        r"\bwhat\s+(?:runs|powers)\s+(?:you|antigua)\b|"
        r"\b(?:are\s+you|is\s+(?:this|antigua))\s+(?:running\s+(?:on\s+)?|based\s+on\s+|using\s+)?qwen\b", re.I)),
    ("net_outages", re.compile(
        rf"\bwhen\s+(?:did|was)\s+{_NET}\s+(?:go(?:ing)?\s+(?:out|down)|last\s+(?:out|down)|"
        r"come\s+back|drop|out|down)\b|"
        rf"\bhow\s+long\s+(?:was|has)\s+{_NET}\s+(?:been\s+)?(?:down|out)\b|"
        r"\b(?:last|recent|any)\s+(?:internet\s+|network\s+|wi-?fi\s+)?outages?\b|"
        r"\binternet\s+outages?\b|"
        rf"\bhas\s+{_NET}\s+(?:gone|been)\s+(?:out|down)\b", re.I)),
    ("net_why", re.compile(
        rf"\bwhy\s+(?:is|isn'?t|is\s+not|did)\s+{_NET}\b|"
        rf"\bwhat(?:'s|\s+is)\s+(?:wrong|going\s+on|up)\s+with\s+{_NET}\b", re.I)),
    ("net_status", re.compile(
        rf"\b(?:is|are)\s+{_NET}\s+(?:down|out|working|up|ok(?:ay)?|back(?:\s+up)?|slow|connected)\b|"
        r"\b(?:do|does)\s+(?:you|we|antigua)\s+have\s+(?:an?\s+|any\s+)?"
        r"(?:internet|wi-?fi|network|connection|internet\s+connection)\b|"
        r"\bare\s+(?:you|we)\s+(?:online|offline|connected(?:\s+to\s+the\s+internet)?)\b|"
        r"\bis\s+there\s+(?:an?\s+|any\s+)?(?:internet|connection)\b|"
        rf"\b(?:check|test)\s+{_NET}\b|\b(?:internet|network|wi-?fi)\s+status\b|"
        r"\bcan\s+you\s+(?:get\s+)?(?:online|on\s+the\s+internet|reach\s+the\s+internet)\b", re.I)),
    ("temp", re.compile(
        r"\b(?:cpu|processor|server|gpu|computer|system)\s+(?:temp|temperature)s?\b|"
        r"\bhow\s+(?:hot|warm)\s+(?:is|are)\s+(?:the\s+)?(?:server|cpu|gpu|computer|processor)\b", re.I)),
    ("gpu", re.compile(
        r"\b(?:gpu|graphics\s+card)\s+(?:usage|load|status|busy|use)\b|"
        r"\bhow(?:'s|\s+is)\s+the\s+(?:gpu|graphics\s+card)\b|"
        r"\bhow\s+busy\s+is\s+the\s+(?:gpu|graphics\s+card)\b|\bvram\b", re.I)),
    ("load", re.compile(
        r"\b(?:cpu|processor|server|system)\s+(?:load|usage|use)\b|\bload\s+average\b|"
        rf"\bhow\s+(?:busy|loaded)\s+is\s+(?:{_BOX}|the\s+(?:cpu|processor))\b", re.I)),
    ("memory", re.compile(
        r"\b(?:memory|ram)\s+(?:usage|use)\b|"
        r"\bhow\s+much\s+(?:memory|ram)\s+(?:is\s+)?(?:used|free|left|available|"
        r"(?:are\s+you|is\s+the\s+server)\s+using)\b|"
        r"\b(?:server|system)(?:'s)?\s+(?:memory|ram)\b", re.I)),
    ("disk", re.compile(
        r"\b(?:disk|drive|hard\s+drive|storage)\s+(?:space|usage|use)\b|"
        r"\bhow\s+full\s+(?:is|are)\s+(?:the\s+)?(?:disks?|drives?|storage|server)\b|"
        r"\bhow\s+much\s+(?:disk\s+|storage\s+|hard\s+drive\s+)?(?:space|storage)\s+"
        r"(?:is\s+|do\s+(?:you|we)\s+have\s+)?(?:left|free|available)\b", re.I)),
    ("uptime", re.compile(
        rf"\buptime\b|\bhow\s+long\s+has\s+{_BOX}\s+been\s+(?:up|running|on)\b|"
        rf"\bwhen\s+did\s+{_BOX}\s+(?:last\s+)?(?:restart|reboot|start)\b", re.I)),
    ("services", re.compile(
        r"\bis\s+everything\s+(?:running|up(?:\s+and\s+running)?)\b|"
        r"\bare\s+(?:all\s+)?(?:the\s+|your\s+)?services\s+(?:running|up|working|okay|ok)\b|"
        r"\bare\s+all\s+(?:your\s+|the\s+)?systems\s+(?:go|working|running|up|okay|ok)\b|"
        r"\bare\s+any\s+(?:services|systems)\s+down\b", re.I)),
    ("summary", re.compile(
        rf"\b(?:server|system|systems)\s+(?:status|health|report|check)\b|"
        rf"\bhow(?:'s|\s+is)\s+{_BOX}\s+(?:doing|running|holding\s+up)?\b|"
        r"\b(?:run|do)\s+a\s+(?:health|system|systems|status)\s+check\b|"
        r"\bhow\s+are\s+your\s+systems\b|\bstatus\s+report\b|\bhealth\s+check\b", re.I)),
]


def parse_sysinfo_request(text: str) -> str | None:
    """"net_status" / "net_why" / "net_outages" / "summary" / "services" /
    "load" / "memory" / "disk" / "temp" / "gpu" / "uptime" /
    "model" / "model_size" / "model_where" / "model_maker" /
    "energy_last" / "energy_today" / "energy_month", or None."""
    for kind, rx in _SYSINFO_RE:
        if rx.search(text):
            return kind
    return None
