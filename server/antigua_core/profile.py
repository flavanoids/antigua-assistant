"""The people card: "show me" after "who was Frida Kahlo".

Built from Wikidata on demand (two or three requests): who the subject is
(musician, artist, politician, group…), the facts that matter for that kind,
and one row along the bottom — a band's members, a politician's offices, an
artist's works, a musician's albums (covers from the Cover Art Archive by
their MusicBrainz id). Nothing is written by the model; a subject that isn't
a person or a group (an event, a place) gets no card, and the caller falls
back to pictures.
"""

import hashlib
import logging
import re
from urllib.parse import quote
import time
from datetime import date

from . import photo_pick
from .knowledge import Topic, _format_time

log = logging.getLogger("antigua_core")

_HUMAN = "Q5"
_MUSIC = re.compile(r"singer|musician|rapper|songwriter|composer|guitarist|drummer|pianist|"
                    r"bassist|disc jockey|record producer|violinist|bandleader")
_ART = re.compile(r"painter|sculptor|photographer|illustrator|visual artist|printmaker|muralist|"
                  r"architect|^artist")
_SPORT = re.compile(r"player|athlete|boxer|swimmer|sprinter|wrestler|cyclist|golfer|racing driver|"
                    r"tennis|skater|gymnast")
_POLITICS = re.compile(r"politician|statesman|monarch|president|senator|governor|prime minister|"
                       r"military|emperor|king|queen")
_KINDS = [  # (pattern, kicker), in priority order
    (_MUSIC, "Musician"), (_ART, "Artist"), (re.compile(r"actor|actress"), "Actor"),
    (_SPORT, "Athlete"), (_POLITICS, "Politician"),
    (re.compile(r"physicist|chemist|mathematician|biologist|scientist|astronomer|inventor|engineer"),
     "Scientist"),
    (re.compile(r"writer|novelist|poet|playwright|author"), "Writer"),
]
_MB = "https://musicbrainz.org/ws/2/release-group"
# Reissues aren't another album: "Fearless (Taylor's Version)", "… (deluxe)".
_EDITION = re.compile(r"(?i)\((?:[^)]*\b(?:deluxe|edition|version|remaster(?:ed)?|live|anniversary|"
                      r"expanded|vault)\b[^)]*)\)|\bthe vault\b")
_MAX_FACTS = 6
_TOP_AWARD = re.compile(r"(?i)nobel|pulitzer|academy award|grammy|emmy|tony award|golden globe|"
                        r"medal of freedom|congressional gold|hall of fame|kennedy center|"
                        r"booker|fields medal|olympic")
_PROPS = ("P31 P18 P569 P570 P19 P20 P106 P39 P102 P26 P136 P135 P527 P571 P576 P740 P800 "
          "P166 P1303 P495 P27 P434").split()


def _claims(ent: dict, pid: str) -> list:
    return [c for c in ent.get("claims", {}).get(pid, []) if c.get("rank") != "deprecated"]


def _value(c: dict):
    return c.get("mainsnak", {}).get("datavalue", {}).get("value")


def _ids(ent: dict, pid: str) -> list:
    return [v["id"] for c in _claims(ent, pid) if isinstance(v := _value(c), dict) and "id" in v]


def _year(t: dict | None) -> int | None:
    m = re.match(r"\+(\d+)", (t or {}).get("time", ""))
    return int(m.group(1)) if m else None


def _date(t: dict | None) -> date | None:
    m = re.match(r"\+(\d+)-(\d\d)-(\d\d)", (t or {}).get("time", ""))
    if not m or (t or {}).get("precision", 0) < 11:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _time(ent: dict, pid: str) -> dict | None:
    for c in _claims(ent, pid):
        v = _value(c)
        if isinstance(v, dict) and "time" in v:
            return v
    return None


def _qual_year(c: dict, pid: str) -> int | None:
    for q in c.get("qualifiers", {}).get(pid, []):
        y = _year(q.get("datavalue", {}).get("value"))
        if y:
            return y
    return None


def _span(start: int | None, end: int | None, alive: bool = True) -> str:
    if start and end:
        return f"{start}–{end}" if start != end else str(start)
    if start:
        return f"since {start}" if alive else str(start)
    return f"until {end}" if end else ""


def commons(name: str, width: int = 1280) -> str:
    """A Commons file name -> a scaled thumbnail URL (no lookup)."""
    name = name.strip().replace(" ", "_")
    h = hashlib.md5(name.encode()).hexdigest()
    base = f"https://upload.wikimedia.org/wikipedia/commons/thumb/{h[0]}/{h[:2]}/{name}/{width}px-{name}"
    return base + (".png" if name.lower().endswith((".svg", ".tif", ".tiff")) else "")


def _image(ent: dict, width: int = 1280) -> str:
    for c in _claims(ent, "P18"):
        if isinstance(v := _value(c), str):
            return commons(v, width)
    return ""


def _age(born: date | None, until: date) -> int | None:
    if not born:
        return None
    return until.year - born.year - ((until.month, until.day) < (born.month, born.day))


class _Wd:
    def __init__(self, wk, lang: str):
        self.wk, self.lang = wk, lang

    def entities(self, ids: list, props: str = "claims|labels") -> dict:
        out: dict = {}
        ids = list(dict.fromkeys(i for i in ids if i))
        for i in range(0, len(ids), 50):
            out.update(self.wk._wd(action="wbgetentities", ids="|".join(ids[i:i + 50]),
                                   props=props, languages=f"{self.lang}|en").get("entities", {}))
        return out

    def label(self, ent: dict | None) -> str:
        lab = (ent or {}).get("labels", {})
        return (lab.get(self.lang) or lab.get("en") or {}).get("value", "")


def kicker(description: str, occupations: list, has_offices: bool, died: int | None) -> str:
    """What the subject is known as: the article's own description decides
    first ("American actress and singer" -> Actor, its first word that
    matches), then the occupations in priority order."""
    kind, desc = "Person", (description or "").lower()
    hits = [(m.start(), name) for rx, name in _KINDS if (m := rx.search(desc))]
    if hits:
        kind = min(hits)[1]
    else:
        occ = [o.lower() for o in occupations]
        for rx, name in _KINDS:
            if any(rx.search(o) for o in occ):
                kind = name
                break
    if kind == "Person" and has_offices:
        kind = "Politician"
    if died and died < date.today().year - 50 and kind in ("Person", "Politician", "Writer"):
        kind = "Historical figure"
    return kind


def _subtitle(description: str, span: str) -> str:
    d = re.sub(r"\s*\([^)]*\d{3,4}[^)]*\)", "", description or "").strip()
    d = d[:1].upper() + d[1:]
    return " · ".join(x for x in (d, span) if x)


def build(wk, topic: Topic, today: date) -> dict | None:
    """The `profile` card for a person or group topic, or None."""
    if not topic.qid:
        return None
    wd = _Wd(wk, topic.lang)
    ent = wd.entities([topic.qid])[topic.qid]
    human = _HUMAN in _ids(ent, "P31")
    members = _claims(ent, "P527") if not human else []
    founded = _year(_time(ent, "P571"))
    is_group = not human and (members or (founded and (_ids(ent, "P136") or _ids(ent, "P740"))))
    if not human and not is_group:
        return None

    works = _ids(ent, "P800")[:12]
    member_ids = [_value(c)["id"] for c in members if isinstance(_value(c), dict)][:10]
    offices = _claims(ent, "P39")
    refs = (_ids(ent, "P106") + _ids(ent, "P19") + _ids(ent, "P20") + _ids(ent, "P102")[:2]
            + _ids(ent, "P136")[:3] + _ids(ent, "P135")[:2] + _ids(ent, "P26")[:2]
            + _ids(ent, "P740")[:1] + [v["id"] for c in offices if isinstance(v := _value(c), dict)]
            + _ids(ent, "P69")[:2] + _ids(ent, "P264")[:2] + _ids(ent, "P1303")[:3]
            + _ids(ent, "P166")[:40] + _ids(ent, "P54")[-2:] + _ids(ent, "P413")[:1]
            + works + member_ids)
    labels = wd.entities(refs, "labels|claims")
    lab = lambda i: wd.label(labels.get(i))  # noqa: E731
    names = lambda pid, n=3: [_tidy(x) for x in map(lab, _ids(ent, pid)[:n]) if x]  # noqa: E731

    images = []
    photo = _image(ent)
    if photo:
        images.append({"id": "P", "url": photo, "thumb_url": _image(ent, 960),
                       "title": topic.title, "source": "wikipedia.org"})
    elif topic.image.get("url"):
        images.append({"id": "P", "url": topic.image["url"], "title": topic.title,
                       "source": "wikipedia.org"})

    photos = ["P"] if images else []
    # The chosen photos (photo_pick.py) once they're ready; until then
    # their other portraits and the article's photos.
    chosen = photo_pick.cached(topic.qid)
    if chosen:
        extra = [(commons(f), commons(f, 960)) for f in chosen]
        chosen_photos = True
    else:
        if chosen is None:
            photo_pick.start(wk, topic.qid, topic.lang)
        more = [commons(v) for c in _claims(ent, "P18")[1:3] if isinstance(v := _value(c), str)]
        extra = [(u, None) for u in more + gallery(wk, topic, human, photo)]
        chosen_photos = False
    for k, (url, thumb) in enumerate(extra[:4], 1):
        images.append({"id": f"G{k}", "url": url, "title": topic.title, "source": "wikipedia.org",
                       **({"thumb_url": thumb} if thumb else {})})
        photos.append(f"G{k}")

    facts: list = []
    row: list = []
    row_label, row_style = "", "tiles"
    if human:
        born_t, died_t = _time(ent, "P569"), _time(ent, "P570")
        born, died = _date(born_t), _date(died_t)
        by, dy = _year(born_t), _year(died_t)
        occ = names("P106", 8)
        kind = kicker(topic.description, occ, bool(offices), dy)
        span = (f"{by}–{dy}" if by and dy else
                f"born {by}" + (f", age {_age(born, today)}" if born else "") if by else "")
        towns = _towns(wd, labels, [(_ids(ent, p) or [""])[0] for p in ("P19", "P20")])
        place = lambda pid: towns.get((_ids(ent, pid) or [""])[0], "")  # noqa: E731
        if born_t:
            facts.append({"label": "Born", "value": " · ".join(
                x for x in (_format_time(born_t), place("P19")) if x)})
        if died_t:
            age = _age(born, died) if born and died else None
            facts.append({"label": "Died", "value": " · ".join(
                x for x in (_format_time(died_t), place("P20") + (f", age {age}" if age else "")) if x)})
        active = _active(ent)
        common = [("Spouse", names("P26", 1)), ("Education", names("P69", 1)),
                  ("Awards", _awards(ent, lab))]
        extra = {
            "Musician": [("Genres", names("P136")), ("Instruments", names("P1303")),
                         ("Active", [active]), ("Labels", names("P264", 2))],
            "Artist": [("Movement", names("P135", 2)), ("Known as", occ[:3])],
            "Politician": [("Party", names("P102", 2))],
            "Historical figure": [("Party", names("P102", 2)), ("Known as", occ[:3])],
            "Actor": [("Active", [active]), ("Also", [o for o in occ[:4] if "act" not in o][:2])],
            "Athlete": [("Team", _team(ent, lab)), ("Position", names("P413", 1)),
                        ("Active", [active])],
        }.get(kind, [("Known as", occ[:3]), ("Active", [active])])
        for label, vals in extra + common:
            vals = [v for v in vals if v]
            if vals and len(facts) < _MAX_FACTS:
                facts.append({"label": label, "value": _cap(", ".join(vals))})
        if offices and kind in ("Politician", "Historical figure"):
            row_label, row_style, row = "Offices held", "text", _offices(offices, lab)
        elif kind == "Musician":
            row_label, row = "Albums", _albums(wk, ent, works, labels, wd, images)
        elif works:
            row_label, row = "Known for", _works(works, labels, wd, images)
    else:
        kind = "Band" if _ids(ent, "P136") else "Group"
        ended = _year(_time(ent, "P576"))
        span = _span(founded, ended, not ended)
        where = lab((_ids(ent, "P740") or [""])[0])
        if founded:
            facts.append({"label": "Formed", "value": " · ".join(x for x in (str(founded), where) if x)})
        if ended:
            facts.append({"label": "Split", "value": str(ended)})
        if g := names("P136"):
            facts.append({"label": "Genres", "value": _cap(", ".join(g))})
        everyone = [c for c in members if isinstance(_value(c), dict)]
        stayed = [c for c in everyone if _qual_year(c, "P582") in (None, ended)]
        if everyone:
            facts.append({"label": "Members", "value": str(len(stayed)) + (
                f" ({len(everyone)} over the years)" if len(everyone) > len(stayed) else "")})
        for label, vals in (("Labels", names("P264", 2)), ("Awards", _awards(ent, lab))):
            if vals and len(facts) < _MAX_FACTS:
                facts.append({"label": label, "value": _cap(", ".join(vals))})
        row_label, row_style = "Members", "faces"
        row = _members(members, labels, wd, images, ended)
        if not row and works:
            row_label, row_style, row = "Albums", "tiles", _albums(wk, ent, works, labels, wd, images)

    return {
        "kind": "profile", "kicker": kind, "name": topic.title.split(" (")[0],
        "subtitle": _subtitle(topic.description, span), "images": images[:12],
        "summary": summary(topic.lead), "photos": photos, "facts": facts[:_MAX_FACTS], "row_label": row_label if row else "", "row_style": row_style,
        "row": row[:5], "hint": "tell me more",
        "chosen_photos": chosen_photos,  # Antigua's own note; popped before it's sent
    }


def picked_images(files: list, title: str, prefix: str = "G") -> list:
    """Card images for chosen Commons files: G1… (or H1… when they replace
    the photos of a card already up, so the screen never reuses a cached id)."""
    return [{"id": f"{prefix}{k}", "url": commons(f), "thumb_url": commons(f, 960),
             "title": title, "source": "wikipedia.org"} for k, f in enumerate(files, 1)]


def _offices(claims: list, lab) -> list:
    """Each office once, its first start to its last end, in order."""
    by: dict = {}
    for c in claims:
        v = _value(c)
        if not isinstance(v, dict):
            continue
        name = lab(v["id"])
        s, e = _qual_year(c, "P580"), _qual_year(c, "P582")
        if not name or "-elect" in name or not (s or e):
            continue
        o = by.setdefault(name, [s, e, False])
        o[0] = min(x for x in (o[0], s) if x) if (o[0] or s) else None
        o[1] = max(x for x in (o[1], e) if x) if (o[1] or e) else None
        o[2] = o[2] or (s is not None and e is None)  # a term with no end: in office now
    rows = sorted(by.items(), key=lambda kv: kv[1][0] or 9999)
    if len(rows) > 4:  # the latest four: the top office is usually the last
        rows = rows[-4:]
    return [{"title": _office(n), "meta": _span(s, None if now else e)}
            for n, (s, e, now) in rows]


def _office(name: str) -> str:
    """"Member of the Illinois House of Representatives" -> "Illinois House
    of Representatives", "President of the United States" -> "President of
    the U.S."."""
    name = re.sub(r"(?i)^member of (?:the )?", "", name)
    name = re.sub(r"\bUnited States\b", "U.S.", name)
    return _cap(name)


def _members(claims: list, labels: dict, wd, images: list, ended: int | None) -> list:
    """Members, those who stayed to the end (or are in it now) first."""
    out = []
    for c in claims:
        v = _value(c)
        if not isinstance(v, dict):
            continue
        ent = labels.get(v["id"])
        name = wd.label(ent)
        if not name:
            continue
        s, e = _qual_year(c, "P580"), _qual_year(c, "P582")
        out.append((e is not None and e != ended, name, _span(s, e, ended is None), ent))
    out.sort(key=lambda x: x[0])
    row = []
    for _left, name, meta, ent in out[:5]:
        img = None
        if url := _image(ent or {}, 330):
            img = f"M{len(row)}"
            images.append({"id": img, "url": url, "thumb_url": _image(ent, 250), "title": name,
                           "source": "wikipedia.org"})
        row.append({"title": name, "meta": meta, "image": img})
    return row


def _work_year(ent: dict) -> int | None:
    return _year(_time(ent, "P577")) or _year(_time(ent, "P571"))


def _works(ids: list, labels: dict, wd, images: list) -> list:
    row = []
    for i in ids:
        ent = labels.get(i) or {}
        name = wd.label(ent)
        if not name:
            continue
        img = None
        if url := _image(ent, 500):
            img = f"W{len(row)}"
            images.append({"id": img, "url": url, "thumb_url": _image(ent, 330), "title": name,
                           "source": "wikipedia.org"})
        y = _work_year(ent)
        row.append({"title": _cap(name), "meta": str(y) if y else "", "image": img})
        if len(row) == 4:
            break
    return row


def _albums(wk, artist: dict, ids: list, labels: dict, wd, images: list) -> list:
    """Studio albums from MusicBrainz (the artist's id, P434), spread across
    the career; covers from the Cover Art Archive. Wikidata's notable works
    when MusicBrainz has none."""
    found = []
    mbid = next((v for c in _claims(artist, "P434") if isinstance(v := _value(c), str)), None)
    if mbid:
        data = {}
        for attempt in (0, 1):  # MusicBrainz answers 503 above one request a second
            try:
                data = wk._get(_MB, {"artist": mbid, "type": "album", "fmt": "json", "limit": 100})
                break
            except Exception as e:
                if attempt:
                    log.warning("Profile: MusicBrainz albums failed: %s", e)
                else:
                    time.sleep(1.2)
        seen = set()
        for g in data.get("release-groups", []):
            y = (g.get("first-release-date") or "")[:4]
            key = re.sub(r"\W+", "", g.get("title", "").lower())
            if (g.get("secondary-types") or not y.isdigit() or key in seen
                    or _EDITION.search(g.get("title", ""))):
                continue
            seen.add(key)
            found.append((int(y), g["title"], g["id"]))
    found.sort()
    if len(found) > 4:  # spread across the career
        n = len(found)
        found = [found[round(k * (n - 1) / 3)] for k in range(4)]
    row = []
    for y, name, mb in found:
        img = f"A{len(row)}"
        images.append({"id": img, "url": f"https://coverartarchive.org/release-group/{mb}/front-250",
                       "title": name, "source": "coverartarchive.org"})
        row.append({"title": name, "meta": "" if y == 9999 else str(y), "image": img})
    return row or _works(ids, labels, wd, images)


def _tidy(label: str) -> str:
    """"pop music" -> "pop", "tejano music" -> "tejano"."""
    return re.sub(r"\s+music$", "", label)


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _towns(wd, labels: dict, ids: list) -> dict:
    """Place id -> the town it's in: a birthplace that's a farm, a hospital or
    a house ("Petersen House") reads as the city around it."""
    out, up = {}, {}
    for i in ids:
        ent = labels.get(i)
        if not i or not ent:
            continue
        if _claims(ent, "P1082"):  # has a population: a settlement
            out[i] = wd.label(ent)
        elif parent := (_ids(ent, "P131") or [""])[0]:
            up[i] = parent
        else:
            out[i] = wd.label(ent)
    if up:
        parents = wd.entities(list(up.values()), "labels")
        for i, p in up.items():
            out[i] = wd.label(parents.get(p)) or wd.label(labels.get(i))
    return out


def add_films(card: dict, person: dict) -> dict:
    """An actor's "Known for" row from the movie skill's person card
    (TMDB posters), when Wikidata has no works for them."""
    if card.get("row") or not person.get("known_for"):
        return card
    keep = {i["id"]: i for i in person.get("images", [])}
    row = []
    for k in person["known_for"][:4]:
        img = k.get("image")
        if img in keep and len(card["images"]) < 8:
            card["images"].append({**keep[img], "id": f"F{len(row)}"})
            img = f"F{len(row)}"
        else:
            img = None
        row.append({"title": k["title"], "meta": k.get("meta", ""), "image": img})
    card.update(row=row, row_label="Known for", row_style="tiles")
    return card


def _active(ent: dict) -> str:
    """Years active (work period, P2031/P2032): "since 2006", "1962-1970"."""
    start, end = _year(_time(ent, "P2031")), _year(_time(ent, "P2032"))
    return _span(start, end, end is None)


def _team(ent: dict, lab) -> list:
    """The team they play for now (P54 with no end), else the last one."""
    claims = [c for c in _claims(ent, "P54") if isinstance(_value(c), dict)]
    now = [c for c in claims if _qual_year(c, "P582") is None]
    pick = (now or claims)[-1:] if claims else []
    return [lab(_value(c)["id"]) for c in pick]


def _awards(ent: dict, lab) -> list:
    """The best-known award and how many more Wikidata lists: "Nobel Prize
    in Physics (1921) and 10 more"."""
    claims = [c for c in _claims(ent, "P166") if isinstance(_value(c), dict)]
    named = [(c, lab(_value(c)["id"])) for c in claims]
    named = [(c, n) for c, n in named if n]
    if not named:
        return []
    top = next(((c, n) for c, n in named if _TOP_AWARD.search(n)), named[0])
    year = _qual_year(top[0], "P585")
    text = top[1] + (f" ({year})" if year else "")
    rest = len(claims) - 1
    return [text + (f" and {rest} more" if rest else "")]


_ABBREV = re.compile(r"(?:\b[A-Z]|U\.S|Jr|Sr|Dr|Mr|Mrs|Ms|St|Mt|vs|No|Inc|Ltd)$")


def _sentences(text: str) -> list:
    out, start = [], 0
    for m in re.finditer(r"[.!?](?=\s+[A-Z\"“])", text):
        if _ABBREV.search(text[start:m.start()]):
            continue
        out.append(text[start:m.end()].strip())
        start = m.end()
    if text[start:].strip():
        out.append(text[start:].strip())
    return out


def summary(lead: str, limit: int = 260) -> str:
    """The article's own words after its first sentence (which only restates
    who they are): one or two sentences, at most `limit` characters."""
    para = (lead or "").split("\n")[0]
    para = re.sub(r"\s*\([^()]*\)", "", para)
    sents = _sentences(para)[1:]
    out = ""
    for sent in sents:
        if len(out) + len(sent) + 1 > limit:
            break
        out = f"{out} {sent}".strip()
    if not out and sents and len(sents[0]) <= limit + 80:
        out = sents[0]
    return out


_PHOTO_FILE = re.compile(r"(?i)\.jpe?g$")
_NOT_OF_THEM = re.compile(r"(?i)\b(?:map|logo|signature|poster|cover|flag|results?|chart|plaque|"
                          r"grave|tomb|memorial|statue|monument|mural|house|birthplace|museum|"
                          r"stamp|coin|banknote|sculpture|painting by|portrait of [A-Z]|home|residence|"
                          r"grades|exam|letter|document|certificate|manuscript|diploma|patent|"
                          r"newspaper|headline|postcard|ticket|advert|album|single|sleeve)")


def gallery(wk, topic: Topic, human: bool, have: str, most: int = 4) -> list:
    """Up to `most` more photos of them from their article, in article order:
    JPEGs whose caption names them (a photo of their house or their grave,
    a map or a logo is left out). Full-size thumbnails, never the original."""
    try:
        data = wk._get(f"https://{topic.lang}.wikipedia.org/api/rest_v1/page/media-list/"
                       + quote(topic.title.replace(" ", "_"), safe=""), {})
    except Exception as e:
        log.info("Profile: no gallery for %s: %s", topic.title, e)
        return []
    name = re.sub(r"\s*\(.*\)$", "", topic.title)
    words = [w for w in re.split(r"\s+", name) if w.lower() not in ("the", "of", "and", "jr.", "sr.")]
    keys = {words[-1].lower()} if human and words else {w.lower() for w in words[-2:]}
    seen = {(have or "").rsplit("/", 1)[-1].lower()}
    out = []
    for it in data.get("items", []):
        title = it.get("title", "")
        caption = (it.get("caption") or {}).get("text", "")
        if it.get("type") != "image" or not _PHOTO_FILE.search(title) or it.get("leadImage"):
            continue
        # The caption leads with them ("Ocasio-Cortez at a rally", "The
        # Beatles in 1967"), not someone else who mentions them.
        lead = " ".join(caption.lower().split()[:4])
        if not any(k in lead for k in keys) or _NOT_OF_THEM.search(caption):
            continue
        src = max(it.get("srcset") or [{}], key=lambda x: float(str(x.get("scale", "1")).rstrip("x") or 1))
        url = src.get("src", "")
        file = title.split(":", 1)[-1].replace(" ", "_").lower()
        if not url or file in seen or any(file in u.lower() for u in out):
            continue
        if "/wikipedia/commons/" in url:
            # Same host and sizes as the lead photo (upload.wikimedia.org,
            # 1280 px), which the display's image proxy is known to get.
            url = commons(title.split(":", 1)[-1], 1280)
        else:
            url = ("https:" + url if url.startswith("//") else url).split("?")[0]
            url = url.replace("//thumb.wikimedia.org/", "//upload.wikimedia.org/")
        out.append(url)
        if len(out) == most:
            break
    return out
