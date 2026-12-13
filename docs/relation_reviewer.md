# Review a validated relation

The [reviewer](../uypocessor/relation_reviewer.py) records an explicit decision about the latest [validation trial](relation_validator.md) in a v7 Open session. The decision covers the exact candidate, fixtures, observations and checks you inspected. Review never calls a model, runs the candidate, installs a declaration or retries the original call.

## Console

Follow the [greenhouse example](relation_validator.md#try-it-in-the-console) through `:validate`. Read the proposed source and the trial evidence. For example, check that the candidate uses the supplied parameters and handles reservoirs with exactly 18 liters and just 17 liters. Those two cases alone would also pass a rule with a hardcoded threshold of 18. If in doubt, run another trial with a different bed count and rate before deciding.

Use **one** of the following commands for the latest trial.

| Command | Result |
| --- | --- |
| `:review Accept` | Request installation if every required check passes and the workspace is current. |
| `:review Reject` | Record a rejection for this trial. A failed or stale trial can still be rejected. |
| `:reject` | Discard the draft and session evidence without issuing a verdict. |
| `:accept` | Apply an ordinary `:ask` proposal only. This cannot install a relation. |

A new validation replaces the prior trial. Each trial can receive one verdict. The console prints the decision and next step as JSON. The review lasts only in the current processor session. A new submission, including a preview, a new draft, revalidation, discard or closing the processor invalidates the session record.

## Python

The following offline example rejects a hardcoded threshold even though it passes both initial cases. Run it from the repository root.

```python
from uypocessor.processor import Processor

with Processor("examples/greenhouse", db=":memory:", language="7.0", mode="Open") as p:
    failure = p.execute("Tank.Can_Water(6, 3)")
    candidate = p.generate_relation(
        failure, intent="Check the requested bed count and rate without consuming water.",
        example="18 liters covers six beds at three liters each.",
        counterexample="17 liters falls short for the same six beds.",
        source="""Relation Irrigation.Reservoir.Can_Water(Beds: Number, Per_Bed: Number) -> Boolean : Read {
            Self.Liters >= 18
        }""",
    )
    trial = p.validate_relation(
        candidate,
        example={"fields": {"Liters": 18}, "args": [6, 3], "expected": True},
        counterexample={"fields": {"Liters": 17}, "args": [6, 3], "expected": False},
    )
    assert trial.next_step == "Request_Review"
    # The source ignores both parameters. Reject this specific trial.
    result = p.review_relation(candidate, trial, decision="Reject")
    assert result.next_step == "Rejected"
    print(result.to_dict())
```

For a draft you have reviewed and want to accept, use `p.review_relation(candidate, trial, decision="Accept")`. Always inspect `result.next_step`.

| Next step | Meaning |
| --- | --- |
| `Request_Installation` | Acceptance recorded. Installation is a separate operation. |
| `Rejected` | Rejection recorded. Revise and validate again to request another decision. |
| `Revise` | A required check failed. No acceptance was issued. |
| `Stale` | The journal, pinned source or workspace context changed. No acceptance was issued. Repeat the lookup and validation against the current project. |

The last two outcomes have `result.review is None`. Otherwise `result.review.to_dict()` supplies the four [master dictionary](master_dictionary_v7.md) fields `Candidate_ID`, `Trial_ID`, `Decision` and `Reviewer`. Missing, altered, foreign or superseded evidence, an invalid decision, a second verdict, or an unavailable reviewer raises `ReviewError`.

## Identity and verification

The local console uses the effective account ID where available and the OS login name otherwise. This identifies the account running the processor. People sharing an account share that identity. The console accepts no typed reviewer label.

For a multi-user application, pass a trusted callback as `Processor(..., reviewer_identity=resolve_reviewer)`. The callback receives `(candidate, trial, decision)` and returns the authenticated user's stable ID if authorized for that decision, or `None` to deny it. It must be a short, read-only check because it runs under the SQLite write lock. An exception or an invalid identity blocks review. Do not derive identity from generated text or user-supplied review JSON.

The processor keeps a digest of the candidate and trial issued in this session, checks each evidence digest and verifies the current workspace before accepting. Recomputing public hashes on edited evidence cannot replace that session record. This assumes a trusted host process. The record is neither a persistent audit log nor a transferable credential.

A future installer must hold a `BEGIN IMMEDIATE` transaction, call `verify_for_installation(processor, candidate, trial, review)` and require a true result before proceeding within the same transaction. The helper rechecks the accepted verdict, current reviewer authorization, evidence, revision and context. The caller is responsible for acquiring the write lock. No installation operation is provided here.

Run the [review tests](../tests/test_relation_reviewer.py) with `python -m unittest discover -s tests -p test_relation_reviewer.py -v`.
