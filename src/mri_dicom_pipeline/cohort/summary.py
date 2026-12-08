"""The words of the cohort command's summary (0.9.0): counts and criteria only, never a subject ID, a visit date or a
path inside the project, so the owner can paste it into a chat. ASCII only, so it prints the same in a console, a
redirected Windows console and a Slurm log.
"""

from __future__ import annotations

from ..selection import rules

STATUS_WORDS = (("qualifying", "qualifying"), ("pending", "pending review"), ("not_qualifying", "not qualifying"),
                ("not_ready", "not ready"), ("excluded", "excluded"))
REASON_WORDS = (("too_few_visits", "too few visits"), ("intervals", "intervals"), ("span", "span"),
                ("no_qualifying_visit", "no qualifying visit"))
OUTCOME_ORDER = ("selected", "selected_fallback", "kept_all", "review_required", "no_eligible_candidate", "missing",
                 "session_excluded")
NATIVE_BINS = ("<=1.0 mm", "<=1.3 mm", "<=2.0 mm", ">2.0 mm")
SPAN_LABELS = ("<1 y", "1-2 y", "2-5 y", "5+ y")
VISIT_BINS = ("1", "2", "3", "4", "5+")
LABEL = 16  # width of the labels inside a block


def number(value):
    """3.0 -> 3, 1.5 -> 1.5, 1.2 -> 1.2."""
    return ("%g" % value) if isinstance(value, float) else str(value)


def join_words(items, last="and"):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" {last} " + items[-1]


def require_words(require):
    words = []
    if require.get("mr_acq") == "3D":
        words.append("3D only")
    if require.get("isotropic"):
        words.append("isotropic voxels")
    if require.get("max_voxel_mm") is not None:
        words.append(f"native voxels <= {number(require['max_voxel_mm'])} mm")
    if require.get("no_fallback"):
        words.append("preferred tiers only")
    if require.get("min_directions") is not None:
        words.append(f">= {require['min_directions']} diffusion directions")
    return ", ".join(words)


def select_line(record):
    """select's options in words, from the run record's effective profile ("options unknown" without one)."""
    if record is None:
        return "options unknown (no run record)"
    profile = record.get("profile") or {}
    modalities = profile.get("modalities")
    parts = ["all modalities" if not modalities else
             f"{modalities[0]} only" if len(modalities) == 1 else join_words(modalities)]
    roles = profile.get("roles") or {}
    ranked = [r for r in rules.RANKED if modalities is None or r in modalities]
    groups = {}
    for role in ranked:
        words = require_words((roles.get(role) or {}).get("require") or {})
        if words:
            groups.setdefault(words, []).append(role)
    if len(groups) == 1 and len(next(iter(groups.values()))) == len(ranked):
        parts.append(next(iter(groups)))
    else:
        parts += [f"{words} ({', '.join(group)})" for words, group in groups.items()]
    if profile.get("field_strength"):
        parts.append(join_words([number(float(f)) for f in profile["field_strength"]], "or") + " T scanners")
    if profile.get("manufacturer"):
        parts.append(join_words(profile["manufacturer"], "or") + " scanners")
    if profile.get("complete_only"):
        parts.append("complete visits only")
    if profile.get("extras"):
        parts.append("with extras")
    head = "; ".join(parts[:1] + ([", ".join(parts[1:])] if len(parts) > 1 else []))
    name = f"profile {profile.get('name')} v{profile.get('version')}"
    if record.get("profile_file"):
        name += " from a file"
    scope = record.get("scope") or {}
    subjects = scope.get("subjects")
    who = f"subjects from a list of {subjects.get('ids')} IDs" if subjects else "all subjects"
    bids = record.get("layout") == "bids"
    done = ("published as BIDS" if bids else "published") if record.get("publish") else \
        ("reports only, BIDS layout" if bids else "reports only")
    return f"{head}; {name}; {who}; {done}"


def criteria_line(given, resolved, required, source):
    if required:
        why = {"option": "--require", "select": "select's modalities"}[source]
        parts = [f"{join_words(required)} required ({why})"]
    else:
        parts = ["no modality required (" + ("select listed every modality" if source == "all" else "no run record")
                 + ")"]
    n = resolved["min_visits"]
    parts.append(f"at least {n} qualifying visit{'' if n == 1 else 's'}")
    lo, hi = resolved["min_interval_days"], resolved["max_interval_days"]
    if lo is not None and hi is not None:
        parts.append(f"each gap {given['min_interval']} to {given['max_interval']} ({lo} to {hi} days)")
    elif lo is not None:
        parts.append(f"each gap at least {given['min_interval']} ({lo} days)")
    elif hi is not None:
        parts.append(f"each gap at most {given['max_interval']} ({hi} days)")
    if resolved["min_span_days"] is not None:
        parts.append(f"first to last at least {given['min_span']} ({resolved['min_span_days']} days)")
    start, end = resolved["visits_from"], resolved["visits_to"]
    if start and end:
        parts.append(f"visits dated {start} to {end} only")
    elif start:
        parts.append(f"visits dated {start} or later only")
    elif end:
        parts.append(f"visits dated {end} or earlier only")
    return "; ".join(parts)


def _file_option(option, entry, placeholder):
    return [option, entry["file"] if entry.get("in_project") else placeholder]


def publish_command(record, required, subjects_file):
    """The select command that publishes the cohort: every option of the recorded run that affects a decision, so the
    published decisions are the ones cohort counted. Paths are placeholders, apart from files inside the project."""
    if record is None:
        return f"To publish: mri-dicom-pipeline select --publish with select's options and --subjects {subjects_file}"
    options = record.get("options") or {}
    words = ["mri-dicom-pipeline", "select", "--publish", "--output-root", "NEW_ROOT"]
    if record.get("layout") == "bids":
        words.append("--bids")
    if record.get("profile_file"):
        words += _file_option("--profile", record["profile_file"], "PROFILE_FILE")
    overrides = record.get("overrides") or {}
    if overrides and not overrides.get("default"):
        words += _file_option("--overrides", overrides, "OVERRIDES_FILE")
    if record.get("subject_column", "subject_id") != "subject_id":
        words += ["--subject-column", record["subject_column"]]
    if options.get("modalities"):
        words += ["--modalities", ",".join(options["modalities"])]
    require = options.get("require") or {}
    if require.get("mr_acq") == "3D":
        words.append("--3d-only")
    if require.get("isotropic"):
        words.append("--isotropic")
    if require.get("max_voxel_mm") is not None:
        words += ["--max-voxel-mm", number(require["max_voxel_mm"])]
    if require.get("min_directions") is not None:
        words += ["--min-directions", str(require["min_directions"])]
    if require.get("no_fallback"):
        words.append("--no-fallback")
    if options.get("field_strength"):
        words += ["--field-strength", ",".join(number(float(f)) for f in options["field_strength"])]
    if options.get("manufacturer"):
        words += ["--manufacturer", ",".join(options["manufacturer"])]
    if options.get("extras"):
        words.append("--extras")
    listed = (record.get("scope") or {}).get("modalities")
    # --complete-only publishes only the visits whose listed modalities are all selected: the qualifying visits,
    # when the required modalities are select's list.
    if options.get("complete_only") or (required and isinstance(listed, list) and sorted(required) == sorted(listed)):
        words.append("--complete-only")
    words += ["--subjects", subjects_file]
    return "To publish: " + " ".join(words)


def counts_text(counter, labels, unknown=True):
    """'a 1, b 0, unknown 2': every label, then any other key (unknown last), each with its count."""
    keys = list(labels) + sorted((k for k in counter if k not in labels and k != "unknown"),
                                 key=lambda k: (-counter[k], k))
    if unknown and counter.get("unknown"):
        keys.append("unknown")
    return ", ".join(f"{k} {counter.get(k, 0)}" for k in keys)


def ranked_text(counter):
    """'3 T 11, 1.5 T 2, unknown 1': by count, then name; unknown last."""
    keys = sorted((k for k in counter if k != "unknown"), key=lambda k: (-counter[k], k))
    keys += ["unknown"] if counter.get("unknown") else []
    return ", ".join(f"{k} {counter[k]}" for k in keys) or "none"


def bins_text(counter, labels):
    return ", ".join(f"{k}: {counter.get(k, 0)}" for k in labels)


def line(label, text):
    return f"  {label:<{LABEL}}{text}"


def render(f):
    """The summary text from the facts cohort counted (cohort.run)."""
    out = list(f["warnings"])
    out.append(f"mri-dicom-pipeline cohort {f['version']}")
    out.append(f"selection.csv: {f['written']}; {f['n_subjects_file']} subjects, {f['n_visits_file']} visits")
    out.append(f"since select: {f['since']}")
    out.append(f"select: {f['select']}")
    out.append(f"criteria: {f['criteria']}")
    out += ["", f"Availability, {f['n_evaluated']} evaluated visits"]
    out += [line(role, ", ".join(f"{c[o]} {o}" for o in OUTCOME_ORDER if c.get(o))) for role, c in f["availability"]]
    if not f["availability"]:
        out.append(line("(none)", ""))
    for role, n, facts in f["chosen"]:
        out += ["", f"Chosen {role} scans, {n}",
                line("2D or 3D", counts_text(facts["acq"], ("3D", "2D"))),
                line("native, largest", counts_text(facts["native"], NATIVE_BINS)),
                line("field strength", ranked_text(facts["field"])),
                line("manufacturer", ranked_text(facts["maker"]))]
    visit_labels = (("0",) if f["visits_each"].get("0") else ()) + VISIT_BINS
    out += ["", f"Subjects, {f['n_subjects']}",
            line("visits each", bins_text(f["visits_each"], visit_labels)),
            line("first to last", bins_text(f["first_to_last"], SPAN_LABELS))]
    status, fail = f["status"], f["fail"]
    out += ["", "Result",
            line("visits", ", ".join(f"{status.get(k, 0)} {words}" for k, words in STATUS_WORDS))]
    if f["outside"] is not None:
        visits, subjects = f["outside"]
        out.append(line("outside dates", f"{visits} visit{'' if visits == 1 else 's'}; {subjects} subject"
                                         f"{'' if subjects == 1 else 's'} with no visit inside the dates"))
    more = f["after"] - f["now"]
    out += [line("subjects", f"{f['with_qualifying']} with a qualifying visit; {f['now']} qualify now; up to "
                             f"{f['after']} could qualify after review ({more} more)"),
            line("not now", f"{sum(fail.values())}: " + ", ".join(f"{words} {fail.get(k, 0)}"
                                                                     for k, words in REASON_WORDS)),
            line("chain span", bins_text(f["chain_span"], SPAN_LABELS))]
    out += [""] + f["ending"]
    return "\n".join(out)
