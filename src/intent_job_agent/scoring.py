"""Deterministic scoring of a job against the intent model. The model never scores."""

from dataclasses import dataclass

from .config import Settings
from .domain import IntentModel, Level, Salary, expand, parse_ref


@dataclass(frozen=True)
class ScoreResult:
    excluded: bool
    score: float
    excluded_by: tuple[str, ...] = ()
    contributions: tuple[tuple[str, Level, float], ...] = ()
    below_salary_floor: bool = False


def effective_level(intent: IntentModel, ref: str, expanded: set[str]) -> Level:
    """Entry level at `ref`, replaced by the first exception whose condition the job meets."""
    entry = intent.entry(ref)
    for rule in entry.exceptions:
        if rule.when in expanded:
            return rule.level
    return entry.level


def score_job(intent: IntentModel, tags: list[str], salary: Salary | None, settings: Settings) -> ScoreResult:
    expanded = expand(tags)
    excluded_by = []
    required: dict[str, set[str]] = {}
    for ref, entry in intent.iter_entries():
        if entry.level == Level.exclude and ref in expanded:
            excluded_by.append(ref)
        elif entry.level == Level.require:
            required.setdefault(parse_ref(ref).dimension, set()).add(ref)
    # Requires within one dimension are alternatives (OR); dimensions combine with AND.
    for refs in required.values():
        if not refs & expanded:
            excluded_by.extend(sorted(refs))

    points = settings.scoring.level_points
    contributions = []
    open_to = required.get("location")  # with location requires, only the places they allow can be taken
    neutral_place = False  # a place that can be taken and that no soft entry governs is worth 0
    for tag in dict.fromkeys(tags):
        parsed = parse_ref(tag)
        if parsed.dimension == "location" and open_to and not {tag, parsed.parent} & open_to:
            continue
        governing = intent.governing(tag)  # location: only the most specific entry counts
        level = effective_level(intent, governing[0], expanded) if governing else None
        if level is not None and not level.hard:
            contributions.append((governing[0], level, points[level.value]))
        elif parsed.dimension == "location":
            neutral_place = True
    # A posting offered in several places is taken in one of them: location counts once, by its best place.
    places = [i for i, (ref, _, _) in enumerate(contributions) if parse_ref(ref).dimension == "location"]
    if places:
        best = max(places, key=lambda i: contributions[i][2])
        keep = None if neutral_place and contributions[best][2] < 0 else best
        contributions = [item for i, item in enumerate(contributions) if i == keep or i not in places]
    score = sum(value for _, _, value in contributions)
    below_floor = False

    comp = intent.compensation
    if comp and salary and (salary.currency, salary.period) == (comp.currency, comp.period):
        first, second = (
            (salary.max, salary.min) if settings.scoring.salary_compare == "max" else (salary.min, salary.max)
        )
        value = first if first is not None else second
        if value is not None and value < comp.floor:
            score -= settings.scoring.salary_below_floor_penalty
            below_floor = True
    return ScoreResult(bool(excluded_by), score, tuple(excluded_by), tuple(contributions), below_floor)


def is_recommended(result: ScoreResult, settings: Settings) -> bool:
    return not result.excluded and result.score >= settings.scoring.recommend_threshold


def entry_sign(intent: IntentModel, tag: str, tags: list[str]) -> int:
    """Direction (+1/-1/0) of the entry governing `tag` for a job with `tags`."""
    governing = intent.governing(tag)
    if governing is None:
        return 0
    level = effective_level(intent, governing[0], expand(tags))
    return (level.rank > 0) - (level.rank < 0)
