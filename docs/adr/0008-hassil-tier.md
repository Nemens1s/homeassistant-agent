# ADR 0008 — HassIL tier matching rules

- Status: accepted · Recorded: 2026-12-09
- Code: `app/intents/*`

## Decision
- Matching (tens of ms on a long miss) and template reloads (JSON parsing) run off the event loop.
- A rule the action cannot take (field on an automation, misspelled script field) never fires — the user would get an error instead of the agent — but still counts for ambiguity. A turned-off automation keeps its rules for ambiguity and never fires.
- INTENT clause: marker, intent name, then `key=value` up to the first word without `=` (HA folds multi-line descriptions). Trailing sentence punctuation isn't part of a value. A malformed clause is stripped wholesale so none reaches Needle; parsing never logs (menu re-read each minute) — the refresh reports problem rules, and logs only when the set changes.
- A room the sentence names is never dropped: a rule without `{area}` applies only when its entity is in that room.
- STT correction: only when close to a known name AND long enough ("all" vs "Hall"). Hassil reports overlapping spans; all must agree, the shortest is replaced, word by word (not by character offset).
- HA names are literal text: template syntax chars are escaped.
- Nothing fires before `set_menu`. A match in flight keeps its old snapshot.
