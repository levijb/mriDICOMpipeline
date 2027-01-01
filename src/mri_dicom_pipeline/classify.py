"""Scan-type labels from series descriptions (an unverified hint): classifier revision 5 (Q11).

Revision 1 matched substrings, so "HEADCOIL" was labeled EADC and "AX T2* GRE"
was labeled T2. Revision 2 matches whole tokens, with specific patterns ahead
of general ones. The label set and folder layout are unchanged. Revision 3
(0.29.6) reads what a name says about contrast by contrast_words, as select
does, and takes SWI3D and SWI2D for SWI. Revision 4 (0.33.2) also reads W_O,
W O, W/0 and the other spellings of WITHOUT as without. Revision 5 (0.33.5) takes
T1CE, W/ CON and nine brand names (BRANDS) for words that say with contrast, and
no longer reads the POST of POST FOSSA and the PRE and POST of PRE OP and POST OP.
"""

from __future__ import annotations

import re


# What a series name says about contrast (contrast_words).
POST_WORDS = r"POST|POSTCON|POSTCONTRAST|POSTGAD[A-Z]*|POSTGD"
PRE_WORDS = r"PRE|PRECON|PRECONTRAST|PREGAD[A-Z]*|PREGD|NONCON|NONCONTRAST"
# The agents' names without GAD in them that the owner approved (0.33.5).
BRANDS = "DOTAREM|MULTIHANCE|PROHANCE|MAGNEVIST|OMNISCAN|CLARISCAN|ELUCIREM|VUEWAY|EOVIST"
AGENT_WORDS = rf"GAD[A-Z]*|[A-Z0-9]*GADO[A-Z]*|[A-Z0-9]*CONTRAST[A-Z]*|GD|CE|T1CE|{BRANDS}"
# Without says pre, unless the next word is a technique that was left out (T1 W/O FS).
WITHOUT_WORDS = r"WITHOUT|WO|NON"
TECHNIQUE = (r"(?:FS|FATSAT|FAT|SAT|SATURATION|SUPPRESSION|MT|MTC|FLOW|GAP|ANGLE|MOCO|NORM|GRAPPA|DIXON|ISO|SELECTIVE"
             r"|EPI|IR|FC|COMP)[0-9]*")
# Rewritten as the word WO before the words are read: W/O, W-O, W O (a W_O, whose underscore is a space by then) and
# W/OUT. The other spellings can mean something else (W/ 0.5MM GAD, a Dixon W_OUT, T1 WITH OUT OF PHASE), so they count
# only right before the agent or before "and with": a zero typed for the O (W/0 also at the name's end), W OUT, W.O,
# WITH OUT, one run together with the agent (W/OCONTRAST), and one behind the W of T1W (T1W/O CONTRAST).
_BEFORE = rf"(?=[ -]*(?:IV )?(?:{AGENT_WORDS}|CON|C)\b|\s*(?:AND\b|[&+/,])\s*W)"
WITHOUT = re.compile("|".join((
    r"\bW(?:\s*[/-]\s*|\s+)O\b",
    r"\bW\s*[/-]\s*OUT\b",
    rf"(?:\b|(?<=\bT[12]))W(?:\s*[/.-]\s*|\s+)(?:O\b\.?|OUT\b|0){_BEFORE}",
    r"\bW\s*/\s*0\s*$",
    rf"\bWITH[\s-]+OUT\b{_BEFORE}",
    rf"\b(?:W\s*/\s*O|WO|WITHOUT)(?=CONTRAST|GAD|{BRANDS})")))
# Not about contrast: a presaturation band, the W of T1-W, the spine's T+C and C+T, the POST of the posterior fossa, and
# the PRE and POST of the time before and after an operation (POST FOSSA, PRE OP, POST OP; 0.33.5), with the other one
# of PRE/POST OP and POST/PRE OP. Another word of the name still counts.
_JOINED, _OP = r"\b[ -]*(?:/|&|\+|-|\bAND\b)\s*", r"[ .-]+(?=OP(?:ERATIVE|ERATION)?\b)"
OTHER = re.compile("|".join((
    r"\bPRE[ -]+(?:SAT[A-Z]*|PULSE)\b",
    r"(?<=\bT[12])-W\b(?!\s*/)",
    r"\b(?:[TL](\s?)\+\1C|C(\s?)\+\2[TL])\b",
    r"\bPOST[ .-]+(?=FOSSA\b)",
    rf"\b(?:PRE{_JOINED})?POST{_OP}",
    rf"\b(?:POST{_JOINED})?PRE{_OP}")))
# "With and without", in either order, describes the exam and not the scan, and so does pre and post.
_AGENT = rf"(?:[ -]*(?:IV )?(?:CONTRAST|GAD[A-Z]*|GD|C|{BRANDS})\b)"
_AND = r"\s*(?:/|&|\+|,|-|\bAND\b)\s*"
_WITH, _WITHOUT = r"W(?:ITH\b|\b)\s*/?", r"W(?:O|ITHOUT)\b"
_NOT_TECHNIQUE = rf"(?!\s*/?\s*{TECHNIQUE}\b)"
BOTH = re.compile("|".join((
    rf"\b{_WITH}(?:{_AGENT}?{_AND}|\s*){_WITHOUT}{_NOT_TECHNIQUE}{_AGENT}?",
    rf"\b{_WITHOUT}(?:{_AGENT}?{_AND}|\s*){_WITH}{_NOT_TECHNIQUE}{_AGENT}?",
    rf"\b{_WITHOUT}[ -]*(?:IV )?CON{_AND}{_WITH}{_AGENT}",
    rf"\bWWO\b{_AGENT}?",
    rf"\bPRE\b{_AGENT}?(?:{_AND}|\s*)POST\b{_AGENT}?",
    rf"\bPOST\b{_AGENT}?(?:{_AND}|\s*)PRE\b{_AGENT}?")))
# Rewritten as W/ CONTRAST (0.33.5): W/ CON, W CON, WITH CON and T1W/ CON. CON without the with says nothing.
WITH_CON = re.compile(r"((?:\bW(?:ITH)?\b[ ./-]*|(?<=\bT[12])W\s*/\s*)(?:IV )?)CON\b")
# +C and C+ as words of their own: not T1+CUBE or SAG+COR.
PLUS_C = re.compile(r"\+\s?C(?![A-Z0-9])|(?<![A-Z0-9+])C\+(?![A-Z0-9])")
# What a protocol that names a T1 sequence holds; an exam's name (BRAIN WITH CONTRAST) has none.
T1_WORDS = r"T1[A-Z]*|.*MPRAGE.*|MP2RAGE|BRAVO|F?SPGR|THRIVE|VIBE|TFL|TFE"


def _words(text):
    """Upper-case words: split on anything but letters, digits and "*" (for T2*)."""
    return [word for word in re.split(r"[^A-Z0-9*]+", (text or "").upper()) if word]


def _contrast_text(text):
    """A name without what is not about one scan's contrast."""
    text = OTHER.sub(" ", WITHOUT.sub(" WO ", (text or "").upper().replace("_", " ")))
    return BOTH.sub(" ", WITH_CON.sub(r"\1CONTRAST", text))


def contrast_words(text):
    """'post', 'pre' or None: what one name says about contrast.

    In this order: with and without says nothing; POST or +C is post; PRE or NONCONTRAST is pre; without (W/O, WO,
    WITHOUT, NON) is pre, and so is NO before an agent; any other word for the agent (CONTRAST, GAD..., GD, CE, T1CE,
    W/ CON, a brand of BRANDS) is post. Without a technique (W/O FS) says nothing, nor does without anything else in a
    name that has an agent elsewhere (T1 GAD W/O IPAT). POST FOSSA, PRE OP and POST OP are not about contrast.
    """
    raw = _contrast_text(text)
    words = _words(raw)

    def is_any(pattern, word):
        return re.fullmatch(pattern, word) is not None

    if any(is_any(POST_WORDS, w) for w in words) or PLUS_C.search(raw):
        return "post"
    if any(is_any(PRE_WORDS, w) for w in words):
        return "pre"
    agent = any(is_any(AGENT_WORDS, w) for w in words)
    for word, after in zip(words, words[1:] + [""]):
        left_out = is_any(AGENT_WORDS, after) or after in ("CON", "C", "IV")
        if word == "NO" and left_out:
            return "pre"
        if is_any(WITHOUT_WORDS, word) and (left_out or not after or not agent and not is_any(TECHNIQUE, after)):
            return "pre"
    return "post" if agent else None


def says_c(description):
    """Whether a series description has the word C (T1 C), which may mean contrast: not as with and without."""
    return "C" in _words(_contrast_text(description))


def contrast_phase(description, protocol=""):
    """'post', 'pre' or None for a series. Its description decides; the protocol name, often the whole exam's, counts
    only when the description says nothing and the protocol names a T1 sequence itself (t1_mprage_sag_post)."""
    found = contrast_words(description)
    if found is None and any(re.fullmatch(T1_WORDS, word) for word in _words(protocol)):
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
