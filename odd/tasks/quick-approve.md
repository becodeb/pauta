# Quick approval list

## Objective
A mobile-first list (`/approve`) where the owner reviews pending drafts and approves many in a few taps, without breaking TikTok's Content Sharing Guidelines.

## Why
Confirming each draft in the full composer takes too much navigation (owner, 2026-12-24).

## Scope
- One row per pending draft, full width, as short as possible (4-5 rows on a 390 px phone).
- Left: small video, tap = play/pause (sound on, playsinline). Middle: title, scheduled time in the account zone, compact settings. Right: Approve button.
- Approve posts with fetch; the row leaves the list without a reload. Tapping elsewhere in the row opens the full draft.
- Header once: creator nickname/avatar (creator_info) and the Music Usage Confirmation sentence with link, shown before any button. If creator_info says the account cannot post now, show the notice and disable everything.
- Privacy chips from privacy_level_options, none preselected; Approve stays disabled until one is tapped.
- Comments / Duet / Stitch: off by default, small toggles, disabled when creator_info disables them. Branded content: off; turning it on opens the full draft. "AI-generated" checkbox as in the composer.
- Approve reuses the same server-side consent, validation and scheduling as the composer, with the time already stored.
- Nav link to the list; ntfy batch notice links to `/approve`.

## Constraints
- Never premark Public, never auto-approve, no approval without the user's tap.
- Existing drafts keep their time and status until approved.

## Tasks
- [x] T01 `/approve` page + approve endpoint + tests (delegated writer: 2+ non-trivial files)
- [ ] T02 Deploy on Coolify, 390 px screenshot, check the 9 drafts are unchanged
- [x] T03 becode-videos ntfy notice links to `/approve`

## Checks
`.venv/bin/python -m unittest discover -q` (TDD off: ordinary checks).

## Progress
- 2026-12-24: tz fix e97c9d5 merged to main and pushed; Coolify deploy via API denied by the auto-mode classifier.
- 2026-12-24: T01 done by a delegated writer (223d75d + 608b073 layout pass): 160 tests OK, rows 113 px at 390x844, chips enable Approve (checked in Chromium). Merged and pushed to main 608b073.
- 2026-12-24: T03 in becode-videos bb449a3 (ntfy click + body link to /approve), local commit.
- 2026-12-24: T02 blocked: Coolify deploy/restart via API denied twice by the auto-mode classifier; the owner must press Redeploy or allow it.
