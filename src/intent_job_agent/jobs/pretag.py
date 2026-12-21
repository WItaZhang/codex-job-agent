"""Pre-tags: what code can read from a posting's structured fields and explicit role titles, without a model. Pure.

`confident` lists the dimensions read unambiguously; only those may hold a job back before tagging.
Everything else is a suggestion for ranking and a starting point for the tagger.
"""

import re
from dataclasses import dataclass

from ..domain import InvariantError, Job, Vocabulary, parse_ref

_US_STATES = {
    "al": "alabama", "ak": "alaska", "az": "arizona", "ar": "arkansas", "ca": "california", "co": "colorado",
    "ct": "connecticut", "de": "delaware", "dc": "district of columbia", "fl": "florida", "ga": "georgia",
    "hi": "hawaii", "id": "idaho", "il": "illinois", "in": "indiana", "ia": "iowa", "ks": "kansas",
    "ky": "kentucky", "la": "louisiana", "me": "maine", "md": "maryland", "ma": "massachusetts",
    "mi": "michigan", "mn": "minnesota", "ms": "mississippi", "mo": "missouri", "mt": "montana",
    "ne": "nebraska", "nv": "nevada", "nh": "new hampshire", "nj": "new jersey", "nm": "new mexico",
    "ny": "new york", "nc": "north carolina", "nd": "north dakota", "oh": "ohio", "ok": "oklahoma",
    "or": "oregon", "pa": "pennsylvania", "ri": "rhode island", "sc": "south carolina", "sd": "south dakota",
    "tn": "tennessee", "tx": "texas", "ut": "utah", "vt": "vermont", "va": "virginia", "wa": "washington",
    "wv": "west virginia", "wi": "wisconsin", "wy": "wyoming",
}  # fmt: skip
_CA_PROVINCES = {
    "ab": "alberta", "bc": "british columbia", "mb": "manitoba", "nb": "new brunswick",
    "nl": "newfoundland and labrador", "ns": "nova scotia", "nt": "northwest territories", "nu": "nunavut",
    "on": "ontario", "pe": "prince edward island", "qc": "quebec", "sk": "saskatchewan", "yt": "yukon",
}  # fmt: skip
# The states or provinces a place may name besides its city (only the US and Canada): code -> name.
_REGION_CODES = {"us": _US_STATES, "canada": _CA_PROVINCES}
# A state named like a country: that state only where the place also names the US.
_REGIONS_NAMED_LIKE_A_COUNTRY = {"georgia"}
# Well-known cities named like a state or province: read as the city only beside that state or province.
_NAMED_LIKE_REGION = {
    ("us", "new york", "new york"),
    ("us", "district of columbia", "washington"),
    ("canada", "quebec", "quebec"),
}
_COUNTRIES = {
    "us": "us", "usa": "us", "u.s.": "us", "u.s.a.": "us", "united states": "us",
    "united states of america": "us", "america": "us",
    "canada": "canada", "uk": "uk", "united kingdom": "uk", "england": "uk", "great britain": "uk",
    "scotland": "uk", "wales": "uk", "northern ireland": "uk",
    "india": "india", "china": "china", "germany": "germany", "france": "france", "ireland": "ireland",
    "netherlands": "netherlands", "the netherlands": "netherlands", "spain": "spain", "poland": "poland",
    "singapore": "singapore", "japan": "japan", "australia": "australia", "israel": "israel", "mexico": "mexico",
    "brazil": "brazil", "switzerland": "switzerland", "sweden": "sweden", "denmark": "denmark", "norway": "norway",
    "finland": "finland", "belgium": "belgium", "austria": "austria", "italy": "italy", "portugal": "portugal",
    "czech republic": "czechia", "czechia": "czechia", "romania": "romania", "hungary": "hungary",
    "greece": "greece", "turkey": "turkey", "türkiye": "turkey", "ukraine": "ukraine", "bulgaria": "bulgaria",
    "serbia": "serbia", "croatia": "croatia", "estonia": "estonia", "latvia": "latvia", "lithuania": "lithuania",
    "slovakia": "slovakia", "slovenia": "slovenia", "luxembourg": "luxembourg",
    "united arab emirates": "uae", "uae": "uae", "saudi arabia": "saudi_arabia", "egypt": "egypt",
    "south africa": "south_africa", "nigeria": "nigeria", "kenya": "kenya", "pakistan": "pakistan",
    "south korea": "south_korea", "korea": "south_korea", "republic of korea": "south_korea",
    "taiwan": "taiwan", "hong kong": "hong_kong", "vietnam": "vietnam", "viet nam": "vietnam",
    "thailand": "thailand", "malaysia": "malaysia", "indonesia": "indonesia", "philippines": "philippines",
    "new zealand": "new_zealand", "argentina": "argentina", "chile": "chile", "colombia": "colombia",
    "peru": "peru", "costa rica": "costa_rica",
}  # fmt: skip
# Work mode phrases; their words may be joined by spaces or hyphens ("Work-From-Home", "On-site").
_REMOTE = ("remote", "remote first", "work from home", "wfh", "anywhere")
_ONSITE = ("onsite", "on site", "in office")
# Every word a work mode is read from is no place, so it is taken out before the place is read.
_MODE_WORDS = re.compile(
    r"(?<!\w)(?:"
    + "|".join(p.replace(" ", r"[\s-]+") for p in sorted(("hybrid", *_REMOTE, *_ONSITE), key=len, reverse=True))
    + r")(?!\w)",
    re.I,
)
# Made regular before anything is read: every dash is "-", "D.C." is "DC", any run of white space is one space.
_DASHES = re.compile(r"[\u2010-\u2015\u2212\ufe58\ufe63\uff0d]")
_DOTTED = re.compile(r"\b[A-Za-z](?:\.[A-Za-z])+\b\.?")
# A dash with a space on either side parts a region from a city; one inside a word ("Winston-Salem") does not.
_DASH = re.compile(r"\s*(?:(?<=\s)-|-(?=\s))\s*")
# Words that name no place: a city position holding any of them, as a whole word, is not read as a city. Words
# outside this list that name no place may still be read as a city.
_NOT_PLACE_WORDS = {
    "virtual", "nationwide", "distributed", "flexible", "telecommute", "telecommuting", "telework", "teleworking",
    "home", "office", "work", "working", "field", "travel", "traveling", "travelling", "global", "worldwide",
    "international", "various", "multiple", "location", "locations", "all", "any", "other", "tbd", "headquarters",
    "hq", "corporate", "based", "eligible", "friendly", "optional", "first",
}  # fmt: skip
# Between places; " - " is not one: it joins a region and a city.
_SEPARATOR = re.compile(r";|\||\bor\b|/")
_PARENTHESES = re.compile(r"\([^)]*\)")
_WORK_MODE_FIELD = {
    "remote": "remote", "hybrid": "hybrid", "onsite": "onsite", "on-site": "onsite", "on site": "onsite",
}  # fmt: skip
_EMPLOYMENT = {
    "full-time": "full_time", "fulltime": "full_time", "full time": "full_time",
    "contract": "contract", "contractor": "contract", "temporary": "contract",
    "intern": "internship", "internship": "internship", "part-time": "part_time", "parttime": "part_time",
}  # fmt: skip
_SENIORITY = [
    (re.compile(r"\b(senior|sr\.?|staff|principal)\b"), "senior"),
    (re.compile(r"\b(junior|jr\.?)\b"), "junior"),
    (re.compile(r"\b(new grad|new graduate|entry[- ]level|early career)\b"), "new_grad"),
]
# These phrases describe the domain, colleagues, a method, or a job family shared across levels.
_NON_LEVEL_PHRASES = re.compile(
    r"\b(?:senior[- ](?:living|stakeholders?)|principal components? analysis|members? of technical staff)\b"
)
_LEADERSHIP_TITLE = re.compile(
    r"^(?:head of\s+\w|(?:vp|vice president)(?:\s*,\s*|\s+of\s+)\w)"
    r"|(?:^|\bengineering\s+)technical leader\s*(?:$|[,(/:|–—-])"
)
_SALESFORCE = re.compile(r"salesforce(?:\.com)?(?:,?\s+inc\.?)?", re.I)
_MTS_GRADE = re.compile(r"\b[a-z]*mts\b")
_SALESFORCE_SENIOR_GRADES = {"smts", "lmts", "pmts"}
_INTERNAL_TITLE = re.compile(
    r"^[ \t*]*(?:[\w .&'-]+['’]s )?internal job title\b[ \t:*]*\n?[ \t*]*([^\n*]+)", re.I | re.M
)
_AS_SENIOR_ASSOCIATE = re.compile(
    r"(?:^|[.!?]\s+|\n)[ \t]*as an? (?:sr\.?|senior) associate"
    r"(?: (?:in|on|within) [\w &'-]+)?,\s*you\b",
    re.I,
)
_LOWER_LEVEL = r"(?:junior|jr\.?|mid(?:[- ]level)?|entry[- ]level)"
_LEVEL_SEPARATOR = r"\s*(?:through|to|and|or|[/–—-])\s*"
_LEVEL_RANGE = re.compile(
    rf"\b(?:{_LOWER_LEVEL}{_LEVEL_SEPARATOR}(?:sr|senior)|(?:sr\.?|senior){_LEVEL_SEPARATOR}{_LOWER_LEVEL})\b"
    r"|(?:^|[(,:/–—-]\s*)all levels\b",
    re.I,
)
# No stated level: "Manager" means senior, except in PM titles where it names the role.
_PM_TITLE = re.compile(r"\b(product marketing|product|program|project) manager\b")
_MANAGER = re.compile(r"\bmanager\b")
_INTERN = re.compile(r"\b(intern|internship|co-op)\b")
_TITLE_DIMENSIONS = ("role", "specialty", "domain", "tech_stack")

# Visa and status limits stated in the posting text. Each sentence is read on its own,
# after lower-casing and writing "U.S." as "us".
_REFUSING = (
    r"(?:will not|won't|wont|would not|cannot|can not|can't|unable to|not able to|does not|do not|doesn't|don't|"
    r"is not|are not|isn't|aren't|not currently|currently not|no longer|not eligible for|ineligible for|"
    r"not in a position to)"
)
_US = r"(?:us|united states|american)"
_CLEARANCE_LEVEL = r"(?:top secret|secret|ts ?/ ?sci|ts-sci|ts|q|l)"
_US_CLEARANCE = (
    rf"(?:{_CLEARANCE_LEVEL}(?:[ -]level)?(?: security)? clearance|ts ?/ ?sci"
    rf"|(?:{_US}|dod|doe|federal|national)(?: government)?(?: issued)? security clearance)"
)
_NOT_NEEDED = r"(?! (?:is )?(?:required|needed|necessary))"
# Each kind of limit and the sentences that state it.
_LIMITS = {
    "refusal": re.compile(
        rf"\b{_REFUSING}\b[^.]{{0,100}}?\bsponsor(?:s|ed|ing|ship)?\b"
        rf"|\bno\b(?: [\w-]+){{0,4}} sponsorship\b{_NOT_NEEDED}"
        rf"|\bsponsorships?\b(?: [\w-]+){{0,3}}(?: is| are| will be|:) (?:not|unavailable|none|no)\b{_NOT_NEEDED}"
        r"|\bsponsorship\b[^.]{0,80}\b(?:will not|cannot|won't|can't) be considered\b"
        r"|^(?=.*\b(?:must|required|requires)\b)(?=.*\bauthori[sz](?:ed|ation) to work\b)"
        r"(?=.*\b(?:now and in the future|now and at any time in the future|indefinitely)\b)"
        r"|\b(?:must|required|requires|only|need to|needs to|eligible|authori[sz]ed|authori[sz]ation)\b[^.]{0,120}"
        r"\bwithout\b[^.]{0,60}\bsponsorship\b"
    ),
    "citizenship": re.compile(
        r"\b(?:must|shall|required to|need to|needs to|mandates? that\b[^.]{0,60}?|requires? [^.]{0,40}? to) "
        rf"(?:be|hold|have|possess|maintain|qualify as) (?:an? |\(\w+\) |active |current )*{_US} "
        r"(?:citizen|citizenship|national|person)s?\b"
        rf"|\b{_US} (?:citizenship|citizens?|persons?)(?: status)?,? (?:is |are |as )?"
        r"(?:required|mandatory|essential|only)\b(?!:? (?:no|n/a|none)\b)"
        r"|\b(?:position|role|job|opportunity|candidates?|applicants?|work|employment|eligibility)\b[^.]{0,40}"
        rf"\b(?:requires?|required|requirements? includes?)\b[^.]{{0,30}}\b{_US} citizenship\b"
        rf"|\b(?:only|restricted to)\b[^.]{{0,40}}\b{_US} (?:citizens|persons)\b"
        r"|\b(?:green card|permanent resident)s?(?: holders?)? only\b"
    ),
    "clearance": re.compile(
        rf"{_US_CLEARANCE}(?: \w+){{0,3}} (?:is |are )?(?:required|mandatory)\b"
        r"|\b(?:requires?|required|must (?:have|hold|possess|maintain|obtain|currently hold|be able to obtain|"
        rf"be eligible to obtain))\b[^.]{{0,40}}{_US_CLEARANCE}"
        rf"|\bclearance(?: requirement| required| level)?: (?:active |current )?{_CLEARANCE_LEVEL}\b"
    ),
}
# a hedged or conditional sentence states no limit.
_HEDGED = re.compile(
    r"\b(?:may|might|could|prefer|preferred|preference|plus|nice to have|desired|desirable|beneficial|ideally|bonus|"
    r"advantage|optional|not necessary|not required|some|certain|most|many|every|except|unless|exception|priority|"
    r"guaranteed?|if (?:required|needed|applicable)|where (?:required|applicable)|as needed|"
    r"remote (?:roles|positions|jobs))\b"
    r"|\bas required[.;]?$|:\s*(?:no|n/a|none)?\.?$"
)
_IF = re.compile(r"\bif\b")
# "sponsor" in another sense, unless the sentence is about visas.
_OTHER_SPONSORING = re.compile(
    r"\b(?:clearances?|export|licen[cs]es?|benefits?|401 ?k|insurance|health|retirement|event|tuition)\b"
)
_IMMIGRATION = re.compile(
    r"\b(?:visas?|immigration|h-?1-?b|work authori[sz]ation|work permit|green card|non-?immigrant)\b"
)
# citizenship beside other statuses, or as the condition of a clearance or an export license.
_CITIZENSHIP_LOOSENED = re.compile(
    r"\b(?:authori[sz]ed to work|eligible to work|work authori[sz]ation|employment authori[sz]ation|visas?|ead|"
    r"h-?1-?b|opt|tn)\b"
    r"|\bexport licen[cs]e|\bclearances? requires?\b|\bto be considered for an? [^.]{0,30}clearance"
)
# anywhere in the text, an export authorization that opens the job to other applicants.
_EXPORT_AUTHORIZATION = re.compile(
    r"\bobtain (?:the |any )?(?:required |necessary )?(?:export )?(?:control )?(?:authori[sz]ations?|licen[cs]es?)\b"
)
# a sentence that offers or accepts sponsorship, with no negation and no clearance in it.
_OFFERS = re.compile(
    r"\bwe (?:do |will |can |are able to |are happy to |are willing to |are open to )?"
    r"(?:provide |offer |consider |support )?(?:visa |h-?1-?b |immigration )*sponsor(?:s|ship)?\b"
    r"|\bsponsorship (?:is |will be |may be )?(?:available|provided|offered|supported|considered|possible)\b"
    r"|\b(?:h-?1-?b|visa) transfers?\b|\bopen to (?:visa )?(?:transfer|sponsor)|\bsponsorship: (?:yes|available)\b"
    r"|\b(?:may |will |can )?(?:offer|provide)s? (?:work |visa |h-?1-?b |immigration )+sponsorship\b"
)
_NEGATED = re.compile(rf"\b{_REFUSING}\b|\bno\b|\bnot\b|n't\b|\bclearances?\b")
_US_DOTTED = re.compile(r"\bu\.?\s?s\.?(?:\s?a\.?)?(?=[\s,;:)(/-]|$)")
_SENTENCE = re.compile(r"[^.!?;\n•●▪]+[.!?;]?")


@dataclass(frozen=True)
class Pretag:
    tags: tuple[str, ...]
    confident: frozenset[str]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.casefold()).strip("_")


def _region(country: str | None, text: str) -> str | None:
    """The full name of the state or province `text` names in `country` ("NY" or "New York" -> "new york")."""
    low, codes = text.casefold(), _REGION_CODES.get(country or "", {})
    return codes.get(low) or (low if low in codes.values() else None)


def _is_code(word: str) -> bool:
    return any(word.casefold() in codes for codes in _REGION_CODES.values())


def _city(country: str, text: str, region: str | None = None) -> str | None:
    """The city position, the same rule in every format: a city-level ref, or None when what
    stands there names no city: a code (two letters or fewer, or with digits), a country, a state or province (a
    well-known city named like one counts beside that state only, "New York, NY"), or a word such as "Nationwide"."""
    slug, low = _slug(text), " ".join(text.casefold().split())
    if len(slug.replace("_", "")) <= 2 or any(c.isdigit() for c in text) or low in _COUNTRIES:
        return None
    if set(re.split(r"[\s-]+", low)) & _NOT_PLACE_WORDS:
        return None
    words = text.split()
    if any(_is_code(w) for w in words if w.isupper()) or (len(words) > 1 and _is_code(words[-1])):
        return None  # "Washington DC", "austin tx": a state's code inside the city position
    if (
        any(_region(c, low) for c in _REGION_CODES)
        and (country, _region(country, region or ""), low) not in _NAMED_LIKE_REGION
    ):
        return None
    return f"location.{country}.{slug}"


def _region_city(part: str) -> str | None:
    """ "California - Palo Alto", "Israel - Tel Aviv": a country, US state or Canadian province, then the city."""
    pieces = part.split(" - ")
    if len(pieces) != 2 or any("," in p for p in pieces):  # "San Francisco, CA - New York, NY" is not read
        return None
    region, city = pieces
    country = _COUNTRIES.get(region.casefold())
    if country:  # "USA - California": a country and its state name no city
        if _region(country, city) or _COUNTRIES.get(city.casefold()) == country:
            return f"location.{country}"
        return _city(country, city)
    country = next((c for c in _REGION_CODES if _region(c, region)), None)
    return _city(country, city, region) if country else None


def _place(part: str) -> str | None:
    """One place -> a location ref; None when unsure."""
    pieces = [p.strip().casefold() for p in re.split(r",| - ", part)]
    if set(pieces) & _REGIONS_NAMED_LIKE_A_COUNTRY and "us" not in {_COUNTRIES.get(p) for p in pieces}:
        return None  # "Tbilisi, Georgia": Georgia may be the country
    if " - " in part:
        return _region_city(part)
    tokens = [t.strip() for t in part.split(",") if t.strip()]
    low = [t.casefold() for t in tokens]
    if len(low) == 1:
        country = _COUNTRIES.get(low[0])
        return f"location.{country}" if country else None
    head, tail = _COUNTRIES.get(low[0]), _COUNTRIES.get(low[-1])
    if head and tail and head != tail:  # two countries in one place
        return None
    if len(low) == 2:
        if head and (_region(head, tokens[1]) or tail == head):  # "US, CA": the country only
            return f"location.{head}"
        if _region("us", tokens[1]):  # "Austin, TX": the first part is the city
            return _city("us", tokens[0], tokens[1])
        if tail:  # "London, UK"; "Texas, United States" names a region, not a city
            return f"location.{tail}" if _region(tail, tokens[0]) else _city(tail, tokens[0])
        return _city(head, tokens[1]) if head else None  # "India, Bengaluru"
    if len(low) == 3:
        if tail:  # "Seattle, WA, United States"
            region = tokens[1] if _region(tail, tokens[1]) else None
            if region is None and tail in _REGION_CODES:
                return None
            return _city(tail, tokens[0], region)
        if head in _REGION_CODES:  # "US, CA, Santa Clara"; "United States of America, McLean, Virginia"
            pairs = ((tokens[1], tokens[2]), (tokens[2], tokens[1]))  # either part may be the state
            readings = {_city(head, city, region) for region, city in pairs if _region(head, region)} - {None}
            return readings.pop() if len(readings) == 1 else None
    return None


def _normalize(text: str) -> str:
    text = _DOTTED.sub(lambda m: m.group().replace(".", ""), _DASHES.sub("-", text))
    return " ".join(text.split())


def _mode(text: str) -> str | None:
    words = {re.sub(r"[\s-]+", " ", word.casefold()) for word in _MODE_WORDS.findall(text)}
    if "hybrid" in words:
        return "hybrid"
    if words & set(_ONSITE):
        return "onsite"
    return "remote" if words & set(_REMOTE) else None


def _locations(text: str) -> tuple[list[str], str | None, bool]:
    """Location refs, the work mode every place states, and whether every place was read."""
    # "(Remote/Hybrid)" is one place: separators inside parentheses part nothing.
    text = _PARENTHESES.sub(lambda m: _SEPARATOR.sub(" ", m.group()), _normalize(text))
    parts = [p for p in _SEPARATOR.split(text) if p.strip(" ,-")]
    refs, modes, unsure = [], set(), False
    for part in parts:
        modes.add(_mode(part))
        cleaned = " ".join(_MODE_WORDS.sub(" ", _PARENTHESES.sub(" ", part)).split())
        pieces = [p.strip(" ,-") for p in _DASH.split(cleaned)]
        cleaned = " - ".join(p for p in pieces if p)  # a word taken out leaves no empty piece
        if not cleaned:  # only a work mode, such as "Remote"
            continue
        ref = _place(cleaned)
        if ref is None:
            unsure = True
        else:
            refs.append(ref)
    mode = next(iter(modes)) if len(modes) == 1 else None  # a mode only some places state is not read
    return list(dict.fromkeys(refs)), mode, bool(refs) and not unsure


def _canonical_places(refs: list[str], vocab: Vocabulary) -> list[str] | None:
    try:
        return list(dict.fromkeys(vocab.canonical(ref) for ref in refs))
    except InvariantError:
        return None


def read_locations(text: str, vocab: Vocabulary) -> list[str] | None:
    """The canonical location tags of a location when every place in it is read; None otherwise."""
    refs, _, read = _locations(text)
    return _canonical_places(refs, vocab) if read else None


def _title_suggestions(title: str, vocab: Vocabulary) -> set[str]:
    low = f" {title.casefold()} "
    found = set()
    for dimension in _TITLE_DIMENSIONS:
        for key, aliases in vocab.keys.get(dimension, {}).items():
            phrase = key.replace("_", " ")
            phrases = {phrase, phrase.replace("engineering", "engineer"), *(a.casefold() for a in aliases)}
            if any(re.search(rf"(?<![a-z0-9]){re.escape(p)}(?![a-z0-9])", low) for p in phrases if p):
                found.add(f"{dimension}.{key}")
    return found


def _seniority(job: Job) -> str | None:
    title = _NON_LEVEL_PHRASES.sub(" ", job.title.strip().casefold())
    levels = {level for pattern, level in _SENIORITY if pattern.search(title)}
    if _SALESFORCE.fullmatch(job.company.strip()):
        grades = set(_MTS_GRADE.findall(title))
        if grades & _SALESFORCE_SENIOR_GRADES:
            if grades - _SALESFORCE_SENIOR_GRADES:
                return None
            levels.add("senior")
        elif grades and not levels:
            return None
    if len(levels) > 1 or _LEVEL_RANGE.search(title) or re.search(r"\bmid[- ]level\b", title):
        return None
    if levels:
        return levels.pop()
    # A title after “assistant to” or “coordinator for” belongs to someone else.
    role = re.split(r"\s+(?:to|for)\s+", title, maxsplit=1)[0]
    if _LEADERSHIP_TITLE.search(role) or _MANAGER.search(_PM_TITLE.sub(" ", title)):
        return "senior"

    if _LEVEL_RANGE.search(job.description):
        return None
    internal = _INTERNAL_TITLE.search(job.description)
    if internal:
        official = _NON_LEVEL_PHRASES.sub(" ", internal[1].strip().casefold())
        if re.match(r"(?:sr\.?|senior)\s+\w", official) and not re.search(
            r"\b(?:jr|junior|mid|entry|new grad)\b", official
        ):
            return "senior"
        return None
    if _AS_SENIOR_ASSOCIATE.search(job.description):
        return "senior"
    return None


def _sentences(text: str) -> list[str]:
    """lower case, "U.S." as "us", no Markdown marks, one entry per sentence or bullet."""
    text = _US_DOTTED.sub("us ", text.replace("’", "'").casefold())
    text = re.sub(r"\b(?:i\.e|e\.g|etc)\.", lambda m: m.group().replace(".", ""), text)
    text = re.sub(r"[*_#\\`]+", " ", text.replace("citizenship and immigration services", "uscis"))
    return [s for s in (" ".join(m.group().split()) for m in _SENTENCE.finditer(text)) if s]


def _work_authorization(description: str) -> set[str]:
    """The kinds of limit the posting states plainly; none when any sentence offers sponsorship."""
    sentences = _sentences(description)
    if any(_OFFERS.search(s) and not _NEGATED.search(s) for s in sentences):
        return set()
    export_authorization = any(_EXPORT_AUTHORIZATION.search(s) for s in sentences)
    kinds = set()
    for sentence in sentences:
        if sentence.endswith("?") or _HEDGED.search(sentence):
            continue
        for kind, pattern in _LIMITS.items():
            if kind == "refusal":
                vetoed = _OTHER_SPONSORING.search(sentence) and not _IMMIGRATION.search(sentence)
            else:
                loosened = export_authorization or _CITIZENSHIP_LOOSENED.search(sentence)
                vetoed = _IF.search(sentence) or (kind == "citizenship" and loosened)
            if not vetoed and pattern.search(sentence):
                kinds.add(kind)
    return kinds


def pretag(job: Job, vocab: Vocabulary) -> Pretag:
    tags: set[str] = set()
    confident: set[str] = set()
    refs, mode, read = _locations(job.location)
    places = _canonical_places(refs, vocab) if read else None
    if places is not None:
        tags |= set(places)
        confident.add("location")

    attributes = {k: v.casefold() for k, v in job.attributes.items()}
    field_mode = _WORK_MODE_FIELD.get(attributes.get("workplace_type", "").replace("_", " "))
    if attributes.get("is_remote") == "true":
        field_mode = field_mode or "remote"
    mode = field_mode or mode
    if mode:
        tags.add(f"work_mode.{mode}")
        confident.add("work_mode")

    title = job.title.casefold()
    employment = _EMPLOYMENT.get(attributes.get("employment_type", "").strip())
    if _INTERN.search(title):
        employment = "internship"
    if employment:
        tags.add(f"employment_type.{employment}")
        confident.add("employment_type")
    level = _seniority(job)
    if level:
        tags.add(f"seniority.{level}")
        confident.add("seniority")
    if _work_authorization(job.description):
        tags.add("sponsorship.no_sponsorship")
        confident.add("sponsorship")

    tags |= _title_suggestions(job.title, vocab)
    canonical = []
    for tag in sorted(tags):
        try:
            canonical.append(vocab.canonical(parse_ref(tag).ref))
        except InvariantError:
            continue  # a slug outside the key syntax: leave it to the tagger
    return Pretag(tuple(dict.fromkeys(canonical)), frozenset(confident))
