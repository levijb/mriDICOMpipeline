"""Scans that may hold text in their pixels (0.32.0): screenshots, secondary captures and scanned documents.

An exam can hold pictures that are no scans: a screen save of the console, a secondary capture a workstation made (a
map with its legend, a report page), a scanned form. They are DICOM image objects like any scan, so dcm2niix converts
them, and their pixels can show the patient's name, an ID or a date. Cleaning headers and defacing remove none of that.
A capture described like a scan ("ADC", "SWI MinIP", "QSM", "TOF MRA") was labelled, selected and exported as one until
0.32.0.

Nothing here reads pixels: there is no text recognition. A series is marked from four header facts of its objects,
read by prepare's header pass (prepare.extract_archive), and one reason is kept for each that applies to any object of
the series (REASONS):

- burned_in_annotation: BurnedInAnnotation (0028,0301) says YES;
- secondary_capture: the object's class is one of the Secondary Capture Image Storage classes;
- screen_save: an ImageType value says screen save, screenshot or screen capture (GE: DERIVED\\SECONDARY\\SCREEN SAVE);
- scanned_document: ConversionType (0008,0064) says scanned document, scanned image or digitized film, the Modality is
  DOC, or the class is an encapsulated document (PDF, CDA).

ImageType value 2 SECONDARY alone marks nothing: the scanners' own reformats, projections and maps carry it.

The marks are a list on each series row of the extraction inventory ("burned_in", empty for an unmarked series). An
inventory written before 0.32.0 has no such list: its series are marked from the classes it does record
(sop_classes), so secondary captures are found without preparing again. Its BurnedInAnnotation tag is read by
select's own header pass when that runs with 0.32.0 or later (selection.metadata.read_series keeps each series' marks
in the header cache entry, "header_marks"), or by `prepare --force-reextract`; until one of them the tag stays unread
(inventory_marks says which). select reads the marks (selection.metadata), adds a converted volume's own ImageType,
warns burned_in_text on every marked volume and leaves it out of a BIDS root; export refuses a BIDS root made before
that, so no marked scan reaches a shared copy.
"""

from __future__ import annotations

REASONS = ("burned_in_annotation", "secondary_capture", "screen_save", "scanned_document", "source_series_unknown")
# The reason select and export give for a marked scan they leave out, and the warning on its rows.
OMITTED = "burned_in_text"
SECONDARY_CAPTURE_CLASSES = frozenset({
    "1.2.840.10008.5.1.4.1.1.7",    # Secondary Capture Image Storage
    "1.2.840.10008.5.1.4.1.1.7.1",  # Multi-frame Single Bit Secondary Capture Image Storage
    "1.2.840.10008.5.1.4.1.1.7.2",  # Multi-frame Grayscale Byte Secondary Capture Image Storage
    "1.2.840.10008.5.1.4.1.1.7.3",  # Multi-frame Grayscale Word Secondary Capture Image Storage
    "1.2.840.10008.5.1.4.1.1.7.4",  # Multi-frame True Color Secondary Capture Image Storage
})
DOCUMENT_CLASSES = frozenset({
    "1.2.840.10008.5.1.4.1.1.104.1",  # Encapsulated PDF Storage
    "1.2.840.10008.5.1.4.1.1.104.2",  # Encapsulated CDA Storage
})
# ConversionType values of a scanned picture: scanned document, scanned image, digitized film.
SCANNED_CONVERSIONS = frozenset({"SD", "SI", "DF"})
# ImageType values of a picture of the screen, compared without spaces, underscores and hyphens.
SCREEN_VALUES = frozenset({"SCREENSAVE", "SCREENSHOT", "SCREENCAPTURE"})


def ordered(reasons):
    """The reasons in REASONS' order, each once; one this release does not know (a newer one's) stays, last."""
    found = set(reasons)
    return [r for r in REASONS if r in found] + sorted(found - set(REASONS))


def _values(value):
    """The values of a multi-valued element as upper-case text: a list, pydicom's MultiValue or A\\B text."""
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        value = value.decode("ascii", "replace") if isinstance(value, bytes) else value
        value = value.split("\\")
    try:
        return [str(x).strip().upper() for x in value]
    except TypeError:
        return [str(value).strip().upper()]


def class_reasons(sop_classes):
    """The reasons a series' object classes give: all an inventory written before 0.32.0 records."""
    classes = {str(c) for c in sop_classes or ()}
    return {reason for reason, known in (("secondary_capture", SECONDARY_CAPTURE_CLASSES),
                                         ("scanned_document", DOCUMENT_CLASSES)) if classes & known}


def image_type_reasons(image_type):
    """The reasons an ImageType gives, from the DICOM element or from a converted sidecar's list."""
    names = {"".join(c for c in value if c not in " _-") for value in _values(image_type)}
    return {"screen_save"} if names & SCREEN_VALUES else set()


def object_reasons(sop_class, annotation=None, image_type=None, conversion_type=None, modality=None):
    """The reasons one object's header facts give (the module docstring's four), as a set."""
    reasons = class_reasons([sop_class]) | image_type_reasons(image_type)
    if "YES" in _values(annotation):
        reasons.add("burned_in_annotation")
    if set(_values(conversion_type)) & SCANNED_CONVERSIONS or "DOC" in _values(modality):
        reasons.add("scanned_document")
    return reasons


def inventory_marks(inventory, header_marks=None):
    """({series key: reasons} of every series of an extraction inventory, whether BurnedInAnnotation was read).

    A series row written since 0.32.0 holds its reasons; an older one is marked from its classes, and the tag was
    not read for its session by prepare. header_marks: {series key: reasons} from a later read of every header of the
    extraction (select's header pass, selection.metadata.read_series), or None; its reasons are added, and the tag
    was then read. The second value is True when every row holds its reasons or header_marks is given. An unmarked
    series has an empty list."""
    marks, tag_read = {}, True
    for row in inventory.get("series") or ():
        listed = row.get("burned_in")
        if isinstance(listed, list):
            reasons = set(listed) | class_reasons(row.get("sop_classes"))
        else:
            reasons, tag_read = class_reasons(row.get("sop_classes")), False
        marks[row["series_key"]] = ordered(reasons)
    if isinstance(header_marks, dict):
        for key, reasons in header_marks.items():
            marks[key] = ordered(set(marks.get(key, ())) | set(reasons or ()))
        tag_read = True
    return marks, tag_read

def volume_reasons(marks, source_series_key, image_type=None):
    """The reasons of one converted volume: its series' marks (inventory_marks), what its own ImageType says, and
    source_series_unknown when its series is not in the inventory, so that nothing says what its objects were."""
    reasons = set(marks.get(source_series_key, ("source_series_unknown",))) | image_type_reasons(image_type)
    return ordered(reasons)


def words(reasons):
    """The reasons as select's and export's reports write them: secondary_capture;screen_save."""
    return ";".join(ordered(reasons))
