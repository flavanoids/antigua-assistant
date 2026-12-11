"""Choosing the people card's photos (photo_pick.py): no network, no model."""

import sys
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import photo_pick as pp


def test_edits_of_one_photo_share_a_stem():
    assert pp.stem("File:Ada Moreno Head cleaned.jpg") == pp.stem("Ada Moreno Head.jpg")
    assert pp.stem("Ada Moreno Official Portrait (cropped 2).jpg") == pp.stem("Ada Moreno Official Portrait.jpg")
    assert pp.stem("Ada Moreno 1921.jpg") != pp.stem("Ada Moreno 1950.jpg")


def test_dates():
    assert pp.day("2019-03-10 14:02:11") == "2019-03-10"
    assert pp.day("1921") is None
    assert pp.year("circa 1950") == 1950
    assert pp.year("Taken on 1 June") is None


def test_names_come_from_the_metadata():
    keys = pp.keys_for("Ada Moreno", True)
    assert keys == ["moreno"]
    assert pp.keys_for("The Example Four (band)", False) == ["example", "four"]
    assert pp.named("Ada Moreno at SXSW.jpg", [], keys)
    assert pp.named("Presser 020719.jpg", ["Category:Ada Moreno in 2019"], keys)
    # A tribute act tagged as them, or their statue, isn't them.
    assert not pp.named("Two fans cross the road.jpg", [], keys)
    assert not pp.named("Bronze.jpg", ["Category:Statues of Ada Moreno"], keys)


def test_only_clear_single_photos_where_they_fill_the_frame():
    good = {"photo": True, "them": True, "collage": False, "size": "most", "people": 1, "quality": 4}
    assert pp.usable({"vlm": good}, False)
    for bad in ({"photo": False}, {"collage": True}, {"them": False}, {"size": "small"},
                {"size": "half", "people": 5}, {"quality": 2}, {"people": 20}):
        assert not pp.usable({"vlm": {**good, **bad}}, False), bad
    assert pp.usable({"vlm": {**good, "people": 4}}, True)


def test_choose_skips_repeats_and_spreads_out():
    lead = {"file": "File:Ada Official Portrait.jpg", "date": "2018-11-30", "shot": "portrait", "score": 0}
    pool = [
        {"file": "File:Ada Official Portrait (square).jpg", "date": "", "shot": "portrait", "score": 90},
        {"file": "File:Ada at a rally.jpg", "date": "2018-11-30", "shot": "speaking", "score": 80},
        {"file": "File:Ada speaking 2025.jpg", "date": "2025-04-14", "shot": "speaking", "score": 30},
        {"file": "File:Ada speaking 2019.jpg", "date": "2019-03-10", "shot": "speaking", "score": 31},
        {"file": "File:Ada as a child.jpg", "date": "1995", "shot": "portrait", "score": 5},
        {"file": "File:Ada retouched copy.jpg", "date": "2001", "shot": "candid", "score": 70, "dup": True},
    ]
    got = [c["file"] for c in pp.choose(lead, pool, most=3, same=lambda a, b: bool(a.get("dup")))]
    assert "File:Ada Official Portrait (square).jpg" not in got   # an edit of the lead
    assert "File:Ada at a rally.jpg" not in got                  # the same day's shoot
    assert "File:Ada retouched copy.jpg" not in got              # the features match
    assert got[0] == "File:Ada as a child.jpg"                   # another time of their life
    assert got.index("File:Ada speaking 2025.jpg") < got.index("File:Ada speaking 2019.jpg")


def test_the_same_photo_cropped_matches_its_features():
    if pp.cv2 is None:
        return
    import numpy as np
    rng = np.random.default_rng(1)
    img = (rng.random((300, 300)) * 255).astype("uint8")
    img = pp.cv2.GaussianBlur(img, (5, 5), 0)
    other = pp.cv2.GaussianBlur((rng.random((300, 300)) * 255).astype("uint8"), (5, 5), 0)
    enc = lambda a: pp.cv2.imencode(".png", a)[1].tobytes()
    full, crop, diff = pp.features(enc(img)), pp.features(enc(img[20:280, 30:290])), pp.features(enc(other))
    assert pp.same_photo(full, crop)
    assert not pp.same_photo(full, diff)


def test_kept_choices_come_back():
    assert pp.cached("Q1") is None
    pp._save("Q1", ["Ada Moreno.jpg"])
    assert pp.cached("Q1") == ["Ada Moreno.jpg"]
    assert pp.wait("Q1", 0.1) == ["Ada Moreno.jpg"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok")
