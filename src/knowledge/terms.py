"""Normalize spoken English quantities and inflections without consulting a model."""

from functools import lru_cache
import re
from threading import local
import unicodedata

from snowballstemmer import EnglishStemmer

_FILLERS = frozenset(
    (
        "what s the a an i you do to of in on or is was would for how which does my can get "
        "it with are at me that as have and near where when why who whom whose "
        "your their our its his her we they could should been being has had did those these am much many were be "
        "please thanks hello hi hey just really actually also maybe wondering wonder wanted want asking ask "
        "tell know remind curious whether about think kind thing supposed let if there them us re ve"
    ).split()
)
_SMALL = dict(
    zip(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(),
        range(20),
    )
)
_TENS = dict(
    zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10))
)
_UNITS = {
    word: unit
    for unit, forms in {
        "mm": "millimeter millimeters millimetre millimetres mm",
        "cm": "centimeter centimeters centimetre centimetres cm",
        "m": "meter meters metre metres",
        "km": "kilometer kilometers kilometre kilometres km",
        "inches": "inch inches",
        "ft": "foot feet ft",
        "lb": "pound pounds lb lbs",
        "oz": "ounce ounces oz",
        "kg": "kilogram kilograms kilo kilos kg",
        "g": "gram grams",
        "ml": "milliliter milliliters millilitre millilitres ml",
        "l": "liter liters litre litres",
        "sec": "second seconds sec secs",
        "min": "minute minutes min mins",
        "hr": "hour hours hr hrs",
        "celsius": "celsius centigrade",
        "fahrenheit": "fahrenheit",
    }.items()
    for word in forms.split()
}
_WORD = re.compile(r"[^\W\d_][^\W_]*|\d+(?:\.\d+)?")
_HYPHEN = re.compile(r"[^\W_]+(?:[-‐‑][^\W_]+)+")
_local = local()


@lru_cache(maxsize=8192)
def stem(word):
    if not word.isascii() or not word.isalpha():
        return word
    if not hasattr(_local, "stemmer"):
        _local.stemmer = EnglishStemmer()
    return _local.stemmer.stemWord(word)


def _tokens(text):
    text = re.sub(
        r"°\s*([cf])\b",
        lambda m: " degrees " + {"c": "celsius", "f": "fahrenheit"}[m[1].lower()],
        text,
        flags=re.I,
    )
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", "-", text)
    return "".join(
        c for c in unicodedata.normalize("NFD", text.casefold()) if not unicodedata.combining(c)
    )


def _integers(tokens):
    i = 0
    while i < len(tokens):
        word = tokens[i]
        if word not in _SMALL and word not in _TENS:
            yield word
            i += 1
            continue
        total = 0
        while True:
            value = _SMALL.get(tokens[i], _TENS.get(tokens[i]))
            tens = tokens[i] in _TENS
            i += 1
            if tens and i < len(tokens) and 0 < _SMALL.get(tokens[i], 99) < 10:
                value += _SMALL[tokens[i]]
                i += 1
            if i < len(tokens) and tokens[i] == "hundred":
                value *= 100
                i += 1
            if i < len(tokens) and tokens[i] == "thousand":
                total += value * 1000
                i += 1
            else:
                total += value
                if value < 100:
                    break
            if (
                i + 1 < len(tokens)
                and tokens[i] == "and"
                and (tokens[i + 1] in _SMALL or tokens[i + 1] in _TENS)
            ):
                i += 1
            if i == len(tokens) or tokens[i] not in _SMALL and tokens[i] not in _TENS:
                break
        yield str(total)


def _quantities(tokens):
    normalized = list(_integers(tokens))
    i = 0
    while i < len(normalized):
        term = normalized[i]
        i += 1
        if (
            term.isdigit()
            and i + 1 < len(normalized)
            and normalized[i] == "point"
            and len(normalized[i + 1]) == 1
            and normalized[i + 1].isdigit()
        ):
            i += 1
            digits = []
            while i < len(normalized) and len(normalized[i]) == 1 and normalized[i].isdigit():
                digits.append(normalized[i])
                i += 1
            term += "." + "".join(digits)
        if (
            term.replace(".", "", 1).isdigit()
            and i < len(normalized)
            and normalized[i] == "in"
            and (
                i + 1 == len(normalized)
                or normalized[i + 1] in {"wide", "long", "tall", "deep", "thick", "diameter", "by"}
            )
        ):
            # Avoid treating a preposition in "two in May" as a length.
            yield term
            yield "inches"
            i += 1
        else:
            yield term


def words(text, *, joins=False):
    folded = _tokens(text)
    terms = [
        stem(_UNITS.get(word, word))
        for word in _quantities(_WORD.findall(folded))
        if word not in _FILLERS
    ]
    if joins:
        terms.extend(stem(re.sub("[-‐‑]", "", m.group())) for m in _HYPHEN.finditer(folded))
    return terms


def query_terms(query):
    return tuple(dict.fromkeys(words(query[:4096])))[:64]


def query_compounds(query, terms):
    """A written closed compound can satisfy its original adjacent query words."""
    tokens = [_UNITS.get(w, w) for w in _quantities(_WORD.findall(_tokens(query[:4096])))]
    pairs = {}
    for a, b in zip(tokens, tokens[1:]):
        if a not in _FILLERS and b not in _FILLERS and a.isalpha() and b.isalpha():
            parts = (stem(a), stem(b))
            if all(t in terms for t in parts):
                pairs[stem(a + b)] = parts
                if len(pairs) == 64:
                    break
    return pairs


def matched_terms(tokens, terms, compounds):
    matched = tokens.intersection(terms)
    for compound in compounds.keys() & tokens:
        matched.update(compounds[compound])
    return matched
