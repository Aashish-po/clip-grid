# ClipGrid golden-set rubric

`rubric_version` 1. Every number the evaluation harness publishes is a
statement about *this* document: a clip is good because the rubric says so,
and changing the rubric means bumping `rubric_version` and re-labelling.

The golden set is `eval/dataset.json`: a list of `GoldenClip` entries (one
labelled window per entry, fields defined in `app/understand/model.py`). The
fixture videos live under `tests/fixtures/` (today: `tests/fixtures/10s.mp4`).

## 1. What a label means

Each entry labels the window `[start, end]` of one video with exactly one of
three labels:

1. **`must_clip`**: a strong moment. If the pipeline returned this window, a
   creator would publish it. Something happens inside it: a payoff, a punch
   line, a reaction, a clutch play, a reveal, a story beat that lands.
2. **`acceptable`**: a defensible moment. A creator might keep it, might not.
   It is coherent and not dead air, but it is not the moment of the video.
3. **`must_not`**: a window that *looks* clippable and is not. Ad reads,
   sponsor overlays, intros and title cards, loading screens, frozen frames,
   a reaction with no setup, a loud noise with nothing to see. These entries
   matter most: they are what makes precision mean anything, so their `why`
   must say what tricked the eye or ear.

## 2. Boundary requirements

4. A window starts at the beginning of a thought: the start of a word, after
   the breath before it. A window ends where the sentence or thought ends, not
   mid-word and not mid-sentence.
5. A boundary within 0.15 s of a word edge is clean. It also needs either a
   silence gap of at least 0.12 s or a sentence-ending word (`brain.sentence_ends`).
   `scripts/eval.py` reports the share of dirty boundaries as `mid_sentence_rate`.
6. Either side of a boundary must not cut a word in half. Cutting into the
   middle of a word is always dirty, whatever the tolerance says.
7. Drop an entry rather than label it when you cannot decide where the thought
   begins or ends: a noisy label is worse than a missing one.

## 3. Dataset rules (enforced by the loader)

8. `end > start`, both in seconds on the source timeline.
9. `vertical` is one of `podcast`, `gameplay`, `vlog`, `talking_head`.
10. `label` is one of `must_clip`, `acceptable`, `must_not`.
11. `id` is unique and never reused, even after an entry is deleted.
12. Two labellings of the same moment of the same video must not disagree:
    overlapping windows with different labels are rejected.
13. The full set has at least 50 entries. A smaller set is a starter set and is
    only valid through the starter check; `scripts/eval.py` says which one it is.

## 4. Inter-annotator agreement

14. At least 10 entries are labelled independently by a second person, without
    seeing the first labels (the double-labelled subset is `eval/agreement.json`).
15. Agreement is Cohen's kappa on the three-way label:
    `po = agree/n`, `pe = sum over classes of (p1_c * p2_c)`,
    `kappa = (po - pe) / (1 - pe)`; `pe == 1` gives 1.0 if all agree else 0.0.
16. A kappa below 0.6 means the rubric is ambiguous: fix the rubric, not the
    labels, then re-label.

## 5. Current state

The committed set is a 12-entry starter set over one 10 s fixture video
(`tests/fixtures/10s.mp4`), labelled from visual and audio evidence by
reasoned judgement: the repository has one short fixture and speech
recognition on it is not guaranteed. Repeating windows to reach 50 would fake
coverage, so the set stays small and honest. The full 50 needs human
labelling of real podcast, gameplay, vlog and talking-head footage (at least
10 per vertical, at least 20 videos), which is a people task, not a code task.

## 6. What looks clippable but is not

17. A loud moment with nothing to see (engine noise, a cough, a door).
18. A reaction with no setup: the payoff clip starts before the joke.
19. A sponsor read or an overlay that fills the frame.
20. A loading screen, a menu, a frozen frame, a transition.
21. A game highlight where the player is not the one who did it.
