# Project Board

> Live coordination board maintained by the Project Coordinator.
> INVARIANT: After every edit here, sync the harness's native Tasks UI (mark parallel active tasks `in_progress`, or `[Stage — active]` if limited to one). **Merged ≠ Done**: keep merged changes awaiting deploy in `## Merged (Awaiting Deploy — Not Done Yet)` and `in_progress` in the Tasks UI — NEVER move to `## Done` or mark `done` until deployed and verified live (or `Deploy: N/A`).

## Waiting on You
_Nothing currently blocked on user input._

## Working (Active Ownership & Deployment)
| ID | Task | Stage | Owned Paths / Packages | Branch / PR | Delegate / Thread | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |

## Ready for Review (Not Done Yet)
| ID | Task | PR | Tests & Real-Target Proof | Review Status | Next Gate |
| :--- | :--- | :--- | :--- | :--- | :--- |

## Merged (Awaiting Deploy — Not Done Yet)
| ID | Task | PR / Commit | Verification Proof | Deploy Task / Next Gate |
| :--- | :--- | :--- | :--- | :--- |

## Queued (Sequenced / Blocked)
| ID | Task | Target Paths | Blocked By | Reason |
| :--- | :--- | :--- | :--- | :--- |

## Open Gaps
_No cross-task gaps logged._

## Done (Fully Verified & Shipped)
| ID | Task | PR / Commit | Verification & Deploy Status | Completed |
| :--- | :--- | :--- | :--- | :--- |
