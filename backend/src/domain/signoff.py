"""Shift sign-off verification of replica reports against the original schedule.

Each workstation clock deviates from the replay origin by one unknown value
inside its declared range, and every timestamp reported by that workstation
shares the deviation: reported = true + deviation. A report is signable only
when submission dependencies, workstation occupancy and the shift deadline
hold for every possible deviation. Each rule is linear in the deviations, so
checking the corner that breaks it first is exact, not conservative.
"""

from collections import defaultdict

from pydantic import Field, model_validator

from .dependencies import build
from .inputs import Code, Payload, StrictRecord


CLOCK_LIMIT_MS = 180_000_000


class SkewWindow(StrictRecord):
    """Inclusive deviation range of one workstation clock."""

    min_ms: int = Field(ge=-CLOCK_LIMIT_MS, le=CLOCK_LIMIT_MS)
    max_ms: int = Field(ge=-CLOCK_LIMIT_MS, le=CLOCK_LIMIT_MS)

    @model_validator(mode="after")
    def ordered(self):
        if self.min_ms > self.max_ms:
            raise ValueError("min_ms must not exceed max_ms")
        return self


class ReportEntry(StrictRecord):
    sequence_number: int = Field(ge=1, le=1_000_000)
    workstation: Code
    start_ms: int = Field(ge=0, le=CLOCK_LIMIT_MS)
    submit_ms: int = Field(ge=0, le=CLOCK_LIMIT_MS)


class ReplicaReport(StrictRecord):
    """Start and submit timestamps reported back by replica workstations."""

    clock_skew_ms: dict[Code, SkewWindow] = Field(min_length=1, max_length=16)
    entries: list[ReportEntry] = Field(min_length=1, max_length=250)

    @model_validator(mode="after")
    def workstations_consistent(self):
        used = {entry.workstation for entry in self.entries}
        if set(self.clock_skew_ms) != used:
            raise ValueError("declare clock_skew_ms for exactly the workstations used in entries")
        return self


def _reason(kind: str, message: str, **detail) -> dict:
    return {"kind": kind, "message": message, **detail}


def reconcile(schedule: Payload, report: ReplicaReport) -> list[dict]:
    """Match reported entries against the scheduled transactions."""
    scheduled = {transaction.sequence_number for transaction in schedule.transactions}
    seen: set[int] = set()
    duplicated: set[int] = set()
    for entry in report.entries:
        if entry.sequence_number in seen:
            duplicated.add(entry.sequence_number)
        seen.add(entry.sequence_number)
    reasons = []
    missing = sorted(scheduled - seen)
    if missing:
        reasons.append(_reason(
            "missing_report", "Scheduled transactions have no report", sequences=missing,
        ))
    if duplicated:
        reasons.append(_reason(
            "crossed_order", "Transactions reported more than once", sequences=sorted(duplicated),
        ))
    stray = sorted(seen - scheduled)
    if stray:
        reasons.append(_reason(
            "crossed_order", "Reported transactions are not in the original schedule",
            sequences=stray,
        ))
    return reasons


def _prefix_worst(entries, skew, base, prefix, workstation):
    """Worst committed-prefix predecessor per deviation class.

    Returns (same_workstation, other_workstation) pairs of (worst-case true
    submit, sequence). Entries on the target's own workstation share its
    deviation, so their worst case is the raw reported submit; entries on
    other workstations are worst when their clock deviation is minimal.
    """
    same = other = None
    for sequence in range(base + 1, prefix + 1):
        entry = entries[sequence]
        if entry.workstation == workstation:
            bound = entry.submit_ms
            if same is None or bound > same[0]:
                same = (bound, sequence)
        else:
            bound = entry.submit_ms - skew[entry.workstation].min_ms
            if other is None or bound > other[0]:
                other = (bound, sequence)
    return same, other


def _dependencies(schedule: Payload, entries, skew) -> list[dict]:
    reasons = []
    for node in build(schedule.transactions, schedule.baseline_sequence):
        sequence = node.transaction.sequence_number
        target = entries[sequence]
        earliest_start = target.start_ms - skew[target.workstation].max_ms
        same, other = _prefix_worst(
            entries, skew, schedule.baseline_sequence, node.clock_prefix, target.workstation,
        )
        if same is not None and same[0] > target.start_ms:
            reasons.append(_reason(
                "dependency",
                "Submission dependency can break: a predecessor may submit after this start",
                predecessor=same[1], successor=sequence,
            ))
        if other is not None and other[0] > earliest_start:
            reasons.append(_reason(
                "dependency",
                "Submission dependency can break: a predecessor may submit after this start",
                predecessor=other[1], successor=sequence,
            ))
        for account, predecessor in sorted(node.resource_edges.items()):
            if predecessor <= node.clock_prefix:
                continue  # already covered by the committed-prefix check
            entry = entries[predecessor]
            if entry.workstation == target.workstation:
                broken = entry.submit_ms > target.start_ms
            else:
                broken = entry.submit_ms - skew[entry.workstation].min_ms > earliest_start
            if broken:
                reasons.append(_reason(
                    "dependency",
                    "Submission dependency can break: a predecessor may submit after this start",
                    predecessor=predecessor, successor=sequence, account=account,
                ))
    return reasons


def _occupancy(report: ReplicaReport) -> list[dict]:
    """Workstations are occupied from start to submit; shared deviations cancel."""
    reasons = []
    lines: dict[str, list[ReportEntry]] = defaultdict(list)
    for entry in report.entries:
        lines[entry.workstation].append(entry)
    for workstation in sorted(lines):
        line = sorted(
            lines[workstation],
            key=lambda entry: (entry.start_ms, entry.submit_ms, entry.sequence_number),
        )
        for entry in line:
            if entry.start_ms > entry.submit_ms:
                reasons.append(_reason(
                    "occupancy", "Reported start is after the submit",
                    workstation=workstation, sequences=[entry.sequence_number],
                ))
        for earlier, later in zip(line, line[1:]):
            if earlier.submit_ms > later.start_ms:
                reasons.append(_reason(
                    "occupancy",
                    "Workstation is occupied from start to submit and intervals overlap",
                    workstation=workstation,
                    sequences=[earlier.sequence_number, later.sequence_number],
                ))
    return reasons


def _deadline(schedule: Payload, report: ReplicaReport, skew) -> list[dict]:
    reasons = []
    for entry in report.entries:
        worst_submit = entry.submit_ms - skew[entry.workstation].min_ms
        if worst_submit > schedule.window_ms:
            reasons.append(_reason(
                "deadline", "Shift deadline can be exceeded under the clock deviation",
                sequence=entry.sequence_number, workstation=entry.workstation,
                worst_submit_ms=worst_submit, window_ms=schedule.window_ms,
            ))
    return reasons


def verify(schedule: Payload, report: ReplicaReport) -> list[dict]:
    """Reasons the report cannot be signed; an empty list means it is signable."""
    reasons = reconcile(schedule, report)
    if reasons:
        return reasons
    skew = report.clock_skew_ms
    entries = {entry.sequence_number: entry for entry in report.entries}
    return [
        *_dependencies(schedule, entries, skew),
        *_occupancy(report),
        *_deadline(schedule, report, skew),
    ]
