"""Spot Spanish names and places in English text so the TTS says them in Spanish.

Spanish names are said with a Spanish accent, not anglicized (user decision
2026-12-03), and Spanish place names too: San Diego, El Paso, Albuquerque,
Bogotá. Places come first: names_es_places.txt (US cities of Spanish origin,
Latin America, Spain; matched with or without accents), then any capitalized
word after San/Santa/Los/Las/El/Puerto/Ciudad/Río/Villa. Then a capitalized
word counts as a Spanish name when it
- carries ñ/á/í/ó/ú (é and ü are left out: French and German use them too),
- is a surname that is at least 75% Hispanic in the 2010 US Census
  (names_es_surnames.txt), or
- is a distinctly Spanish given name (_GIVEN), or a shared given name such
  as Maria or Daniel standing right before a Spanish surname.

Names usually arrive without accents ("Gonzalez", "Jesus"), and espeak's
Spanish stress rules need them, so spanish_spelling() puts them back:
-ez patronymics stress the second-to-last syllable (González), and names
ending in -an/-on/-in stress the last (Guzmán, Calderón, Joaquín).
"""

import re
import unicodedata
from pathlib import Path

_MARKS = set("ñáíóúÑÁÍÓÚ")

# Distinctly Spanish given names, spelled with their accents.
_GIVEN = """
Abril Adán Adrián Agustín Alejandra Alejandro Alfonso Alonso Álvaro Amparo Andrés Ángel
Antonio Araceli Armando Arturo Beatriz Benito Beto Camila Carlos Catalina Chuy Consuelo
Cristóbal Diego Dolores Dulce Eduardo Efraín Emiliano Emilio Enrique Ernesto Esperanza
Esteban Eugenio Federico Felipe Fernanda Fernando Francisco Gerardo Gilberto Gonzalo
Graciela Guadalupe Guillermo Gustavo Héctor Horacio Ignacio Inés Itzel Iván Jaime Javier
Jesús Joaquín Jorge José Josefina Juan Juana Julián Julio Leticia Lorena Lourdes Lucía
Luis Luisa Lupe Lupita Manuel Maribel Mariana Marisela Marisol Matías Mercedes Miguel
Mónica Nacho Nayeli Nicolás Octavio Pablo Paco Paloma Pancho Paola Patricio Pedro Pilar
Rafael Ramón Raúl Refugio Ricardo Rigoberto Roberto Rocío Rodrigo Rogelio Rosalía Rosario
Salvador Santiago Sebastián Sergio Socorro Sofía Tomás Toño Valentina Verónica Xiomara
Ximena Xóchitl Yadira Yesenia Yolanda Zoila
"""
# Given names English shares; Spanish only right before a Spanish surname.
_SHARED = """
Adriana Alberto Alicia Alma Ana Andrea Ángela Bárbara Benjamín Carmen Carolina Cecilia
Cristina Daniel David Elena Elisa Emilia Eva Gabriel Gabriela Gloria Irene Isabel Laura
Leonardo Lucas Marco Marcos María Mario Marta Martín Mateo Natalia Norma Óscar Patricia
Raquel Rosa Sandra Silvia Susana Teresa Víctor Victoria
"""
# Spellings the rules below would get wrong.
_EXCEPTIONS = {"Diaz": "Díaz", "Garcia": "García", "Mejia": "Mejía", "Valdez": "Valdés",
               "Cortez": "Cortés", "Ortez": "Ortés", "Cortes": "Cortés", "Valdes": "Valdés",
               "Montes": "Montes", "Lucas": "Lucas",
               # The Census drops ñ
               "Nunez": "Núñez", "Munoz": "Muñoz", "Pena": "Peña", "Ibanez": "Ibáñez",
               "Yanez": "Yáñez", "Castaneda": "Castañeda", "Ordonez": "Ordóñez",
               "Bolanos": "Bolaños", "Montano": "Montaño", "Patino": "Patiño",
               "Avina": "Aviña", "Saldana": "Saldaña"}


def _fold(word):
    return "".join(c for c in unicodedata.normalize("NFD", word)
                   if unicodedata.category(c) != "Mn").lower()


def _table(block):
    return {_fold(w): w for w in block.split()}


GIVEN = _table(_GIVEN)
SHARED = _table(_SHARED)
_path = Path(__file__).parent / "names_es_surnames.txt"
SURNAMES = {_fold(line): line.strip() for line in _path.read_text().splitlines()
            if line.strip() and not line.startswith("#")} if _path.exists() else {}

_ACUTE = {"a": "á", "e": "é", "i": "í", "o": "ó", "u": "ú"}
_VOWEL_GROUP = re.compile(r"[aeiouáéíóúü]+")


def _vowel_groups(word):
    """(start, end) of each vowel cluster, ignoring the silent u of que/qui/gue/gui."""
    low = word.lower()
    masked = re.sub(r"(?<=[qg])u(?=[eiéí])", "_", low)
    spans = []
    for m in _VOWEL_GROUP.finditer(masked):   # two strong vowels are two syllables (Le-on)
        s = m.start()
        for k in range(m.start() + 1, m.end()):
            if masked[k - 1] in "aeoáéó" and masked[k] in "aeoáéó":
                spans.append((s, k))
                s = k
        spans.append((s, m.end()))
    return spans


def _stress(word, group):
    """Put an acute accent on the strong vowel (a/e/o) of a vowel cluster."""
    s, e = group
    cluster = word[s:e]
    k = next((i for i, c in enumerate(cluster) if c.lower() in "aeo"), len(cluster) - 1)
    c = cluster[k]
    accented = _ACUTE.get(c.lower(), c)
    accented = accented.upper() if c.isupper() else accented
    return word[:s + k] + accented + word[s + k + 1:]


def accent(word):
    """Restore the written accent a plain-ASCII Spanish name drops."""
    if word in _EXCEPTIONS:
        return _EXCEPTIONS[word]
    if any(c in _MARKS for c in word) or len(word) < 4:
        return word
    groups = _vowel_groups(word)
    low = word.lower()
    if low.endswith("ez") and len(groups) >= 2:
        return _stress(word, groups[-2])           # González, Gutiérrez
    if re.search(r"[aio]n$", low) and len(groups) >= 2:
        return _stress(word, groups[-1])           # Guzmán, Calderón, Joaquín
    return word


def spanish_spelling(word, next_word=None):
    """The Spanish spelling to speak if word is a Spanish name, else None."""
    if not word[:1].isupper():
        return None
    key = _fold(word)
    if key in GIVEN:
        return word if any(c in _MARKS for c in word) else GIVEN[key]
    if any(c in _MARKS for c in word):
        return word
    if key in SURNAMES:
        return accent(word)
    if key in SHARED and next_word and spanish_spelling(next_word) and _fold(next_word) in SURNAMES:
        return SHARED[key]
    return None


def _fold_keep_length(text):
    """Accents off, one character per character, so offsets still line up."""
    return "".join(_fold(c)[:1] or c for c in text)


_places_path = Path(__file__).parent / "names_es_places.txt"
PLACES = {_fold(line.strip()): line.strip() for line in _places_path.read_text().splitlines()
          if line.strip() and not line.startswith("#")} if _places_path.exists() else {}
_PLACES_RE = re.compile(
    r"(?<![\w-])(" + "|".join(re.escape(k) for k in sorted(PLACES, key=len, reverse=True)) + r")(?![\w-])",
    re.IGNORECASE) if PLACES else None
# "San Ysidro", "Los Feliz", "Puerto Peñasco": a Spanish place word and a
# capitalized name after it, even when the place isn't on the list.
_PREFIX_RE = re.compile(r"(?<![\w-])(?:San|Santa|Santo|Los|Las|El|Puerto|Ciudad|Río|Rio|Villa)"
                        r" [A-ZÁÉÍÓÚÑ][a-záéíóúñü]+(?![\w-])")
_WORD = re.compile(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ']*")


def find(text):
    """[(start, end, spanish_spelling)] for each Spanish name or place in text."""
    out = []
    taken = []

    def free(a, b):
        return all(b <= s or a >= e for s, e in taken)

    folded = _fold_keep_length(text)
    for m in _PLACES_RE.finditer(folded) if _PLACES_RE else ():
        original = text[m.start():m.end()]
        if original[:1].isupper() and free(m.start(), m.end()):
            out.append((m.start(), m.end(), PLACES[m.group(1).lower()]))
            taken.append((m.start(), m.end()))
    for m in _PREFIX_RE.finditer(text):
        if free(m.start(), m.end()):
            out.append((m.start(), m.end(), m.group(0)))
            taken.append((m.start(), m.end()))
    words = list(_WORD.finditer(text))
    for i, m in enumerate(words):
        if not free(m.start(), m.end()):
            continue
        nxt = words[i + 1].group(0) if i + 1 < len(words) else None
        sp = spanish_spelling(m.group(0), nxt)
        if sp:
            out.append((m.start(), m.end(), sp))
    return sorted(out)
