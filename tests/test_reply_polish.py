#!/usr/bin/env python3
"""reply_polish (the chat quality design notes): provenance clauses,
questions asked back, Spain's words in Spanish, and the pipeline using them.
The cases are lines the house actually heard.

Run: python3 tests/test_reply_polish.py   (also works under pytest)
"""

import sys
import time
from pathlib import Path

import _isolated  # noqa: F401

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))
sys.path.insert(0, str(Path(__file__).parent))

from antigua_core import pipeline, reply_polish as rp, settings
from test_pipeline import make_backend


def test_provenance_lead_and_inner():
    cases = {
        "Based on the search results, Tricia Smith is the CEO.": "Tricia Smith is the CEO.",
        "The text says the release is November 21.": "The release is November 21.",
        "The search results mention that it's streaming now.": "It's streaming now.",
        "According to the article, it opens at nine.": "It opens at nine.",
        "The Astros won, according to the article.": "The Astros won.",
        "I couldn't find that in the search results.": "I couldn't find that.",
        "From what I found, it closes at eight.": "It closes at eight.",
    }
    for raw, want in cases.items():
        assert rp.strip_provenance(raw) == want, (raw, rp.strip_provenance(raw))
        assert rp.has_provenance(raw) or raw.startswith("From what"), raw


def test_provenance_leaves_content_alone():
    for s in ("The election results show a close race.", "The text message never came.",
              "Results vary by oven.", "The search took forever, honestly."):
        assert rp.strip_provenance(s) == s, s
        assert not rp.has_provenance(s), s
    assert rp.strip_provenance("Based on the search results,") == "Based on the search results,"


def test_echo_only_questions_asked_back():
    assert rp.is_echo("What's up?", "What's up?")
    assert rp.is_echo("You want me to roleplay as a pirate?", "Can you roleplay as a pirate?")
    assert rp.is_echo("Pineapple on pizza?", "What do you think about pineapple on pizza?")
    assert not rp.is_echo("The sky is blue.", "is the sky blue")        # an answer, not an echo
    assert not rp.is_echo("Which timer, the pasta or the rice?", "cancel the timer")
    assert not rp.is_echo("Want me to play some jazz?", "I'm bored")


def test_mexican_spanish():
    assert rp.mexican_spanish("Aquí se habla español, ¿vale?") == "Aquí se habla español, ¿va?"
    assert rp.mexican_spanish("Vale, lo prendo.") == "Va, lo prendo."
    assert rp.mexican_spanish("Eso vale la pena.") == "Eso vale la pena."      # "worth it" stays
    assert rp.mexican_spanish("¿Te apetece algo? Coge el móvil.") == "¿Se te antoja algo? Agarra el celular."
    assert rp.spain_words("Coge el coche, vale.") == ["Coge", "coche", "vale"]
    assert rp.spain_words("Agarra el carro, va.") == []


def test_polish_only_spanish_gets_spanish_rules():
    assert rp.polish("Vale.", lang="en").text == "Vale."
    assert rp.polish("Vale.", lang="es").notes == ["spain"]


def test_polish_fails_open(monkeypatch=None):
    real = rp.strip_provenance
    rp.strip_provenance = lambda s: 1 / 0
    try:
        assert rp.polish("Based on the search results, hi.").text == "Based on the search results, hi."
    finally:
        rp.strip_provenance = real


def test_polish_is_fast():
    lines = ["Based on the search results, the Astros won the game seven to two last night.",
             "Porque aquí se habla español, ¿vale? Coge el móvil y vamos."] * 500
    t0 = time.perf_counter()
    for i, s in enumerate(lines):
        rp.polish(s, lang="es" if i % 2 else "en")
    per = (time.perf_counter() - t0) / len(lines)
    assert per < 0.0002, f"{per * 1e6:.0f} µs per sentence"


def _reply(sentences, heard, language="en"):
    settings.SEARCH_ENABLED = False
    b = make_backend("", llm_sentences=sentences)
    spoken = []
    real = b.synthesize
    b.synthesize = lambda text, lang="en", **kw: spoken.append(text) or real(text)
    pipeline.init(b)
    r = pipeline.dispatch_text(heard, conversation_id=f"rp-{heard}", quiet=True, language=language)
    return r["response"], spoken


def test_pipeline_drops_an_echo_and_polishes():
    said, spoken = _reply(("Pineapple on pizza?", "Based on the search results, it's a crime."),
                          "what do you think about pineapple on pizza")
    assert said == "It's a crime.", said
    assert all("Pineapple on pizza?" not in s for s in spoken), spoken


def test_pipeline_keeps_an_echo_that_is_all_there_is():
    said, _ = _reply(("Pineapple on pizza?",), "what do you think about pineapple on pizza")
    assert said == "Pineapple on pizza?", said



def test_empty_words():
    """2026-12-08 log review: openers that say nothing, asking back twice."""
    assert rp.polish("Honestly, it's a crime.").text == "It's a crime."
    assert rp.polish("Like, I'm feeling great.").text == "I'm feeling great."
    assert rp.polish("Like the one that makes you dance.").text == "Like the one that makes you dance."
    assert rp.polish("La neta, me encanta.", lang="es").text == "Me encanta."
    for s, heard in [("¡Qué buena pregunta!", "¿Qué hago de cenar?"), ("Honestly?", "pineapple on pizza"),
                     ("That sounds like a fun idea!", "What should we do this weekend?"),
                     ("¡Oye!", "¿Qué me recomiendas?"), ("¡Qué tal, qué tal!", "¿Qué me recomiendas?"),
                     ("¡Buenas!", "¿Qué hacemos este fin de semana?")]:
        assert rp.is_empty_opener(s, heard), s
    for s, heard in [("¡Qué onda!", "¿Qué onda, cómo estás?"), ("¡Qué tal!", "¿Qué tal tu día?"),
                     ("Tacos al pastor.", "¿Qué hago de cenar?"), ("Great question, though!", "x")]:
        assert not rp.is_empty_opener(s, heard), s
    for s in ["¿Y tú?", "¿Qué tal estás tú?", "¿y tú qué tal?", "How about you?", "¿Cómo te va a ti?"]:
        assert rp.is_ask_back(s), s
    assert not rp.is_ask_back("¿Quieres la receta?")


def test_unasked_dates():
    q = "Who is the president of Mexico?"
    assert rp.strip_unasked_dates("Claudia Sheinbaum is the president of Mexico, and she's been in office "
                                  "since October 2024.", q) == "Claudia Sheinbaum is the president of Mexico."
    assert rp.strip_unasked_dates("It's Claudia Sheinbaum, who took office on October 10th.", q) \
        == "It's Claudia Sheinbaum."
    assert rp.strip_unasked_dates("Jensen Huang has been the CEO of Nvidia since November 23, 2026.",
                                  "Who is the CEO of Nvidia?") == "Jensen Huang has been the CEO of Nvidia."
    assert rp.strip_unasked_dates("He has been CEO since 1993.", "How long has he been CEO?") \
        == "He has been CEO since 1993."
    assert rp.strip_unasked_dates("The Dodgers won it in 2024.", "Who won?") == "The Dodgers won it in 2024."
    # Only on looked-up answers.
    assert rp.polish("He's been CEO since 1993.", heard="who is the CEO").text == "He's been CEO since 1993."
    assert rp.polish("He's been CEO since 1993.", heard="who is the CEO", grounded=True).text == "He's been CEO."


def test_factoid():
    for q in ["Who is the CEO of Anthropologie?", "Who won the World Series this year?",
              "What is the capital of Australia?", "How tall is Mount Everest?",
              "What's the population of Houston?"]:
        assert rp.is_factoid(q), q
    for q in ["Tell me about Cancún.", "Why is the sky blue?", "How does a heat pump work?",
              "What are some recipes for lentils?", ""]:
        assert not rp.is_factoid(q), q
    assert rp.strip_unasked_dates("The president of Mexico is Claudia Sheinbaum, who has been in office "
                                  "since October 2024.", "Who is the president of Mexico?") \
        == "The president of Mexico is Claudia Sheinbaum."


def test_pipeline_drops_empty_opener_and_second_ask_back():
    said, _ = _reply(("¡Qué buena pregunta!", "Tacos de pollo.", "¿Y tú?", "¿Qué tal estás tú?"),
                     "¿Qué hago de cenar hoy?")
    assert said == "Tacos de pollo. ¿Y tú?", said


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
