"""Scan-type labels from series descriptions (an unverified hint): classifier revision 3 (Q11).

Revision 1 matched substrings, so "HEADCOIL" was labeled EADC and "AX T2* GRE"
was labeled T2. Revision 2 matches whole tokens, with specific patterns ahead
of general ones. The label set and folder layout are unchanged. Revision 3
(0.29.6) reads what a name says about contrast by contrast_words, as select
does, and takes SWI3D and SWI2D for SWI.
"""

from __future__ import annotations

import re


# What a series name says about contrast (contrast_words).
POST_WORDS = frozenset({"POST", "POSTCONTRAST", "POSTCON", "POSTGAD", "POSTGADO", "POSTGD"})
PRE_WORDS = frozenset({"PRE", "PRECONTRAST", "PRECON", "PREGAD", "PREGADO", "PREGD", "NONCONTRAST", "NONCON"})
# Without says pre, unless the next word is a technique that was left out (T1 W/O FS).
WITHOUT_WORDS = frozenset({"WITHOUT", "WO", "NON"})
TECHNIQUE = (r"(?:FS|FATSAT|FAT|SAT|SATURATION|SUPPRESSION|MT|MTC|FLOW|GAP|ANGLE|MOCO|NORM|GRAPPA|DIXON|ISO|SELECTIVE|EPI|IR"
             r"|FC|COMP)[0-9]*")
# "With and without", in either order, describes the exam and not the scan, and so does pre and post.
_AGENT = r"(?:[ -]*(?:IV )?(?:CONTRAST|GAD[A-Z]*|GD|C)\b)"
_AND = r"\s*(?:/|&|\+|,|-|\bAND\b)\s*"
_WITH, _WITHOUT = r"W(?:ITH\b|\b)\s*/?", r"W(?:O|ITHOUT)\b"
_NOT_TECHNIQUE = rf"(?!\s*{TECHNIQUE}\b)"
BOTH = re.compile("|".join((
    rf"\b{_WITH}(?:{_AGENT}?{_AND}|\s*){_WITHOUT}{_NOT_TECHNIQUE}{_AGENT}?",
    rf"\b{_WITHOUT}(?:{_AGENT}?{_AND}|\s*){_WITH}{_AGENT}?",
    rf"\bWWO\b{_AGENT}?",
    rf"\bPRE\b{_AGENT}?(?:{_AND}|\s*)POST\b{_AGENT}?",
    rf"\bPOST\b{_AGENT}?(?:{_AND}|\s*)PRE\b{_AGENT}?")))
# +C and C+ as words of their own: not T1+CUBE or SAG+COR, nor the spine's T+C and C+T.
PLUS_C = re.compile(r"(?<!\b[TL])\+\s?C(?![A-Z0-9+])|(?<![A-Z0-9+])C\+(?![A-Z0-9])")
T1_WORD = re.compile(r"T1[A-Z]*|.*MPRAGE.*|BRAVO|SPGR|THRIVE")


def _words(text):
    """Upper-case words: split on anything but letters, digits and "*" (for T2*)."""
    return [word for word in re.split(r"[^A-Z0-9*]+", (text or "").upper()) if word]


def _is_agent(word):
    return word.startswith("GAD") or "CONTRAST" in word or word in ("GD", "CE")


def contrast_words(text):
    """'post', 'pre' or None: what one name says about contrast.

    In this order: with and without says nothing; POST or +C is post; PRE or NONCONTRAST is pre; without (W/O, WO,
    WITHOUT, NON) is pre unless a technique follows it, and so is NO before an agent; any other word for the agent
    (CONTRAST, GAD..., GD, CE) is post.
    """
    raw = re.sub(r"\bW\s*[/-]\s*O(?:UT)?\b", "WO", (text or "").upper().replace("_", " "))
    raw = BOTH.sub(" ", raw)
    words = _words(raw)
    if POST_WORDS & set(words) or PLUS_C.search(raw):
        return "post"
    if PRE_WORDS & set(words):
        return "pre"
    for word, after in zip(words, words[1:] + [""]):
        if word in WITHOUT_WORDS and not re.fullmatch(TECHNIQUE, after):
            return "pre"
        if word == "NO" and (_is_agent(after) or after in ("CON", "C", "IV")):
            return "pre"
    return "post" if any(map(_is_agent, words)) else None


def contrast_phase(description, protocol=""):
    """'post', 'pre' or None for a series. Its description decides; the protocol name, often the whole exam's, counts
    only when the description says nothing and the protocol names a T1 sequence itself (t1_mprage_sag_post)."""
    found = contrast_words(description)
    if found is None and any(T1_WORD.fullmatch(word) for word in _words(protocol)):
        found = contrast_words(protocol)
    return found


def classify(description, protocol="", image_type=None):
    raw = f" {description or ''} {protocol or ''} ".upper()
    tokens = _words(raw)
    image_values = {str(x).upper() for x in (image_type.split("\\") if isinstance(image_type, str) else image_type or [])}

    def word(*patterns):
        return any(pattern in tokens for pattern in patterns)

    def contains(*patterns):
        return any(pattern in token for token in tokens for pattern in patterns)

    def sequence(*parts):
        return any(tuple(tokens[i:i + len(parts)]) == parts for i in range(len(tokens) - len(parts) + 1))

    # The scanner's own SWI names join the word to others: Siemens' t2_swi3d_tra.
    swi = any(re.fullmatch(r"SWI(?:[23]D)?|SWAN", token) for token in tokens)

    def prefix(base):
        return any(re.fullmatch(base + r"[A-Z]*", token) for token in tokens)

    if contains("LOCALIZER", "SCOUT", "SURVEY"):
        return "LOCALIZER"
    if word("EADC"):
        return "EADC"
    if word("ADC"):
        return "ADC"
    if word("QSM"):
        return "QSM"
    if word("MINIP") or sequence("MIN", "IP") or (word("MIP") and swi):
        return "SWI_MINIP"
    if swi:
        # An ImageType value equal to P or PHASE; PRIMARY does not count.
        return "SWI_PHASE" if word("PHA", "PHASE") or image_values & {"P", "PHASE"} else "SWI"
    if contains("FLAIR"):
        return "FLAIR"
    if word("T2*", "T2STAR") or sequence("T2", "STAR"):
        return "GRE"
    if prefix("T1") or contains("MPRAGE") or word("BRAVO", "SPGR", "THRIVE"):
        return "T1_POST" if contrast_phase(description, protocol) == "post" else "T1"
    if prefix("T2"):
        return "T2"
    if word("DWI", "DTI", "TRACE") or contains("DIFFUSION"):
        return "DWI"
    if word("MRA", "TOF"):
        return "MRA"
    if word("MRV"):
        return "MRV"
    if word("GRE"):
        return "GRE"
    if contains("PERFUSION") or word("DSC", "DCE", "ASL", "PCASL", "PASL", "CASL"):
        return "PERFUSION"
    return "OTHER"
