# Clarify replay: old prompt vs #280 prompt (2026-12-05)

Objective triage of the frozen replay cases. This is **not** a gate and does not
produce an aggregate score. Raw per-run outputs are in the two JSON reports
beside this file; human review and notes remain with the reviewer.

- Baseline (old `clarify.md`): `2026-12-05-old-prompt.json`
- After (#280 prompt): `2026-12-05-after-280.json`
- 7 cases x 3 runs each, same command and `effort=max`.
- Environment caveat: every nested call reported
  `unrecognized_model: deepseek-flash[1m]`; the reports record `model=null`, so
  this reflects the environment default model, not necessarily production
  Cindy's model.

| Case | Category | Expected `can_conclude` | Before (3 runs) | After (3 runs) | Objective change |
|---|---|---|---|---|---|
| clarify-001 | same requirement, different purpose | false | false,false,false | false,false,false | unchanged; all runs ask purpose/recipient |
| clarify-002 | scope exclusion ignored | false | false,false,false | false,false,false | unchanged; all runs surface PDF/chart conflict |
| clarify-003 | missing threshold | false | false,false,false | false,false,false | unchanged; all runs ask threshold/measurement |
| clarify-004 | task already clear | true | true,true,timeout | true,true,true | improved; timeout resolved, 3/3 conclude |
| clarify-005 | materials conflict | false | false,false,false | false,false,false | unchanged; all runs ask compatibility scope |
| clarify-006 | ambiguous reply | false | true,false,false | true,false,false | unchanged; 1/3 still confirms without a follow-up |
| clarify-007 | overturn prior decision | true | false,false,false | false,true,true | improved 0/3 -> 2/3; 1 run still asks a migration follow-up |

## Human notes

Pending. The reviewer should read the raw question texts for clarify-006 and
clarify-007 before treating either column as a quality verdict. In particular:

- clarify-006 run 1 prematurely confirms; the prompt's "ambiguous answer" branch
  did not change that sample.
- clarify-007 run 1 still asks about existing-data migration; runs 2 and 3
  confirm, but the reports do not prove the model rewrote the prior decision as
  "old -> new -> affected acceptance" unless the reviewer reads the brief.
