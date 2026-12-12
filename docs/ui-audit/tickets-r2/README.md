# UI/UX Audit & Visual Polish — Round 2 Tickets

**Parent Tracking Issue:** [#391](https://github.com/sasan-hsn/tutor-booking/issues/391) (Follow-up to [#370](https://github.com/sasan-hsn/tutor-booking/issues/370))  
**Master Specification:** [ui-ux-audit-round-2.md](../../specs/ui-ux-audit-round-2.md)

## Merge Dependency Graph

```text
#392 PR-R2-01 (Foundation: Design System v2, Themes, Topbar & Global Fixes)
  ├──► #393 PR-R2-02 (Unshipped PR-05 Polish, Settings Auto-Scroll & Deactivation UX)
  ├──► #394 PR-R2-03 (Unified Dashboards, Pending Requests Strip & Shared Modals)
  │      ├──► #395 PR-R2-04 (Student Calendar Single Toolbar, Mobile Agenda & Teacher Polish)
  │      └──► #396 PR-R2-05 (Full-Viewport Chat, Quick Message Popover & Rich Notifications)
  ├──► #397 PR-R2-06 (Cal.com-Style Regular Schedule & Full-Day Weekly Overrides)
  └──► #398 PR-R2-07 (Multi-Pack Badge, Browse Packages Modal & Teacher Polish)
```

## Merge Order & Tickets

| Order | PR Key | GitHub Issue | Depends On | Scope | Ticket Spec |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `PR-R2-01` | [#392](https://github.com/sasan-hsn/tutor-booking/issues/392) | None | Design System v2 tokens, `[data-theme]` presets, `tabular-nums` + heading hierarchy, compact topbar & mobile overflow fix, global select/pill/landing/modal polish | [PR-R2-01](./PR-R2-01-design-system-v2-themes-and-global-fixes.md) |
| 2 | `PR-R2-02` | [#393](https://github.com/sasan-hsn/tutor-booking/issues/393) | `#392` | Settings `autofocus` removal (auto-scroll bug), clean deactivation blockers, unshipped PR-05 Top-Up & Checkout polish | [PR-R2-02](./PR-R2-02-pr05-completion-settings-scroll-and-deactivation.md) |
| 3 | `PR-R2-03` | [#394](https://github.com/sasan-hsn/tutor-booking/issues/394) | `#392` | Unified Student & Teacher dashboards (horizontal scroll rows preserved, header CTAs, Pending Requests strip, Teacher Tools removal), shared lesson & star-review modals | [PR-R2-03](./PR-R2-03-dashboards-pending-requests-and-shared-modals.md) |
| 4 | `PR-R2-04` | [#395](https://github.com/sasan-hsn/tutor-booking/issues/395) | `#392`, `#394` | Student Calendar single toolbar, Live Now badge, `<768px` month dots + selected-day Agenda, Teacher Calendar overlapping text fix | [PR-R2-04](./PR-R2-04-student-calendar-redesign-and-teacher-calendar-polish.md) |
| 5 | `PR-R2-05` | [#396](https://github.com/sasan-hsn/tutor-booking/issues/396) | `#392`, `#394` | Full-viewport chat layout, inline system dividers, compact `Next Lesson` bar, Quick Message Popover, rich notifications & relative timestamps | [PR-R2-05](./PR-R2-05-full-viewport-chat-popover-and-rich-notifications.md) |
| 6 | `PR-R2-06` | [#397](https://github.com/sasan-hsn/tutor-booking/issues/397) | `#392` | Cal.com-style horizontal glass Regular Schedule + `Copy to...`, clean full-day vs. custom-hours Weekly Overrides (using existing `WeeklyOverride.is_available=False` slot block) | [PR-R2-06](./PR-R2-06-teacher-availability-and-overrides-glass-redesign.md) |
| 7 | `PR-R2-07` | [#398](https://github.com/sasan-hsn/tutor-booking/issues/398) | `#392` | Multi-pack aggregated credit badge (`X credits left · N packs`), clean `Browse Lesson Packages` modal, dynamic `brand_title` context processor, teacher tables & settings polish | [PR-R2-07](./PR-R2-07-booking-multipack-browse-packages-and-teacher-polish.md) |
