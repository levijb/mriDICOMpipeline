"""summarize's criteria across visits (0.12.0; the cohort command's, 0.9.0 to 0.11.0): which visits qualify, each
subject's best chain (chain.best_chain, unchanged), the result's counts, and the words: select's options, the
criteria and the publish command. Counts and options only: never a subject ID, a visit date or a path.

On the master data a visit qualifies when it has a unit (an acquisition, or a volume of a map or kept role) of every
required modality, and nothing is pending, so "after review" is never shown. On a select folder a visit qualifies as
the cohort command decided (derivative.classify): every required modality selected, selected_fallback or kept_all;
pending when the others wait for review.
"""

from __future__ import annotations

from collections import Counter
from datetime import date

from ..describe import follow_bin, join_words, number
from ..selection import rules
from . import chain, derivative

OPTIONS = ("require", "min_visits", "min_interval", "max_interval", "min_span")
NONE_LINE = ("criteria: none (--require, --min-sessions, --min-interval, --max-interval or --min-span add the "
             "chains, the result and the subject list)")


def master_status(v, required):
    """(status, missing) of a master visit: qualifying when it has a unit of every required modality."""
    missing = [m for m in required if not v["modalities"].get(m)]
    return ("not_qualifying" if missing else "qualifying"), missing


def evaluate(cfg, scope, kind, required):
    """Each subject in scope ({subject_id, visits}, its visits in date order) gains the cohort command's fields, and
    each of its visits a criteria dict: status, outcomes, missing, review, in_chain, in_chain_after_review."""
    lo = cfg.bounds["min_interval"] or 0
    hi = cfg.bounds["max_interval"]
    span_min = cfg.bounds["min_span"] or 0
    for s in scope:
        visits = s["visits"]
        for v in visits:
            if kind == "master":
                status, missing = master_status(v, required)
                outcomes, review = "", []
            else:
                status, outcomes, missing, review = derivative.classify(v["rows"], required,
                                                                        date.fromordinal(v["day"]), cfg)
            v["criteria"] = {"status": status, "outcomes": outcomes, "missing": ";".join(missing),
                             "review": ";".join(review), "in_chain": False, "in_chain_after_review": False}
        count = Counter(v["criteria"]["status"] for v in visits)
        on_day = {v["day"]: v for v in visits}
        now, reason = chain.best_chain([v["day"] for v in visits if v["criteria"]["status"] == "qualifying"],
                                       cfg.min_visits, lo, hi, span_min)
        after, _ = chain.best_chain([v["day"] for v in visits if v["criteria"]["status"] in ("qualifying", "pending")],
                                    cfg.min_visits, lo, hi, span_min)
        for key, found in (("in_chain", now), ("in_chain_after_review", after)):
            for d in found or ():
                on_day[d]["criteria"][key] = True
        span = now[-1] - now[0] if now else None
        s.update(visits_qualifying=count["qualifying"], visits_pending=count["pending"], qualifies=now is not None,
                 qualifies_after_review=after is not None,
                 chain=";".join(on_day[d]["session"] for d in now or ()), chain_visits=len(now or ()),
                 chain_span_days=span, chain_span_years=f"{span / chain.UNIT_DAYS['y']:.2f}" if now else "",
                 chain_after_review=";".join(on_day[d]["session"] for d in after or ()), reason=reason)
    return scope


def result(scope):
    """The Result block's counts, from the evaluated subjects in scope."""
    return {"status": Counter(v["criteria"]["status"] for s in scope for v in s["visits"]),
            "with_qualifying": sum(s["visits_qualifying"] > 0 for s in scope),
            "now": sum(s["qualifies"] for s in scope), "after": sum(s["qualifies_after_review"] for s in scope),
            "fail": Counter(s["reason"] for s in scope if not s["qualifies"]),
            "chain_span": Counter(follow_bin(s["chain_visits"], s["chain_span_days"]) for s in scope
                                  if s["qualifies"])}


def day_lists(scope):
    """Each subject's qualifying day numbers, sorted: the sensitivity plot and the qualifying gaps."""
    return [[v["day"] for v in s["visits"] if v["criteria"]["status"] == "qualifying"] for s in scope]


def interval_words(cfg):
    lo, hi = cfg.min_interval, cfg.max_interval
    if lo and hi:
        return f"{lo} to {hi}"
    return f"at least {lo}" if lo else f"at most {hi}" if hi else ""


def window_words(cfg):
    lo, hi = cfg.min_interval, cfg.max_interval
    if lo and hi:
        return f"{lo} to {hi}"
    return f"{lo} or longer" if lo else f"{hi} or shorter" if hi else ""


def given(cfg):
    """The criteria options as given (--min-sessions as given, before it resolves to 1). criteria.json keeps the
    key min_visits (0.24.0)."""
    return {k: getattr(cfg, "given_min_visits" if k == "min_visits" else k) for k in OPTIONS}


def resolved(cfg, required, source):
    return {"require": required, "require_from": source, "min_visits": cfg.min_visits,
            "min_interval_days": cfg.bounds["min_interval"], "max_interval_days": cfg.bounds["max_interval"],
            "min_span_days": cfg.bounds["min_span"]}


# ---- the words ---------------------------------------------------------------------------------------------------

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
        parts.append("complete sessions only")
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


def criteria_words(cfg, required, source):
    """The criteria in words (the cohort command's criteria line, without the dates: they are in the scope line)."""
    if required:
        why = {"option": "--require", "select": "select's modalities"}[source]
        parts = [f"{join_words(required)} required ({why})"]
    elif source == "master":
        parts = ["no modality required (--require names none)"]
    else:
        parts = ["no modality required (" + ("select listed every modality" if source == "all" else "no run record")
                 + ")"]
    n = cfg.min_visits
    parts.append(f"at least {n} qualifying session{'' if n == 1 else 's'}")
    lo, hi = cfg.bounds["min_interval"], cfg.bounds["max_interval"]
    if lo is not None and hi is not None:
        parts.append(f"each gap {cfg.min_interval} to {cfg.max_interval} ({lo} to {hi} days)")
    elif lo is not None:
        parts.append(f"each gap at least {cfg.min_interval} ({lo} days)")
    elif hi is not None:
        parts.append(f"each gap at most {cfg.max_interval} ({hi} days)")
    if cfg.bounds["min_span"] is not None:
        parts.append(f"first to last at least {cfg.min_span} ({cfg.bounds['min_span']} days)")
    return "; ".join(parts)


def _file_option(option, entry, placeholder):
    return [option, entry["file"] if entry.get("in_project") else placeholder]


def publish_command(record, required, subjects_file):
    """The select command that publishes the qualifying subjects of a select folder: every option of the recorded run
    that affects a decision, so the published decisions are the ones counted. Paths are placeholders, apart from files
    inside the project."""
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


def master_publish_line(subjects_file):
    return (f"To publish: mri-dicom-pipeline select --publish with your select options and --subjects {subjects_file} "
            "(these counts are of acquisitions: select still chooses each scan, so summarize --output-root on that "
            "select's folder counts what it would publish)")
