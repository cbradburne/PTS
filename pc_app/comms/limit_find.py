"""What a limit find came to, in words.

One place for comms.log, the Find Limits popup and the main window's status line,
so that they cannot say different things about the same find.  No Qt in here.

A find with no limits to show for it is the operator's cue to change a setting,
and which one, and which way, follows from what went wrong.  The two settings are
the axis's StallGuard threshold (higher trips at a lighter load) and its find
speed (a faster motor reads higher while it moves freely, and so leaves more room
for a threshold between that and the reading at its end).

Never the speed alone: the reading at the end goes up with it.  A lens whose end was
noticed every time at 180 degrees a second, tripping at 28, had its motor skip there
for three turns at 360 without a reading under 28 (2026-12-23, set to trip at 24).
"""
from __future__ import annotations

from typing import Optional

from .protocol import (
    Axis, LimitFindReport, LimitRunReport, LimitsFoundPayload,
    LIMIT_LEG_NOT_RUN, LIMIT_LEG_STALL, LIMIT_LEG_CAP, LIMIT_LEG_TIMEOUT,
    LIMIT_FIND_OK, LIMIT_FIND_NO_STALL, LIMIT_FIND_STRAYS, LIMIT_FIND_UNSURE,
    LIMIT_FIND_NO_ROOM, LIMIT_FIND_STOPPED,
    LIMIT_RUN_PULSE, LIMIT_RUN_LEVEL_ONLY, LIMIT_RUN_SLOW_READS,
    LF_RUN_ARRIVED, LF_RUN_AGREES, LF_RUN_LATE, LF_RUN_PASSED, LF_RUN_SHORT,
)

_FASTER = "raise the find speed and the threshold together"
_HOW = ("A faster motor reads higher: start with a threshold so high that the axis stops "
        "on the way, and lower it until it no longer does")


def axis_word(axis) -> str:
    return {Axis.SLIDER: "slider", Axis.ZOOM: "zoom"}.get(Axis(int(axis)), Axis(int(axis)).name.lower())


def find_speed_unit(axis) -> str:
    return "mm/s" if Axis(int(axis)) == Axis.SLIDER else "deg/s"


def result_of(lf_or_report, no_limits: bool = True) -> int:
    """LIMIT_FIND_* of a find, also of one by firmware that does not say: there a
    find with no limits had either called both ends, so close together that nothing
    was left between their margins, or had not called one of them."""
    rep = getattr(lf_or_report, "report", lf_or_report)
    if rep is not None and rep.result is not None:
        return rep.result
    if not no_limits:
        return LIMIT_FIND_OK
    return LIMIT_FIND_NO_ROOM if rep is not None and rep.both_stalled else LIMIT_FIND_NO_STALL


def lowest_reading(rep: Optional[LimitFindReport]) -> Optional[int]:
    """The lowest reading while the axis moved freely, of the whole find."""
    seen = [leg.sg_lowest for leg in (rep.legs if rep else []) if leg.sg_lowest is not None]
    return min(seen) if seen else None


def _threshold(axis, given: int) -> int:
    """The driver trips at twice the number it is given, and that is the threshold for
    the slider and a fifth of it for the zoom (MountMotion's _applyStallThreshold)."""
    return min(255, given * 5 if Axis(int(axis)) == Axis.ZOOM else given)


def highest_threshold(axis, lowest: int) -> int:
    """The highest that would not have tripped on the way: under the lowest reading there."""
    return _threshold(axis, (lowest - 1) // 2)


def least_threshold(axis, lowest: int) -> int:
    """The lowest that would have tripped somewhere: at the lowest reading of all."""
    return _threshold(axis, (lowest + 1) // 2)


def _trips_at(rep: LimitFindReport) -> int:
    return max(leg.trip for leg in rep.legs)


def notice_sooner(axis, rep: LimitFindReport) -> str:
    """What to change when stops are noticed, but late."""
    if rep.strays:
        return f"{_FASTER} (no threshold will do at this speed: this one tripped on the way as well). {_HOW}"
    lowest = lowest_reading(rep)
    if lowest is None:
        return "raise the threshold"
    top = highest_threshold(axis, lowest)
    if top >= rep.threshold + (5 if Axis(int(axis)) == Axis.ZOOM else 3):
        return f"raise the threshold (to {top} at most, or it trips on the way)"
    return (f"{_FASTER} (the threshold has no room left: it trips at {_trips_at(rep)}, and the "
            f"lowest reading on the way was {lowest}). {_HOW}")


def notice_at_all(axis, rep: Optional[LimitFindReport]) -> str:
    """What to change when a stop was run into and not noticed.  What the driver read
    there is in the lowest reading then, so it takes a threshold that trips at that."""
    lowest = lowest_reading(rep) if rep is not None and rep.result is not None else None
    if lowest is None or least_threshold(axis, lowest) <= rep.threshold:
        return "raise the threshold"
    return (f"raise the threshold to {least_threshold(axis, lowest)} or more (it trips at "
            f"{_trips_at(rep)}, and the lowest reading was {lowest})")


# ---------------------------------------------------------------------------
# comms.log
# ---------------------------------------------------------------------------

_LEG_OUTCOME = {
    LIMIT_LEG_STALL:   "stalled",
    LIMIT_LEG_CAP:     "no stall, travel cap reached,",
    LIMIT_LEG_TIMEOUT: "no stall, timed out,",
}

_NO_LIMITS = {
    LIMIT_FIND_NO_STALL: "no end found, limits cleared",
    LIMIT_FIND_STRAYS:   "it kept stalling where no end is, limits cleared",
    LIMIT_FIND_UNSURE:   "false stalls and late ones, not told apart, limits cleared",
    LIMIT_FIND_NO_ROOM:  "hardly any travel between the ends, limits cleared",
    LIMIT_FIND_STOPPED:  "stopped part-way, limits cleared",
}


def describe_limit_find(mount_id: int, lf: LimitsFoundPayload) -> str:
    """One comms.log line for a limit find that carried its readings:

    LIMIT FIND cam1 zoom: threshold 80 — home end stalled after 1.42 turns
    (lowest SG 61, last 58, trips at 32); far end no stall, travel cap
    reached, after 6.00 turns (lowest SG -, last 40, trips at 32) — no end
    found, limits cleared
    """
    rep = lf.report
    per_turn = rep.usteps_per_turn or 1
    sg = lambda v: "-" if v is None else str(v)
    parts = []
    for name, leg in zip(("home end", "far end"), rep.legs):
        if leg.outcome == LIMIT_LEG_NOT_RUN:
            continue
        parts.append(f"{name} {_LEG_OUTCOME.get(leg.outcome, f'(outcome {leg.outcome})')} "
                     f"after {leg.travelled / per_turn:.2f} turns (lowest SG "
                     f"{sg(leg.sg_lowest)}, last {sg(leg.sg_last)}, trips at {leg.trip})")
    speed = ""
    if rep.result is not None:
        speed = f" at {rep.speed} steps/s"
        parts.append(f"{rep.runs} runs, {rep.crossings} crossings {rep.spread} steps apart, "
                     f"{rep.late} late (by up to {rep.latest} steps), {rep.strays} stalls that were "
                     f"no end, {rep.taken_off} steps taken off")
    gone = (lf.min_steps, lf.max_steps) == (0, 0)
    why  = result_of(rep, gone)
    if gone:
        result = _NO_LIMITS.get(why, f"no limits (reason {why})")
    else:
        result = f"limits {lf.min_steps} to {lf.max_steps}"
        if why == LIMIT_FIND_STOPPED:
            result = f"stopped part-way, {result} kept"
    return (f"LIMIT FIND cam{mount_id} {axis_word(lf.axis)}: threshold {rep.threshold}{speed} — "
            + ("; ".join(parts) or "no leg ran") + f" — {result}")


_RUN = {
    LF_RUN_ARRIVED: "arrived",
    LF_RUN_AGREES:  "agrees with the last touch",
    LF_RUN_LATE:    "noticed late",
    LF_RUN_PASSED:  "well past the last one, which was no end",
    LF_RUN_SHORT:   "short of the last one: no end",
}


def describe_find_run(mount_id: int, r: LimitRunReport) -> str:
    """One comms.log line for one run at an end stop, with every reading it sent.

    Long on purpose: a mount's Teensy cannot be got at, so what its driver saw is
    either in here or nowhere.  The readings are SG_RESULT / 2 in hex, one for each
    full step (32 steps of the count), `ff` where there was none.
    """
    sg = lambda v: "-" if v is None else str(v)
    stalled = r.outcome == LIMIT_LEG_STALL
    what = _RUN.get(r.kind, f"kind {r.kind}") if stalled else \
        _LEG_OUTCOME.get(r.outcome, f"outcome {r.outcome}").rstrip(",")
    how = [text for flag, text in ((LIMIT_RUN_PULSE,      "by a pulse that was over"),
                                   (LIMIT_RUN_LEVEL_ONLY, "going by the pin's level only"),
                                   (LIMIT_RUN_SLOW_READS, "slow reads")) if r.flags & flag]
    return (f"FIND RUN cam{mount_id} {axis_word(r.axis)} {'homing' if r.homing else 'find'} "
            f"run {r.run}, {'far' if r.far else 'home'} end, crossing {r.crossing}: {what}"
            + (f" ({r.past:+d})" if stalled and r.kind != LF_RUN_ARRIVED else "")
            + "".join(f", {h}" for h in how)
            + f" — {r.speed} steps/s from {r.start}, watched from {r.armed}, "
              f"noticed {r.noticed}, stands {r.stands}; trips at {r.trip}, free SG lowest "
              f"{sg(r.sg_lowest)} mean {sg(r.sg_mean)}, {r.sg_lost} unanswered; stall pin "
              f"{r.pulses}x, longest {r.longest_us} us, last {r.last_us} us, {r.blips} blips; "
              f"SG/2 from {r.trace_from}: {r.trace.hex() or '-'}")


# ---------------------------------------------------------------------------
# For the operator
# ---------------------------------------------------------------------------

def progress(r: LimitRunReport) -> str:
    """What the axis goes on to do after this run."""
    end = "Far" if r.far else "Home"
    if r.outcome != LIMIT_LEG_STALL:
        return f"No stall at the {end.lower()} end."
    if r.kind == LF_RUN_ARRIVED:
        return f"{end} end reached. Touching it again to make sure…"
    if r.kind == LF_RUN_LATE:
        return f"{end} end noticed late. Touching it again…"
    if r.kind == LF_RUN_PASSED:
        return f"The last stall was not the {end.lower()} end. Touching this one again…"
    if r.kind == LF_RUN_SHORT:
        return f"Stalled on the way to the {end.lower()} end. Trying again…"
    if r.far:
        return "Far end confirmed. Back to the home end, to measure the travel again…"
    if r.crossing:
        return "Home end confirmed. Comparing what was measured…"
    return "Home end confirmed. Off to the far end, to measure the travel…"


def no_limits(axis, threshold: int, rep: Optional[LimitFindReport]) -> tuple[str, str]:
    """(status, result) for the popup, of a find that ended with no limits."""
    axis = Axis(int(axis))
    word = axis_word(axis)
    why  = result_of(rep)
    if why == LIMIT_FIND_NO_ROOM:
        # Where a stall called too soon and too short a way look the same.
        lower = ["the find speed"] if rep is not None and rep.result is not None else []
        if axis == Axis.SLIDER:
            lower.append("the end margin")
        also = f" If the {word} did reach both ends, lower {' or '.join(lower)} instead." if lower else ""
        return ("Stopped too soon — no limits.",
                f"With the threshold at {threshold} the mount found hardly any travel between the "
                f"two ends, and cleared the {word} limits. Lower the threshold and try again.{also}")
    if why == LIMIT_FIND_STRAYS:
        return ("Stopped — it kept stalling on the way.",
                f"The threshold ({threshold}) kept tripping where there is no end, so the mount "
                f"stopped and cleared the {word} limits. Lower the threshold and try again. If "
                f"the {word} can only move a short way, lower the find speed instead.")
    if why == LIMIT_FIND_UNSURE:
        return ("Stopped — not sure where the ends are.",
                f"At this speed the threshold ({threshold}) tripped where there is no end, and was "
                f"late where there is one, so the mount cleared the {word} limits. "
                f"{_FASTER.capitalize()}. {_HOW}.")
    if why == LIMIT_FIND_STOPPED:
        return ("Stopped part-way — no limits.",
                f"The mount cannot be sure where the {word} is any more, so it cleared its limits. "
                f"Find them again before using the {word}.")
    return ("Stopped — no end stop found.",
            f"The threshold ({threshold}) never tripped, so the mount stopped and cleared the "
            f"{word} limits. If it ran into its end and kept going, {notice_at_all(axis, rep)} "
            "and try again.")


def no_limits_short(axis, rep: Optional[LimitFindReport]) -> str:
    """The same for the main window's status line."""
    why = result_of(rep)
    return {
        LIMIT_FIND_NO_ROOM: "stopped too soon — limits cleared. Lower the StallGuard threshold.",
        LIMIT_FIND_STRAYS:  "kept stalling on the way — limits cleared. Lower the StallGuard threshold.",
        LIMIT_FIND_UNSURE:  f"not sure where the ends are — limits cleared. {_FASTER.capitalize()}.",
        LIMIT_FIND_STOPPED: "stopped part-way — limits cleared. Find them again before using it.",
    }.get(why, "no end stop found — limits cleared. "
               "If it ran into its end, raise the StallGuard threshold.")
