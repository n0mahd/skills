# Project Board

> Live coordination board maintained by the Project Coordinator.
> INVARIANT: Every user ask gets a Task ID here before dispatch. Never drop an open Task ID — it may exit only to `## Done` (verified & live-deployed, or `Deploy: N/A`) or `## Canceled / Deferred` (with reason). **Merged ≠ Done**: keep merged changes awaiting deploy in `## Merged (Awaiting Deploy — Not Done Yet)` and `in_progress` in the native Tasks UI. Sync the native Tasks UI after every edit.

## Waiting on You
_Nothing currently blocked on user input._

## Working (Active Ownership & Deployment)
| ID | Task | Stage | Owned Paths / Resources | Branch / PR | Delegate / Thread | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |

## Ready for Review (Not Done Yet)
| ID | Task | PR | Tests & Real-Target Proof | Review Status | Next Gate |
| :--- | :--- | :--- | :--- | :--- | :--- |

## Merged (Awaiting Deploy — Not Done Yet)
| ID | Task | PR / Commit | Verification Proof | Deploy Task / Next Gate |
| :--- | :--- | :--- | :--- | :--- |

## Queued (Sequenced / Blocked)
| ID | Task | Target Paths / Resources | Blocked By | Reason |
| :--- | :--- | :--- | :--- | :--- |

## Open Gaps
_No cross-task gaps logged._

## Canceled / Deferred (Explicit Exit Only)
| ID | Task | Disposition | Reason | Date |
| :--- | :--- | :--- | :--- | :--- |

## Done (Fully Verified & Shipped — keep last ~10–15, archive older to archive.md)
| ID | Task | PR / Commit | Verification & Deploy Status | Completed |
| :--- | :--- | :--- | :--- | :--- |
