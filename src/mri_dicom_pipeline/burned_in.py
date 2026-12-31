"""Scans that may hold text in their pixels (0.32.0): screenshots, secondary captures and scanned documents.

An exam can hold pictures that are no scans: a screen save of the console, a secondary capture a workstation made (a
map with its legend, a report page), a scanned form. They are DICOM image objects like any scan, so dcm2niix converts
them, and their pixels can show the patient's name, an ID or a date. Cleaning headers and defacing remove none of that.
A capture described like a scan ("ADC", "SWI MinIP", "QSM", "TOF MRA") was labelled, selected and exported as one until
0.32.0.

Nothing here reads pixels: there is no text recognition. A series is marked from header facts of its objects (TAGS),
read by prepare's header pass (prepare.extract_archive), and one reason is kept for each that applies to any object of
the series (REASONS):

- burned_in_annotation: BurnedInAnnotation (0028,0301) says YES;
- secondary_capture: the object's class is one of the Secondary Capture Image Storage classes;
- screen_save: an ImageType value says screen save, screenshot or screen capture (GE: DERIVED\\SECONDARY\\SCREEN SAVE),
  or only screen or capture (0.33.2);
- scanned_document: ConversionType (0008,0064) says scanned document, scanned image or digitized film, the Modality is
  DOC, or the class is an encapsulated document (PDF, CDA);
- workstation_capture (0.33.2): the object is stored as an ordinary MR image, and its header still shows a picture a
  workstation made (capture_signs).

ImageType value 2 SECONDARY alone marks nothing: the scanners' own reformats, projections and maps carry it.

A capture stored as an MR image. DICOM's MR Image object has no ConversionType and no secondary capture device, is grey
with 16 bits a pixel, and must give the slice's position and the ScanningSequence; the maps, projections and reformats
that scanners and the makers' own workstations write keep to that (Philips' and GE's conformance statements). Four
things can differ in a picture: (1) the header says where the picture was made or digitized: a ConversionType of a
workstation, or a secondary capture device (its maker, model, ID or software, or the capture's date or time), which are
two ways to say one thing and count once; (2) pixels for display: colour, or 8 bits; (3) no scan settings at all: no
RepetitionTime or EchoTime but 0, and no ScanningSequence but RM (research mode), which says nothing of how it was
scanned and is what a program without an answer can fill in; (4) no slice position or orientation. One of them alone is
no proof: a scanner's colour map has (2) with its settings and position, a workstation may write (1) on a real reformat,
and a stripped header has (3) and even (4). So a series is marked when an object has two of them, one being (1) or (2).

Any other image with a sign (SIGNS) stays unmarked and is published and exported like a scan, for real images can look
the same. Someone has to look at it before a copy is shared, so select names its signs in the visit's manifest and
export lists it in burned_in.csv (0.33.3). Three more kinds of image are only listed. An Enhanced MR image keeps its
settings and position in other places of its header, and one of its classes is made for colour maps, so it is never
marked for these signs; what its header says of (1) and (2), and a converted volume without TR, TE and sequence, or
without an orientation (0.33.4), is listed. An image that is not stored as an MR image at all, such as a photograph or a
CT image (other_class), is listed: no MR scanner writes its scans as one, but a map can be. And so is an MR image whose
header is odd in a way that says nothing of what it shows (ODD_SIGNS, 0.33.4): a Modality other than MR or none, a
ConversionType that is none of those above (SYN, a synthetic image, which can be a map, or an unknown value: an MR image
has none), or grey levels of 8 bits or fewer kept in 16, as a program writes that turns a picture's 8 bits into an MR
image. These never count towards a mark.

The marks are a list on each series row of the extraction inventory ("burned_in", empty for an unmarked series), and
the inventory says which facts they come from ("burned_in_revision", REVISION; 0.33.2). An inventory written before
0.32.0 has no such list: its series are marked from the classes it does record (sop_classes), so secondary captures are
found without preparing again. One of 0.32.0 to 0.33.1 has the list and no revision: it was marked without the last
reason. The facts such an inventory lacks are read by select's own header pass (selection.metadata.read_series keeps
each series' marks in the header cache entry, "header_marks"), or by `prepare --force-reextract`; until one of them they
stay unread (inventory_marks says which). select reads the marks (selection.metadata), adds a converted volume's own
ImageType, warns burned_in_text on every marked volume and leaves it out of a BIDS root; export refuses a BIDS root made
before that, so no marked scan reaches a shared copy.
"""

from __future__ import annotations

# The revision of the header facts an inventory's marks come from. 1: 0.32.0 to 0.33.1 (not written). 2 (0.33.2): with
# capture_signs and the ImageType values SCREEN and CAPTURE.
REVISION = 2
REASONS = ("burned_in_annotation", "secondary_capture", "screen_save", "scanned_document", "workstation_capture",
           "source_series_unknown")
# The reason select and export give for a marked scan they leave out, and the warning on its rows.
OMITTED = "burned_in_text"
SECONDARY_CAPTURE_CLASSES = frozenset({
    "1.2.840.10008.5.1.4.1.1.7",    # Secondary Capture Image Storage
    "1.2.840.10008.5.1.4.1.1.7.1",  # Multi-frame Single Bit Secondary Capture Image Storage
    "1.2.840.10008.5.1.4.1.1.7.2",  # Multi-frame Grayscale Byte Secondary Capture Image Storage
    "1.2.840.10008.5.1.4.1.1.7.3",  # Multi-frame Grayscale Word Secondary Capture Image Storage
    "1.2.840.10008.5.1.4.1.1.7.4",  # Multi-frame True Color Secondary Capture Image Storage
})
MR_IMAGE_CLASS = "1.2.840.10008.5.1.4.1.1.4"  # MR Image Storage
DOCUMENT_CLASSES = frozenset({
    "1.2.840.10008.5.1.4.1.1.104.1",  # Encapsulated PDF Storage
    "1.2.840.10008.5.1.4.1.1.104.2",  # Encapsulated CDA Storage
})
# ConversionType values of a scanned picture: scanned document, scanned image, digitized film.
SCANNED_CONVERSIONS = frozenset({"SD", "SI", "DF"})
# ConversionType values of a picture made or digitized at a workstation: workstation, drawing, digitized video, digital
# interface. Not SYN: a synthetic image can be a map.
WORKSTATION_CONVERSIONS = frozenset({"WSD", "DRW", "DV", "DI"})
# An MR image with several frames, or one of its successors: its settings and position are in functional groups.
ENHANCED_MR_CLASSES = frozenset({
    "1.2.840.10008.5.1.4.1.1.4.1",  # Enhanced MR Image Storage
    "1.2.840.10008.5.1.4.1.1.4.3",  # Enhanced MR Color Image Storage
    "1.2.840.10008.5.1.4.1.1.4.4",  # Legacy Converted Enhanced MR Image Storage
})
# What only a secondary capture's equipment and image modules hold (DICOM PS3.3 C.8.6), the retired hardcopy ones too.
CAPTURE_DEVICE_TAGS = (
    "SecondaryCaptureDeviceID", "SecondaryCaptureDeviceManufacturer", "SecondaryCaptureDeviceManufacturerModelName",
    "SecondaryCaptureDeviceSoftwareVersions", "DateOfSecondaryCapture", "TimeOfSecondaryCapture",
    "HardcopyCreationDeviceID", "HardcopyDeviceManufacturer")
# The signs of capture_signs, by what they say. A series is marked for two kinds, one of them in DECISIVE.
# (A series' other signs, ODD_SIGNS and other_class, count for none.)
SIGN_KINDS = {"conversion": "made_elsewhere", "capture_device": "made_elsewhere", "display_pixels": "display_pixels",
              "no_scan_settings": "no_scan_settings", "no_position": "no_position"}
DECISIVE = frozenset({"made_elsewhere", "display_pixels"})
# What an MR image of a scanner does not have either, but proves nothing even next to another sign: it only lists an
# image (0.33.4).
ODD_SIGNS = ("other_conversion", "grey_8_bits", "other_modality")
# Every sign an unmarked image can be listed for, in the order the reports give them (volume_signs).
SIGNS = (*SIGN_KINDS, *ODD_SIGNS, "other_class")
# ImageType values of a picture of the screen, compared without spaces, underscores and hyphens.
SCREEN_VALUES = frozenset({"SCREENSAVE", "SCREENSHOT", "SCREENCAPTURE", "SCREENGRAB", "SCREEN", "CAPTURE",
                           "SECONDARYCAPTURE"})
# Every element dataset_reasons reads, for a caller's specific_tags.
TAGS = ("SOPClassUID", "Modality", "BurnedInAnnotation", "ImageType", "ConversionType", "SamplesPerPixel",
        "PhotometricInterpretation", "BitsAllocated", "BitsStored", "ScanningSequence", "RepetitionTime", "EchoTime",
        "ImagePositionPatient", "ImageOrientationPatient", *CAPTURE_DEVICE_TAGS)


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


def object_reasons(sop_class, annotation=None, image_type=None, conversion_type=None, modality=None, signs=()):
    """The reasons one object's header facts give (the module docstring's list), as a set. signs: capture_signs."""
    reasons = class_reasons([sop_class]) | image_type_reasons(image_type)
    if "YES" in _values(annotation):
        reasons.add("burned_in_annotation")
    if set(_values(conversion_type)) & SCANNED_CONVERSIONS or "DOC" in _values(modality):
        reasons.add("scanned_document")
    kinds = {SIGN_KINDS[sign] for sign in signs if sign in SIGN_KINDS}
    if str(sop_class) == MR_IMAGE_CLASS and len(kinds) > 1 and kinds & DECISIVE:
        reasons.add("workstation_capture")
    return reasons


def _filled(ds, keyword):
    """The non-empty values an element holds, as text. Nothing is decoded as a number: a malformed one is no reason to
    fail a header pass."""
    item = ds.get_item(keyword) if keyword in ds else None
    return [text for text in (v.strip("\0 ") for v in _values(getattr(item, "value", None))) if text]


def _is_zero(text):
    try:
        return float(text) == 0
    except ValueError:
        return False


def _number(ds, keyword):
    try:
        return int(ds.get(keyword))
    except (TypeError, ValueError):
        return None


def capture_signs(ds):
    """What in an MR image's header a scanner's own image should not have, as a set of SIGN_KINDS' keys (the module
    docstring's four things) and ODD_SIGNS. Of an Enhanced MR image all but settings and position, which are not among
    TAGS. ds: a pydicom data set read with at least TAGS."""
    signs, conversions = set(), set(_filled(ds, "ConversionType"))
    if conversions & WORKSTATION_CONVERSIONS:
        signs.add("conversion")
    if conversions - WORKSTATION_CONVERSIONS - SCANNED_CONVERSIONS:
        signs.add("other_conversion")
    if set(_filled(ds, "Modality")) != {"MR"}:
        signs.add("other_modality")
    if any(_filled(ds, name) for name in CAPTURE_DEVICE_TAGS):
        signs.add("capture_device")
    photometric = _values(ds.get("PhotometricInterpretation"))
    if ((_number(ds, "SamplesPerPixel") or 1) > 1 or _number(ds, "BitsAllocated") == 8
            or photometric not in ([], [""]) and not photometric[0].startswith("MONOCHROME")):
        signs.add("display_pixels")
    elif 0 < (_number(ds, "BitsStored") or 0) <= 8:
        signs.add("grey_8_bits")
    if str(ds.get("SOPClassUID", "")) in ENHANCED_MR_CLASSES:
        return signs
    times = _filled(ds, "RepetitionTime") + _filled(ds, "EchoTime")
    if all(_is_zero(t) for t in times) and set(_filled(ds, "ScanningSequence")) <= {"RM"}:
        signs.add("no_scan_settings")
    if not all(_filled(ds, name) for name in ("ImagePositionPatient", "ImageOrientationPatient")):
        signs.add("no_position")
    return signs


def dataset_reasons(ds):
    """object_reasons of a pydicom data set read with at least TAGS: what prepare's and select's header passes and the
    check of past exports (tools/realdata/burned_in_check.py) record for each object."""
    return object_reasons(str(ds.get("SOPClassUID", "")), ds.get("BurnedInAnnotation"), ds.get("ImageType"),
                          ds.get("ConversionType"), ds.get("Modality"), capture_signs(ds))


def inventory_marks(inventory, header_marks=None):
    """({series key: reasons} of every series of an extraction inventory, whether all of the header facts were read).

    A series row written since 0.32.0 holds its reasons; an older one is marked from its classes, and
    BurnedInAnnotation was not read for its session by prepare. Reasons without the inventory's burned_in_revision, or
    of an earlier one, miss what later revisions read. header_marks: {series key: reasons} from a later read of every
    header of the extraction (select's header pass, selection.metadata.read_series), or None; its reasons are added,
    and the facts were then read. The second value is True when every row holds its reasons, by REVISION, or
    header_marks is given. An unmarked series has an empty list."""
    revision = inventory.get("burned_in_revision")
    marks, tag_read = {}, isinstance(revision, int) and revision >= REVISION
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


def volume_signs(row, header_signs, sidecar, oriented=True):
    """The signs of a capture that one converted volume has, in SIGNS' order: those its series' headers gave
    (header_signs, capture_signs of every object), other_class for a series that holds an object of another class than
    MR images, and for an Enhanced MR series what dcm2niix found in the functional groups: no_scan_settings when its
    sidecar gives neither a TR or TE nor a sequence, and no_position when it gives no orientation (oriented, 0.33.4).
    row: the series' row of the extraction inventory."""
    signs, classes = set(header_signs or ()), set(row.get("sop_classes") or ())
    if classes - {MR_IMAGE_CLASS} - ENHANCED_MR_CLASSES:
        signs.add("other_class")
    if classes & ENHANCED_MR_CLASSES and not (sidecar.get("RepetitionTime") or sidecar.get("EchoTime")) \
            and set(_values(sidecar.get("ScanningSequence"))) <= {"RM", ""}:
        signs.add("no_scan_settings")
    if classes & ENHANCED_MR_CLASSES and not oriented:
        signs.add("no_position")
    return [s for s in SIGNS if s in signs]


def words(reasons):
    """The reasons as select's and export's reports write them: secondary_capture;screen_save."""
    return ";".join(ordered(reasons))
