"""Edits to the intent model. Pure: `apply_changes` returns a new, validated model."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from ..domain import (
    Compensation,
    ExceptionRule,
    IntentEntry,
    IntentModel,
    InvariantError,
    Level,
    Ref,
    Vocabulary,
    parse_ref,
    rank,
)


class _Change(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SetLevel(_Change):
    op: Literal["set"] = "set"
    ref: Ref
    from_level: Level | None = None
    to_level: Level

    def summary(self):
        return ("set", self.ref, self.to_level)


class AddEntry(_Change):
    op: Literal["add"] = "add"
    ref: Ref
    level: Level

    def summary(self):
        return ("add", self.ref, self.level)


class DeleteEntry(_Change):
    op: Literal["delete"] = "delete"
    ref: Ref
    from_level: Level | None = None

    def summary(self):
        return ("delete", self.ref)


class AddException(_Change):
    op: Literal["add_exception"] = "add_exception"
    ref: Ref
    when: Ref
    level: Level

    def summary(self):
        return ("add_exception", self.ref, self.when, self.level)


class RemoveException(_Change):
    op: Literal["remove_exception"] = "remove_exception"
    ref: Ref
    when: Ref

    def summary(self):
        return ("remove_exception", self.ref, self.when)


class SetCompensation(_Change):
    """Enable or change the soft salary floor. `floor` may be left for the user to fill in."""

    op: Literal["set_compensation"] = "set_compensation"
    currency: str
    period: Literal["year", "month", "hour"]
    floor: float | None = None

    def summary(self):
        return ("set_compensation",)


EntryChange = SetLevel | AddEntry | DeleteEntry | AddException | RemoveException
Change = Annotated[EntryChange | SetCompensation, Field(discriminator="op")]
CHANGE = TypeAdapter(Change)


def parse_change(data: dict) -> Change:
    try:
        return CHANGE.validate_python(data)
    except ValidationError as error:
        raise InvariantError(str(error)) from error


def target_level(change: Change, intent: IntentModel) -> tuple[int, int] | None:
    """(rank before, rank after) for level-changing edits; None otherwise."""
    if isinstance(change, SetLevel):
        return rank(change.from_level or intent.entry(change.ref).level), rank(change.to_level)
    if isinstance(change, AddEntry):
        return 0, rank(change.level)
    if isinstance(change, DeleteEntry):
        entry = intent.entry(change.ref)
        return rank(entry.level if entry else change.from_level), 0
    return None


def apply_changes(
    intent: IntentModel, changes: list[Change], vocab: Vocabulary, evidence: tuple[str, ...] = ()
) -> IntentModel:
    """Edit a private copy. Cross-key constraints apply to the final state, not intermediate steps."""
    entries = {dimension: dict(keys) for dimension, keys in intent.entries.items()}
    compensation = intent.compensation
    for change in changes:
        if isinstance(change, SetCompensation):
            if change.floor is None:
                raise InvariantError("The salary floor must be chosen by the user before applying")
            compensation = Compensation(currency=change.currency, period=change.period, floor=change.floor)
            continue

        if alias := vocab.alias_of(change.ref):
            raise InvariantError(f"{change.ref} is an alias of {alias}; use the canonical key")
        ref = parse_ref(change.ref)
        group = entries.setdefault(ref.dimension, {})
        updated = _edit_entry(group.get(ref.key), change, vocab, evidence)
        if updated is None:
            del group[ref.key]
            if not group:
                del entries[ref.dimension]
        else:
            group[ref.key] = updated

    try:
        return IntentModel(version=intent.version, entries=entries, compensation=compensation)
    except ValidationError as error:
        raise InvariantError(str(error)) from error


def _edit_entry(
    entry: IntentEntry | None, change: EntryChange, vocab: Vocabulary, evidence: tuple[str, ...]
) -> IntentEntry | None:
    """Validate a single edit against the latest state of its key. Only a deletion returns None."""
    if isinstance(change, AddEntry):
        if entry is not None:
            raise InvariantError(f"{change.ref} already has an entry; change it instead of adding another")
        return IntentEntry.create(change.ref, change.level, evidence=evidence)
    if entry is None:
        raise InvariantError(f"{change.ref} has no entry")

    if isinstance(change, (SetLevel, DeleteEntry)):
        if change.from_level is not None and change.from_level != entry.level:
            raise InvariantError(f"{change.ref} is {entry.level}, not {change.from_level}")
        if isinstance(change, DeleteEntry):
            return None
        if change.to_level == entry.level:
            raise InvariantError(f"{change.ref} is already {entry.level}")
        return _replace(entry, level=change.to_level, evidence=_merge_evidence(entry, evidence))
    return _edit_exception(entry, change, vocab, evidence)


def _merge_evidence(entry: IntentEntry, evidence: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*entry.evidence, *evidence)))


def _edit_exception(
    entry: IntentEntry, change: AddException | RemoveException, vocab: Vocabulary, evidence: tuple[str, ...]
) -> IntentEntry:
    if isinstance(change, AddException):
        if change.when == change.ref or not vocab.has(change.when):
            raise InvariantError(f"Exception condition {change.when} must be another known key")
        rule = ExceptionRule(when=change.when, level=change.level)
        return _replace(entry, exceptions=(*entry.exceptions, rule), evidence=_merge_evidence(entry, evidence))

    kept = tuple(rule for rule in entry.exceptions if rule.when != change.when)
    if len(kept) == len(entry.exceptions):
        raise InvariantError(f"{change.ref} has no exception on {change.when}")
    return _replace(entry, exceptions=kept)


def _replace(entry: IntentEntry, **update) -> IntentEntry:
    try:
        return IntentEntry.model_validate({**entry.model_dump(), **update})
    except ValidationError as error:
        raise InvariantError(str(error)) from error


def change_class(changes: list[Change]) -> int:
    """Structural size: 0 = one key, 1 = several keys, 2 = adds an exception."""
    if any(isinstance(change, AddException) for change in changes):
        return 2
    refs = {change.ref for change in changes if not isinstance(change, SetCompensation)}
    return 1 if len(refs) > 1 else 0


def change_cost(changes: list[Change], intent: IntentModel) -> tuple[int, int]:
    """(number of edits, level steps moved) — smaller is a smaller change."""
    steps = 0
    for change in changes:
        moved = target_level(change, intent)
        if moved:
            steps += abs(moved[1] - moved[0])
    return len(changes), steps
