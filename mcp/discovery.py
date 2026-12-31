import re
from functools import lru_cache

from standard_knowledge import StandardsLibrary


FREE_TEXT_SCORE = 40
RELATED_STANDARD_SCORE = 74
DATUM_ALIASES = {
    "mllw": ("mean lower low water",),
    "mlw": ("mean low water",),
    "msl": ("mean sea level",),
    "mtl": ("mean tide level",),
    "dtl": ("diurnal tide level",),
    "mhw": ("mean high water",),
    "mhhw": ("mean higher high water",),
    "lat": ("lowest astronomical tide",),
    "hat": ("highest astronomical tide",),
    "navd88": ("navd 88", "north american vertical datum of 1988"),
    "ngvd29": ("ngvd 29", "national geodetic vertical datum of 1929"),
    "stnd": ("station datum",),
}
DATUM_CODES = {
    alias: code for code, aliases in DATUM_ALIASES.items() for alias in (code, *aliases)
}
DATUM_NAMES = "|".join(sorted(DATUM_CODES, key=len, reverse=True))
DATUM_QUALIFIER = re.compile(
    rf"(?:\s+(?:in|above|relative to|referenced to)\s+)?"
    rf"\s*,?\s*\(?\b(?P<name>{DATUM_NAMES})\b(?:\s+datum)?\)?\s*$",
    re.IGNORECASE,
)
TERM_EQUIVALENTS = {
    "water level": ("sea surface height", "water surface height", "water surface elevation"),
}
WATER_TEMPERATURE_TERMS = {"water temperature", "sea water temperature", "seawater temperature"}


def normalize(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def canonical_datum(value: str) -> str:
    datum = normalize(value)
    return DATUM_CODES.get(datum, datum)


def split_query(query: str) -> tuple[str, str | None]:
    query = query.strip()
    explicit = re.search(r"\s+(?:in\s+)?datum(?:\s*[:=]\s*|\s+)(.+)$", query, re.IGNORECASE)
    if explicit:
        return query[:explicit.start()].strip(), canonical_datum(explicit[1])

    # Keep underscore-separated native and CF identifiers intact.
    qualifier = DATUM_QUALIFIER.search(query)
    if qualifier and qualifier.start() > 0:
        return query[:qualifier.start()].strip(), canonical_datum(qualifier["name"])
    return query, None


def datum_matches(value: str | None, qualifier: str) -> bool:
    if not value:
        return False
    return canonical_datum(value) == qualifier


@lru_cache(maxsize=1)
def standards_library() -> StandardsLibrary:
    library = StandardsLibrary()
    library.load_cf_standards()
    library.load_knowledge()
    return library


@lru_cache(maxsize=128)
def candidate_standards(term: str) -> dict[str, int]:
    library = standards_library()
    candidates = {}
    # The package's filter supports indexing. Its 0.1.1 iterator returns a list.
    for phrase in dict.fromkeys((term, term.replace(" ", "_"))):
        for score, results in (
            (FREE_TEXT_SCORE, library.filter().search(phrase)),
            (65, library.filter().by_variable_name(phrase)),
        ):
            for index in range(len(results)):
                standard = results[index]
                names = [standard.name, *standard.aliases]
                if standard.long_name:
                    names.append(standard.long_name)
                rank = 70 if any(normalize(name) == term for name in names) else score
                candidates[standard.name] = max(rank, candidates.get(standard.name, 0))
                for alias in standard.aliases:
                    candidates[alias] = max(rank, candidates.get(alias, 0))
    return candidates


def match_score(term: str, variable: dict, candidates: dict[str, int]) -> int:
    native = normalize(variable["variable_id"])
    standard = variable["standard_name"] or ""
    standard_name = normalize(standard)
    label = normalize(variable["long_name"] or "")
    if term == native:
        return 100
    if term == standard_name:
        return 95
    if term in WATER_TEMPERATURE_TERMS and standard_name == "sea water potential temperature":
        return RELATED_STANDARD_SCORE
    if term == label:
        return 90
    names = (native, label, standard_name)
    if any(f" {term} " in f" {name} " for name in names):
        return 80
    if any(f" {alias} " in f" {name} " for alias in TERM_EQUIVALENTS.get(term, ()) for name in names):
        return 75
    return candidates.get(standard, 0)
