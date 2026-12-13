"""Explicit, session-bound v7 decisions. Review never installs or runs a relation."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import os
from typing import Callable, TYPE_CHECKING

from .relation_generator import Candidate, _digest
from .relation_validator import Trial, ValidationError, _state, _verify

if TYPE_CHECKING:
    from .processor import Processor


class ReviewError(ValueError):
    """The supplied decision, identity or trial is not eligible for review."""


@dataclass(frozen=True)
class Review:
    candidate_id: str
    trial_id: str
    decision: str
    reviewer: str

    def to_dict(self) -> dict:
        """Exactly the fields of Master_Dictionary.Review."""
        return {"Candidate_ID": self.candidate_id, "Trial_ID": self.trial_id,
                "Decision": self.decision, "Reviewer": self.reviewer}


@dataclass(frozen=True)
class ReviewResult:
    next_step: str
    review: Review | None = None

    def to_dict(self) -> dict:
        return {"next_step": self.next_step, "review": self.review.to_dict() if self.review else None}


# An embedding host resolves its authenticated, authorized principal, or returns None.
IdentityProvider = Callable[[Candidate, Trial, str], str | None]


def _local_account(candidate: Candidate, trial: Trial, decision: str) -> str:
    """Identify the local process account without accepting a caller-supplied label."""
    if hasattr(os, "geteuid"):
        return f"local:uid:{os.geteuid()}"
    return os.getlogin()


def _identity(processor, candidate, trial, decision):
    provider = processor._reviewer_identity
    if provider is None:
        provider = _local_account
    try:
        name = provider(candidate, trial, decision)
    except Exception as exc:
        raise ReviewError("Could not verify the reviewer identity.") from exc
    if type(name) is not str or not name.strip() or not name.isprintable() or name != name.strip():
        raise ReviewError("No authorized reviewer for this decision.")
    return name


@dataclass(frozen=True)
class _Receipt:
    """Held by the host. Public evidence digests alone cannot establish provenance."""
    digest: str
    state: str
    verdict: Review | None = None


def _remember(processor, candidate, trial):
    processor._review_receipt = _Receipt(
        _digest([asdict(candidate), asdict(trial)]), _state(processor.workspace, []))


def _match(processor, candidate, trial):
    receipt = processor._review_receipt
    if receipt is None:
        raise ReviewError("Validate a relation in this session before reviewing it.")
    if type(candidate) is not Candidate or type(trial) is not Trial:
        raise ReviewError("Expected a candidate and its validation trial.")
    try:
        matches = (receipt.digest == _digest([asdict(candidate), asdict(trial)])
                   and trial.verify_evidence(candidate))
    except (TypeError, ValueError, AttributeError, RecursionError):
        matches = False
    if not matches:
        raise ReviewError("Candidate or evidence does not match the latest trial.")
    return receipt


def _status(processor, candidate, trial, receipt, decision):
    # Section 6 permits discarding even a failed or stale proposal.
    if decision == "Reject":
        return "Rejected"
    try:
        _verify(processor, candidate)
    except ValidationError:
        return "Stale"
    if receipt.state != _state(processor.workspace, []):
        return "Stale"
    if trial.next_step != "Request_Review":
        return "Revise"
    return "Request_Installation"


def review_relation(processor: Processor, candidate: Candidate, trial: Trial,
                    *, decision: str) -> ReviewResult:
    """Record at most one explicit verdict for the latest locally validated trial."""
    if type(decision) is not str or decision not in ("Accept", "Reject"):
        raise ReviewError("Decision must be Accept or Reject.")
    if processor.db.in_transaction:
        raise ReviewError("Finish the current transaction before review.")
    with processor.db:
        processor.db.execute("BEGIN IMMEDIATE")
        receipt = _match(processor, candidate, trial)
        if receipt.verdict is not None:
            raise ReviewError("This trial already has a verdict.")
        reviewer = _identity(processor, candidate, trial, decision)
        if processor._review_receipt is not receipt or not processor.db.in_transaction:
            raise ReviewError("Review session changed during authorization.")
        step = _status(processor, candidate, trial, receipt, decision)
        if step in ("Stale", "Revise"):
            return ReviewResult(step)
        verdict = Review(candidate.candidate_id, trial.trial_id, decision, reviewer)
    processor._review_receipt = replace(receipt, verdict=verdict)
    return ReviewResult(step, verdict)


def verify_for_installation(processor: Processor, candidate: Candidate, trial: Trial, review: Review) -> bool:
    """Check acceptance under the caller's BEGIN IMMEDIATE lock. Does not install."""
    if not processor.db.in_transaction:
        raise ReviewError("Verify the verdict within a locked journal transaction.")
    try:
        receipt = _match(processor, candidate, trial)
        if type(review) is not Review or review.decision != "Accept" or review != receipt.verdict:
            return False
        reviewer = _identity(processor, candidate, trial, review.decision)
        return (reviewer == review.reviewer and processor._review_receipt is receipt
                and processor.db.in_transaction
                and _status(processor, candidate, trial, receipt, review.decision) == "Request_Installation")
    except ReviewError:
        return False
