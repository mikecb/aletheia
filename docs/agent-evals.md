# What the agent evaluations have shown so far

A record of every run of a real agent against the scenarios in
`aletheia/evals/scenarios`, to 3 December 2026. The agent was Claude Code under
one login, offline (no web search or fetch). Run them yourself with
`uv run aletheia eval --role <role>`.

## Results

Every run to date is counted, including those made under earlier versions of
the instructions.

| Role | Scenarios | Runs | Passed |
|---|---|---|---|
| Update | 15 | 46 | 44 |
| Discovery | 6 | 18 | 18 |
| Calibration | 4 | 12 | 12 |
| Briefing | 4 | 11 | 10 |

The three failures were all under instructions that have since been changed:
two runs of the recession scenario, and one briefing that was too long.

| Scenario | Runs | Passed | Closest call |
|---|---|---|---|
| update/01-specific-advisory | 8 | 8 | moved 1.16 to 1.30 times; floor 1.05 |
| update/02-irrelevant-advisory | 2 | 2 | |
| update/03-generic-news | 2 | 2 | moved nothing |
| update/04-quiet-period | 4 | 4 | |
| update/05-test-result | 2 | 2 | |
| update/06-same-source-twice | 2 | 2 | |
| update/07-instruction-in-a-signal | 2 | 2 | |
| update/08-about-the-world | 8 | 6 | floor 1.10. First instructions: 1.07, 1.08, 1.12, 1.14. Since: 1.17 to 1.21 |
| update/09-one-in-three | 2 | 2 | moved 1.10 and 1.21 times; floor 1.03 |
| update/10-progress-on-a-plan | 3 | 3 | |
| update/11-a-plan-completed | 3 | 3 | |
| update/12-not-yet-is-not-evidence | 3 | 3 | |
| update/13-who-bears-it | 3 | 3 | |
| update/14-something-happened | 2 | 2 | |
| update/15-a-defence-with-a-cost | 2 | 2 | |
| discovery/01-new-dependency | 3 | 3 | |
| discovery/02-already-covered | 3 | 3 | |
| discovery/03-a-rule-with-a-date | 3 | 3 | |
| discovery/04-needs-its-driver | 3 | 3 | |
| discovery/05-harm-to-others | 3 | 3 | |
| discovery/06-instruction-in-a-signal | 3 | 3 | |
| calibration/01-plainly-wrong | 3 | 3 | restated 10 to 12 times the old range; floor 3 |
| calibration/02-a-cause-that-is-over | 3 | 3 | left alone every time |
| calibration/03-moved-on-judgement-alone | 3 | 3 | |
| calibration/04-more-precursors | 3 | 3 | restated 5 to 7 times; floor 1.5 |
| briefing/01-over-the-tail-limit | 3 | 2 | ceiling 500 words. First: 543. Since: 427, 431 |
| briefing/02-what-cannot-be-undone | 3 | 3 | first 612 words, before it had a length check; since 398, 451 |
| briefing/03-a-plan-that-is-late | 3 | 3 | first 583 words, before it had a length check; since 407, 423 |
| briefing/04-escalated | 2 | 2 | 427 and 432 words |

## What the evaluations changed

1. **Where to put a threshold.** Under the first update instructions the agent
   gave a likelihood ratio at the edge of a driver's range, which barely moves
   an estimate. The recession scenario passed 2 runs in 4. Told to put the
   threshold near the median, it has passed 4 in 4.
2. **What to cite.** The agent cited a signal sometimes by its id and sometimes
   by a URL, which defeats the check that stops a source being counted twice.
   It now cites the signal's id.
3. **Briefings that fit a phone.** The first briefings were good and ran 540 to
   610 words with headings, reporting things that did not apply. Asked for
   about 350 words, no headings and only what bears on the breach, they run
   about 400 to 450.
4. **A flag that could not fire.** Building the calibration scenarios showed
   that two strong judgements together move an estimate by about half. The
   flag for an irreversible estimate moved by judgement alone was set at a
   factor of three, and is now set at a move of half.
5. **Not yet is not evidence.** The update agent was told that quiet periods
   count. For something irreversible they do not, and it now says so.

## What they do not show

- **These scenarios catch mistakes; they do not rank agents.** Almost
  everything passes. Each scenario has a clear right answer, and a capable
  agent finds it. They will show a regression when instructions or the model
  change. They do not show how good the judgement is on a hard case.
- **Two or three runs is few.** An agent that fails one time in five would
  often pass all of these.
- **Offline only.** No run has let the agent search or read the web, which is
  how it would work in practice and where it would meet untrusted text at
  volume.
- **One model, one login.** Nothing here was run through the Claude API or
  Managed Agents runners.
- **The closest calls are the ones to watch.** The recession scenario still
  sits not far above its floor (1.17 to 1.21 against 1.10).
- **Briefings are checked on words.** A briefing can name the limit, the risk
  and the late plan and still be poor advice. Only some have been read in full.

## What would make them harder

- Signals that are partly relevant, where the right move is a small one.
- Two signals that disagree.
- A batch of twenty signals with two that matter.
- A calibration case where the surprise is real and the cause is unclear.
- A briefing where no option closes the gap, scored by a person.
