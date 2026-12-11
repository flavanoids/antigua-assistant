"""Better photos for the people card: popular, varied, and really of them.

A person's article holds only a few photos, and the ones it has are often
crops of the same portrait. This looks wider and chooses:

  1. Pool: their Wikidata portraits (P18), the lead photo of their article
     in the big Wikipedias, Commons files tagged as depicting them (P180),
     and their article's photos whose caption leads with their name.
  2. Popularity: how many wiki pages use each file (Commons globalusage).
  3. Identity comes from the metadata, never the model: a "depicts" file
     must also carry their name in its filename or in one of its
     categories ("Albert Einstein in 1921"), because depicts tags are noisy
     (a tribute band tagged as the Beatles).
  4. The local vision model (the chat model, when it has vision) looks at
     a small thumbnail of each of the best: is it a real photograph, a
     collage, how much of the frame they fill, what kind of shot. It can't
     tell who is in a picture, so it never decides that.
  5. Variety: the same photo cropped or retouched is caught by matching
     its features (ORB, OpenCV), the same day counts as one shoot, and
     the rest favour other years and other kinds of shot.

Slow (15-30 s: small thumbnails, one at a time, and a second of GPU each),
so it runs in the background when someone is asked about, and what it
chose is kept per Wikidata id. Until then the card uses its article
photos as before.
"""

import base64
import json
import logging
import re
import threading
import time
from pathlib import Path

import requests

from . import settings

log = logging.getLogger("antigua_core")

try:  # optional: without OpenCV only the filename and the date catch repeats
    import cv2
    import numpy as np
except ImportError:  # pragma: no cover - depends on the host
    cv2 = None
    np = None

_COMMONS = "https://commons.wikimedia.org/w/api.php"
_WIKIS = ("en", "es", "de", "fr", "it", "pt", "ja", "ru")
_JUDGE = 14          # thumbnails the model looks at
_MOST = 4            # photos chosen besides the lead
_KEEP_FOR = 30 * 86400
_RETRY_AFTER = 600
_GAP = 0.3           # between thumbnail downloads (Wikimedia etiquette)

# Not of them, whatever the tags say.
_NOT = re.compile(r"(?i)\b(?:wax|dumm|street ?art|graffiti|mural|statue|sculpture|cosplay|"
                  r"lookalike|tribute|impersonat|map|logo|signature|poster|album cover|sleeve|"
                  r"stamp|coin|banknote|grave|tomb|memorial|monument|plaque|birthplace|"
                  r"document|certificate|newspaper|ticket|advert)")
_BAD_CAT = re.compile(r"(?i)album|statue|graffiti|signature|tribute|street ?art|cover|memorial|"
                      r"wax|mural|places|buildings|monument|stamp|works by|films|songs")
_EDIT_WORDS = re.compile(r"(?i)\((?:cropped|crop|square|enhanced|restored|retouched)[^)]*\)|"
                         r"\b(?:cleaned|restoration|restored|retouched|cropped|crop|square|"
                         r"enhanced|colou?r(?:ized)?\d*|version\d*|\d{1,2})\b|\.jpe?g$")
_YEAR_CAT = re.compile(r" in (1[89]\d\d|20\d\d)\b")

_lock = threading.Lock()
_running: dict[str, threading.Event] = {}
_failed: dict[str, float] = {}


# -- choosing (pure, tested) ------------------------------------------------

def stem(file: str) -> str:
    """'Albert Einstein Head cleaned.jpg' and '… Head.jpg' are one photo."""
    f = file.split(":", 1)[-1]
    f = _EDIT_WORDS.sub(" ", f)
    return " ".join(re.sub(r"[\s_,.\-]+", " ", f).lower().split())


def day(date: str) -> str | None:
    m = re.match(r"\d{4}-\d\d-\d\d", date or "")
    return m.group(0) if m else None


def year(date: str) -> int | None:
    m = re.search(r"\b(1[89]\d\d|20\d\d)\b", date or "")
    return int(m.group(1)) if m else None


def keys_for(name: str, human: bool) -> list[str]:
    """What a filename or category must contain to be about them: a
    person's surname, a group's last word ("beatles")."""
    name = re.sub(r"\s*\(.*\)$", "", name)
    words = [w.lower() for w in re.split(r"[\s,]+", name)
             if w and w.lower() not in ("the", "of", "and", "jr.", "sr.", "jr", "sr")]
    if not words:
        return []
    return [words[-1]] if human else words[-2:]


def named(file: str, cats: list, keys: list) -> bool:
    low = file.lower()
    if any(k in low for k in keys):
        return True
    return any(any(k in c.lower() for k in keys) and not _BAD_CAT.search(c) for c in cats)


def usable(c: dict, group: bool) -> bool:
    """The model's view of one candidate: a real, single photo where they
    fill the frame (half of it, with few people, will do)."""
    v = c.get("vlm") or {}
    if not v.get("photo") or v.get("collage") or not v.get("them"):
        return False
    if v.get("size") == "small" or (v.get("size") == "half" and int(v.get("people") or 1) > 3):
        return False
    if int(v.get("quality") or 3) < 3:
        return False
    return int(v.get("people") or 1) <= (8 if group else 6)


def choose(lead: dict, pool: list, most: int = _MOST, same=None) -> list:
    """Greedy: the most used photo that isn't a repeat of one already
    chosen, favouring other years and other kinds of shot. `lead` and each
    pool item: {file, score, date, shot, quality, size, feats?}. `same(a, b)`
    says two chosen items are the same photo (feature match)."""
    picked = [lead]
    pool = list(pool)

    def worth(c):
        if stem(c["file"]) in {stem(p["file"]) for p in picked}:
            return None  # an edit of the same photo
        d = day(c.get("date", ""))
        if d and d in {day(p.get("date", "")) for p in picked}:
            return None  # the same shoot
        s = c["score"] + 2 * c.get("quality", 3) + (8 if c.get("size") == "most" else 0)
        if c.get("shot") and c["shot"] in {p.get("shot") for p in picked}:
            s *= 0.5
        y, ys = year(c.get("date", "")), [x for p in picked if (x := year(p.get("date", "")))]
        if y and ys:
            s += 2 * min(min(abs(y - x) for x in ys), 25)  # across their life
        return s

    while pool and len(picked) < most + 1:
        scored = [(w, c) for c in pool if (w := worth(c)) is not None]
        if not scored:
            break
        _, best = max(scored, key=lambda wc: wc[0])
        pool.remove(best)
        if same and any(same(best, p) for p in picked):
            continue
        picked.append(best)
    return picked[1:]


# -- the near-duplicate check -------------------------------------------------

def features(raw: bytes):
    if cv2 is None:
        return None
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    return cv2.ORB_create(1000).detectAndCompute(img, None)


def same_photo(a, b) -> bool:
    """Feature match with a geometry check: the same photo cropped, scaled
    or retouched agrees on hundreds of points, two photos on a few dozen."""
    if cv2 is None or not a or not b or a[1] is None or b[1] is None:
        return False
    (ka, da), (kb, db) = a, b
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(da, db, k=2)
    good = [m for m, n in (p for p in pairs if len(p) == 2) if m.distance < 0.75 * n.distance]
    if len(good) < 20:
        return False
    _, mask = cv2.estimateAffinePartial2D(
        np.float32([ka[g.queryIdx].pt for g in good]), np.float32([kb[g.trainIdx].pt for g in good]),
        method=cv2.RANSAC, ransacReprojThreshold=4)
    return mask is not None and int(mask.sum()) >= 60


# -- fetching -------------------------------------------------------------------

def _pool(wk, ent: dict, title: str, lang: str) -> dict:
    """{'File:…': {'src': p18|lead|depicts|article}}"""
    files: dict = {}
    for c in ent.get("claims", {}).get("P18", []):
        v = (c.get("mainsnak", {}).get("datavalue") or {}).get("value")
        if isinstance(v, str):
            files["File:" + v.replace("_", " ")] = "p18"
    links = ent.get("sitelinks") or {}
    for w in _WIKIS:
        t = (links.get(f"{w}wiki") or {}).get("title")
        if not t:
            continue
        try:
            d = wk._get(f"https://{w}.wikipedia.org/w/api.php",
                        {"action": "query", "titles": t, "prop": "pageimages", "piprop": "name",
                         "format": "json"})
        except Exception:
            continue
        for pg in (d.get("query") or {}).get("pages", {}).values():
            if pg.get("pageimage"):
                files.setdefault("File:" + pg["pageimage"].replace("_", " "), "lead")
    try:
        d = wk._get(_COMMONS, {"action": "query", "list": "search", "srnamespace": 6, "srlimit": 150,
                               "srsearch": f"haswbstatement:P180={ent['id']} filetype:bitmap",
                               "format": "json"})
        for m in (d.get("query") or {}).get("search", []):
            files.setdefault(m["title"], "depicts")
    except Exception as e:
        log.info("Photos: no depicts search for %s: %s", title, e)
    return files


def _article(wk, title: str, lang: str, keys: list) -> dict:
    from urllib.parse import quote
    try:
        d = wk._get(f"https://{lang}.wikipedia.org/api/rest_v1/page/media-list/"
                    + quote(title.replace(" ", "_"), safe=""), {})
    except Exception:
        return {}
    out = {}
    for it in d.get("items", []):
        lead = " ".join(((it.get("caption") or {}).get("text") or "").lower().split()[:4])
        if it.get("type") == "image" and it.get("title") and any(k in lead for k in keys):
            out[it["title"].replace("_", " ")] = "article"
    return out


def _details(wk, files: dict) -> dict:
    """Size, a 330 px thumbnail, the date taken, categories and how many
    wikis use each JPEG."""
    names = [f for f in files if re.search(r"(?i)\.jpe?g$", f)]
    out: dict = {}
    for i in range(0, len(names), 50):
        params = {"action": "query", "titles": "|".join(names[i:i + 50]), "format": "json",
                  "prop": "imageinfo|globalusage|categories", "iiprop": "size|url|extmetadata",
                  "iiextmetadatafilter": "DateTimeOriginal", "iiurlwidth": 330, "guprop": "",
                  "gunamespace": 0, "gulimit": "max", "cllimit": "max", "clshow": "!hidden"}
        for _ in range(6):  # globalusage pages through its results
            d = wk._get(_COMMONS, params)
            for pg in (d.get("query") or {}).get("pages", {}).values():
                o = out.setdefault(pg.get("title", ""), {"src": files.get(pg.get("title"), "depicts"),
                                                         "wikis": set(), "cats": []})
                ii = (pg.get("imageinfo") or [{}])[0]
                if ii:
                    meta = ii.get("extmetadata") if isinstance(ii.get("extmetadata"), dict) else {}
                    taken = re.sub(r"<[^>]+>", "", (meta.get("DateTimeOriginal") or {}).get("value", ""))
                    o.update(w=ii.get("width") or 0, h=ii.get("height") or 0,
                             thumb=ii.get("thumburl"), date=taken[:40])
                o["wikis"] |= {g["wiki"] for g in pg.get("globalusage", [])}
                o["cats"] += [c["title"] for c in pg.get("categories", [])]
            if "continue" not in d:
                break
            params = {**params, **d["continue"]}
    for o in out.values():
        o["wikis"] = len(o["wikis"])
    return out


def _thumb(wk, url: str) -> bytes | None:
    for wait in (0, 2):
        time.sleep(_GAP + wait)
        try:
            r = wk._session.get(url, timeout=15)
        except requests.RequestException:
            return None
        if r.status_code == 429:
            continue
        return r.content if r.ok else None
    return None


def _can_see(model: str) -> bool:
    try:
        caps = requests.post(f"{settings.CHAT_OLLAMA}/api/show", json={"model": model},
                             timeout=5).json().get("capabilities") or []
    except Exception:
        return False
    return "vision" in caps


def _look(model: str, raw: bytes, name: str, group: bool) -> dict:
    who = "the band members are" if group else f"{name} is"
    prompt = (f"This picture is supposed to show {name}. Answer with JSON only: "
              '{"photo": true if it is a real photograph (not a painting, drawing, document, statue, '
              'wax figure, mural, poster or screenshot), '
              f'"them": true if {who} clearly the main subject, '
              '"collage": true if several separate photos are combined into one image, '
              f'"size": how much of the picture {"the band" if group else "this person"} fills: '
              '"most", "half" or "small", '
              '"people": number of people visible, '
              '"shot": one of "portrait", "performing", "speaking", "candid", "with others", "crowd", '
              '"quality": 1-5 for sharpness and lighting}')
    try:
        r = requests.post(f"{settings.CHAT_OLLAMA}/api/chat", timeout=60, json={
            "model": model, "stream": False, "think": False, "format": "json",
            "options": {"temperature": 0, "num_predict": 160},
            "messages": [{"role": "user", "content": prompt,
                          "images": [base64.b64encode(raw).decode()]}]})
        out = json.loads(r.json()["message"]["content"])
        return out if isinstance(out, dict) else {}
    except Exception as e:
        log.info("Photos: the model couldn't look at one: %s", e)
        return {}


def pick(wk, qid: str, lang: str = "en") -> list:
    """Up to four more photos of the person or group `qid`, as Commons
    filenames (without "File:"), best first; [] when they aren't one."""
    ent = (wk._get("https://www.wikidata.org/w/api.php",
                   {"action": "wbgetentities", "ids": qid, "props": "claims|sitelinks|labels",
                    "languages": "en", "format": "json"}).get("entities") or {}).get(qid) or {}
    claims = ent.get("claims") or {}
    kinds = {(c.get("mainsnak", {}).get("datavalue") or {}).get("value", {}).get("id")
             for c in claims.get("P31", [])}
    human, group = "Q5" in kinds, bool(claims.get("P527"))
    if not human and not group:
        return []
    title = (ent.get("sitelinks", {}).get(f"{lang}wiki") or ent.get("sitelinks", {}).get("enwiki") or {}).get("title", "")
    name = ((ent.get("labels") or {}).get("en") or {}).get("value") or title
    keys = keys_for(name, human)
    if not keys:
        return []
    files = _pool(wk, ent, title, lang)
    if title:
        for f, src in _article(wk, title, lang if f"{lang}wiki" in ent.get("sitelinks", {}) else "en",
                               keys).items():
            files.setdefault(f, src)
    info = _details(wk, files)
    p18 = [f for f, s in files.items() if s == "p18"]
    lead_file = p18[0] if p18 else None

    cands = []
    for f, o in info.items():
        if f == lead_file or not o.get("thumb") or o.get("w", 0) < 800 or o.get("h", 0) < 600:
            continue
        if _NOT.search(f.split(":", 1)[-1]):
            continue
        if o["src"] == "depicts" and not named(f, o["cats"], keys):
            continue
        date = o.get("date") or ""
        if not year(date):
            ys = [m.group(1) for c in o["cats"] if any(k in c.lower() for k in keys)
                  and (m := _YEAR_CAT.search(c))]
            date = ys[0] if ys else date
        cands.append({"file": f, "thumb": o["thumb"], "date": date,
                      "score": o["wikis"] + (15 if o["src"] != "depicts" else 0)})
    cands.sort(key=lambda c: -c["score"])
    cands = cands[:_JUDGE]

    model = settings.CHAT_MODEL
    see = bool(model) and _can_see(model)
    judged = []
    for c in cands:
        raw = _thumb(wk, c["thumb"])
        if not raw:
            continue
        c["feats"] = features(raw)
        if see:
            c["vlm"] = _look(model, raw, name, group and not human)
            if not usable(c, group and not human):
                continue
            v = c["vlm"]
            c.update(shot=v.get("shot"), quality=int(v.get("quality") or 3), size=v.get("size"))
        judged.append(c)

    lead = {"file": lead_file or "", "date": "", "shot": "portrait", "score": 0}
    if lead_file and info.get(lead_file, {}).get("thumb"):
        lead["date"] = info[lead_file].get("date") or ""
        raw = _thumb(wk, info[lead_file]["thumb"])
        lead["feats"] = features(raw) if raw else None
    chosen = choose(lead, judged, same=lambda a, b: same_photo(a.get("feats"), b.get("feats")))
    log.info("Photos: %s -> %s (from %d, %d looked at%s)", name,
             [c["file"][5:60] for c in chosen], len(info), len(cands), "" if see else ", no vision")
    return [c["file"].split(":", 1)[-1] for c in chosen]


# -- the cache and the background job -----------------------------------------

def _path() -> Path:
    return Path(settings.DATA_DIR) / "profile_photos.json"


def _load() -> dict:
    try:
        return json.loads(_path().read_text())
    except (OSError, ValueError):
        return {}


def cached(qid: str) -> list | None:
    """The chosen filenames for `qid`, or None if not chosen yet."""
    hit = _load().get(qid)
    if hit and time.time() - hit.get("at", 0) < _KEEP_FOR:
        return hit.get("files") or []
    return None


def _save(qid: str, files: list) -> None:
    with _lock:
        data = _load()
        now = time.time()
        data = {k: v for k, v in data.items() if now - v.get("at", 0) < _KEEP_FOR}
        data[qid] = {"at": now, "files": files}
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        tmp.replace(p)


def start(wk, qid: str, lang: str = "en", delay: float = 0.0) -> None:
    """Choose `qid`'s photos in the background, unless they're kept, being
    chosen, or failed a moment ago."""
    if not qid or cached(qid) is not None:
        return
    with _lock:
        if qid in _running or time.time() - _failed.get(qid, 0) < _RETRY_AFTER:
            return
        done = _running[qid] = threading.Event()

    def run():
        try:
            if delay:
                time.sleep(delay)
            _save(qid, pick(wk, qid, lang))
        except Exception as e:
            log.warning("Photos: choosing for %s failed: %s", qid, e)
            with _lock:
                _failed[qid] = time.time()
        finally:
            done.set()
            with _lock:
                _running.pop(qid, None)

    threading.Thread(target=run, daemon=True, name=f"photos-{qid}").start()


def wait(qid: str, timeout: float) -> list | None:
    """The chosen filenames, waiting up to `timeout` for a running job."""
    with _lock:
        ev = _running.get(qid)
    if ev is not None:
        ev.wait(timeout)
    return cached(qid)
