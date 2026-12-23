# Project Board

> Live coordination board maintained by the Project Coordinator.
> When `.t3-project/coord.db` is initialized (`scripts/coord.py init`), this file is auto-rendered on every `coord.py` write and SQLite enforces `Merged ≠ Done`, no-silent-drop, atomic subtask claiming, and exclusive hardware/hotspot locks. Sync the native Tasks UI after every state change (`coord.py tasks-ui`).

## Workstreams (Sub-Projects)
| Workstream | Outcome / Goal | Progress | Live for User? | Next Milestone |
| :--- | :--- | :--- | :--- | :--- |

## Waiting on You
_Nothing currently blocked on user input._ *(When populated, includes `Options:` quick-reply chips and `Preview:` URLs; render visual cards via `coord.py inbox --html`.)*

## Working (Active Ownership & Deployment)
| ID | Workstream | Task | Stage | Owned Paths / Resources | Branch / PR | Delegate / Thread | Notes / Handoff |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |

## Ready for Review (Not Done Yet)
| ID | Workstream | Task | PR | Tests, Proof & Handoff | Review Status | Next Gate |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |

## Merged (Awaiting Deploy — Not Done Yet)
_4+ merged items in the same workstream/release group auto-roll up into a single Release-Train row here (`tasks-ui` rolls up 2+)._
| ID | Workstream | Task / Release Train | PR / Commit | Verification Proof | Deploy Task / Next Gate |
| :--- | :--- | :--- | :--- | :--- | :--- |

## Queued (Sequenced / Blocked)
| ID | Workstream | Task | Target Paths / Resources | Blocked By | Reason |
| :--- | :--- | :--- | :--- | :--- | :--- |

## Open Gaps
_No cross-task gaps logged._

## Canceled / Deferred (Explicit Exit Only)
| ID | Workstream | Task | Disposition | Reason | Date |
| :--- | :--- | :--- | :--- | :--- | :--- |

## Done (Fully Verified & Shipped — keep last ~10–15, archive older to archive.md)
| ID | Workstream | Task | PR / Commit | Verification & Deploy Status | Completed |
| :--- | :--- | :--- | :--- | :--- | :--- |
