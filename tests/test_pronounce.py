#!/usr/bin/env python3
"""Name pronunciation: Spanish names said in Spanish (names_es), and names
learned from Wikipedia pronunciation guides (antigua_core.pronounce).

No network: Wikipedia lookups use canned lead wikitext.

Run: python3 tests/test_pronounce.py   (also works under pytest)
"""

import sys
import tempfile
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

import names_es
from antigua_core import pronounce

LEADS = {
    "Beyoncé": "{{Infobox person}}\n'''Beyoncé Giselle Knowles-Carter''' ({{IPAc-en|b|i|ˈ|ɒ|n|s|eɪ|audio=En-us-Beyonce.ogg}} {{respell|bee|ON|say}}; born 1981)",
    "Zendaya": "'''Zendaya Maree Stoermer Coleman''' ({{IPAc-en|z|ɛ|n|'|d|eɪ|.|ə|audio=Zendaya.flac}}; born 1996)",
    "Timothée Chalamet": "'''Timothée Hal Chalamet''' ({{IPAc-en|lang|ˈ|t|ɪ|m|ə|θ|i|_|ˈ|ʃ|æ|l|ə|m|eɪ}}, {{IPA|fr|timɔte ʃalame|}}; born 1995)",
    "Hayao Miyazaki": "'''Hayao Miyazaki''' ({{lang|ja|宮崎 駿}}, {{IPA|ja|mijaꜜzaki hajao|}}; born 1941)",
    "Rosalía": "'''Rosalía Vila Tobella''' ({{IPA|es|rosaˈli.a|lang}}; born 1992)",
    "Bad Bunny": "'''Benito Antonio Martínez Ocasio''' ({{IPA|es-419|beˈnito anˈtonjo maɾˈtines oˈkasjo|lang}})",
}


def test_ipac_en_conversion():
    assert pronounce.from_ipac_en("IPAc-en|b|i|ˈ|ɒ|n|s|eɪ|audio=x.ogg") == "biˈɑnsA"
    assert pronounce.from_ipac_en("IPAc-en|z|ɛ|n|'|d|eɪ|.|ə") == "zɛnˈdAə"
    assert pronounce.from_ipac_en("IPAc-en|ˈ|tʃ|uː|ə|t|ɛ|l|_|ˈ|ɛ|dʒ|i|oʊ|f|ɔːr") == "ˈʧuətɛl ˈɛʤiOfɔɹ"


def test_native_conversion():
    assert pronounce.from_native("rosaˈli.a") == "ɾosaˈlia"
    assert pronounce.from_native("mijaꜜzaki") == "miˈjazaki"


def test_from_wikitext_picks_the_right_guide():
    assert pronounce.from_wikitext("Beyoncé", LEADS["Beyoncé"]) == "biˈɑnsA"
    assert pronounce.from_wikitext("Zendaya", LEADS["Zendaya"]) == "zɛnˈdAə"
    # English guide beats French for someone who goes by the English sound
    assert pronounce.from_wikitext("Timothée Chalamet", LEADS["Timothée Chalamet"]) == "ˈtɪməθi ˈʃæləmA"
    # Japanese guides are family name first
    assert pronounce.from_wikitext("Hayao Miyazaki", LEADS["Hayao Miyazaki"]) == "hajao miˈjazaki"
    assert pronounce.from_wikitext("Rosalía", LEADS["Rosalía"]) == "ɾosaˈlia"
    # a guide for a four-word birth name doesn't fit a two-word stage name
    assert pronounce.from_wikitext("Bad Bunny", LEADS["Bad Bunny"]) is None


def test_learns_once_and_serves_say():
    calls = []

    def fetch(name):
        calls.append(name)
        return LEADS.get(name, "")

    with tempfile.TemporaryDirectory() as d:
        p = pronounce.Pronouncer(Path(d) / "p.json", fetch=fetch)
        assert p.lookup("Beyoncé") == "biˈɑnsA"
        assert p.lookup("Nobody Known") is None
        p.notice(["Beyoncé", "Nobody Known"])            # learned / recently missed: skipped
        assert calls == ["Beyoncé", "Nobody Known"]
        assert p.say_for("I love Beyoncé's new album.") == {"Beyoncé": "biˈɑnsA"}
        assert p.say_for("Nothing here.") == {}
        again = pronounce.Pronouncer(Path(d) / "p.json", fetch=fetch)   # persisted
        assert again.say_for("Beyoncé") == {"Beyoncé": "biˈɑnsA"}


def test_spanish_names_found():
    found = {sp for _, _, sp in names_es.find(
        "Jorge Ramos met Maria Gonzalez, Daniel Smith and Rosalía in San Diego with Beyoncé.")}
    assert found == {"Jorge", "Ramos", "María", "González", "Rosalía", "San Diego"}


def test_spanish_places_found():
    found = names_es.find("From San Diego to El Paso, Los Angeles and San Jose; "
                          "Albuquerque, Bogota, Cancun, Los Feliz.")
    assert [sp for _, _, sp in found] == ["San Diego", "El Paso", "Los Ángeles", "San José",
                                          "Albuquerque", "Bogotá", "Cancún", "Los Feliz"]
    # an English word after a place stays English; New Mexico isn't Spanish
    found = names_es.find("The Los Angeles Lakers flew to New Mexico.")
    assert [sp for _, _, sp in found] == ["Los Ángeles"]


def test_spanish_accents_restored():
    cases = {"Gonzalez": "González", "Rodriguez": "Rodríguez", "Gutierrez": "Gutiérrez",
             "Juarez": "Juárez", "Calderon": "Calderón", "Guzman": "Guzmán", "Leon": "León",
             "Ortiz": "Ortiz", "Torres": "Torres", "Nunez": "Núñez", "Garcia": "García",
             "Valdez": "Valdés", "Medina": "Medina"}
    for plain, accented in cases.items():
        assert names_es.spanish_spelling(plain) == accented, plain
    assert names_es.spanish_spelling("Jesus") == "Jesús"
    assert names_es.spanish_spelling("David") is None                 # shared, alone
    assert names_es.spanish_spelling("David", "Garcia") == "David"    # before a Spanish surname
    assert names_es.spanish_spelling("Colorado") is None              # English word, US state


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
