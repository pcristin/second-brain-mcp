"""Conservative, local inflection matching for conversation reminders only."""

import logging
import re
from functools import cache, lru_cache

# These nouns can have unrelated everyday meanings even with a single dictionary
# lemma. A longer phrase or an explicit alias can disambiguate an intended sense.
_AMBIGUOUS = frozenset(
    "брак болт вал вилка волна глаз голова горло диск замок зарядка знак игла "
    "карта кисть ключ код колонка кран лист линия лук мир молния мышь очки пакет пара перо "
    "печать письмо поле пост провод пробка ручка сеть свет слово соль ссылка стол счёт "
    "точка труба узел форма ход часы язык".split()
)
_UNSAFE_TAGS = {"Name", "Geox", "Patr", "Surn", "Orgn", "Abbr", "Apro", "Poss", "Erro"}
_WORD = re.compile(r"[а-яё]{3,48}")
_PHRASE = re.compile(r"[а-яё]+(?:\s+[а-яё]+)*")
# Only extend matches for conversational prose. Code, quotes and directions to
# ignore or transform text are poor evidence of a new conversation on a topic.
_SKIP = re.compile(
    r"""[«»„“”"'\x60/\\_#@=<>]|\w\.\w|"""
    r"\b(?:переведи\w*|перевест\w*|перевод\w*|просклоня\w*|склоня\w*|падеж\w*|"
    r"орфограф\w*|правопис\w*|слов(?:о|ом|а)|словосочетани\w*|предложени\w*|"
    r"translate|translation|spell|ignore|"
    r"не\s+(?:надо|нужно|стоит|напомина\w*|напом\w*|будем|говор\w*|упомина\w*|про|о|об)|"
    r"без\s+напоминан\w*)\b"
)


@cache
def _dictionary():
    try:
        import pymorphy3_dicts_ru
        from pymorphy3 import MorphAnalyzer
        from pymorphy3.units import DictionaryAnalyzer

        # No suffix prediction, guessed words, or most-probable reading.
        return MorphAnalyzer(
            path=pymorphy3_dicts_ru.get_path(),
            lang="ru",
            units=[DictionaryAnalyzer()],
            probability_estimator_cls=None,
        )
    except (ImportError, OSError, ValueError):
        logging.getLogger(__name__).warning("Russian dictionary unavailable, using exact topics")
        return None


def _parse(word):
    if not _WORD.fullmatch(word):
        return ()
    analyzer = _dictionary()
    return analyzer.parse(word) if analyzer else ()


def _reading(forms):
    readings = set()
    for p in forms:
        if p.tag.POS not in {"NOUN", "ADJF"} or p.tag.grammemes & _UNSAFE_TAGS:
            return None
        readings.add((p.normal_form, p.tag.POS))
    return next(iter(readings)) if len(readings) == 1 else None


def _agreeing_pairs(modifiers, nouns):
    for adj in modifiers:
        if adj.tag.POS != "ADJF":
            continue
        for noun in nouns:
            if noun.tag.POS != "NOUN":
                continue
            if adj.tag.case != noun.tag.case or adj.tag.number != noun.tag.number:
                continue
            if adj.tag.number == "sing" and adj.tag.gender != noun.tag.gender:
                continue
            yield adj, noun


def _noun_phrase(modifiers, nouns):
    """Only one adjective + noun interpretation can survive agreement on both words."""
    readings = {
        (adj.normal_form, noun.normal_form)
        for adj, noun in _agreeing_pairs(modifiers, nouns)
        if not (adj.tag.grammemes | noun.tag.grammemes) & _UNSAFE_TAGS
    }
    return next(iter(readings)) if len(readings) == 1 else None


def _literal_possible(topic, query, words, parse):
    # A single-word headword can also be a different noun in an oblique case.
    # Veto only if every occurrence has a modifier that requires a different noun.
    if not _WORD.fullmatch(topic):
        return True
    forms = parse(topic)
    nouns = {p.normal_form for p in forms if p.tag.POS == "NOUN"}
    if topic not in nouns or len(nouns) < 2:
        return True
    seen = False
    for i, word in enumerate(words):
        if word[0] != topic:
            continue
        seen = True
        if not i or not query[words[i - 1].end() : word.start()].isspace():
            return True
        modifiers = parse(words[i - 1][0])
        possible = {p.normal_form for _, p in _agreeing_pairs(modifiers, forms)}
        if not possible or topic in possible:
            return True
    return not seen


def reminder_matcher(query):
    """Keep private word caches local to one request, even for large inventories."""
    query = query.casefold()
    if len(query) > 1200 or not _WORD.search(query) or _SKIP.search(query):
        return lambda topic, literal=False: literal
    parse = lru_cache(maxsize=512)(_parse)
    words = list(re.finditer(r"[\w‐‑-]+", query))

    @lru_cache(maxsize=512)
    def reading(word):
        return _reading(parse(word))

    @lru_cache(maxsize=256)
    def phrase(words):
        return _noun_phrase(parse(words[0]), parse(words[1]))

    @lru_cache(maxsize=8)
    def windows(width):
        result = []
        for start in range(len(words) - width + 1):
            window = words[start : start + width]
            if _PHRASE.fullmatch(query[window[0].start() : window[-1].end()]):
                result.append(tuple(word[0] for word in window))
        return result

    def matches(topic, literal=False):
        topic = topic.casefold().strip()
        if literal:
            return _literal_possible(topic, query, words, parse)
        if not _PHRASE.fullmatch(topic):
            return False
        terms = tuple(topic.split())
        for window in windows(len(terms)):
            if len(terms) == 2 and phrase(terms) and phrase(terms) == phrase(window):
                return True
            for term, word in zip(terms, window):
                if term == word:
                    continue
                key = reading(term)
                if not key or key != reading(word):
                    break
                if len(terms) == 1 and (key[1] != "NOUN" or key[0] in _AMBIGUOUS):
                    break
            else:
                return True
        return False

    return matches
