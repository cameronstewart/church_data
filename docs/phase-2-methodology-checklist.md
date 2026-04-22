# Phase 2 methodology checklist

Decision log for the Phase 2 sermon-content pipeline (audio
transcription, validity filtering, topic classification, stratified
reporting). Each entry cites the Pew Research "Digital Pulpit"
precedent and records the recommended AU choice; confirm or override
per item before Phase 2 implementation begins.

Companion document: `docs/pew-methodology-review.md`.

## 1. Sampling strategy

- [ ] **Unit of stratification.** Stratify by *tradition* (from
  `data/seeds/denomination_traditions.yml`) rather than by raw
  denomination. Avoids over-weighting the many Catholic directory
  rows and gives minority traditions a reserved slot.
- [ ] **Per-stratum sample cap.** Pew sampled up to 2,428 records per
  stratum and took all available for the smallest. Recommendation:
  cap per tradition at the minimum of (available, 500 churches) for
  the first AU run; revisit once the crawler coverage stabilises.
- [ ] **Oversample minority traditions.** Migrant Pentecostal,
  Eastern Catholic, Anabaptist, Adventist will be small. Pull 100%
  of what is available for these rather than a proportional slice.
- [ ] **Weight back for population-level claims.** When reporting
  prevalence across all AU churches (not within a tradition), apply
  post-stratification weights reflecting each tradition's share of
  the universe (ACNC religious-charity counts or ABS Census 2021
  affiliation as denominator candidates).

## 2. Transcription

- [ ] **Primary vendor.** Local Whisper (already referenced by the
  `transcribe` skill). Cheaper, keeps audio on-premise, adequate
  quality on AU-accented speech.
- [ ] **Fallback.** AWS Transcribe for audio files longer than a
  chosen threshold (60 min?) where local compute becomes the
  bottleneck. Pew used AWS Transcribe end-to-end.
- [ ] **Model size.** Whisper `large-v3` for the first pass;
  benchmark `medium` on a 50-sermon validation set and switch down
  if the quality gap is acceptable.
- [ ] **Language hint.** Force `en-AU` on the Whisper call to reduce
  US-spelling substitutions that would confuse downstream keyword
  filters.

## 3. Sermon validity filter

- [ ] **Analogue to Pew's XGBoost step.** Before topic-tagging,
  filter out non-sermon content: announcements, music-only tracks,
  kids programs, service recordings without preaching. Pew trained
  an XGBoost binary classifier on hand-labelled transcripts.
- [ ] **Labelled set size.** Budget ~500 hand-labelled transcripts
  (positive + negative). Smaller than Pew's ~1,000 but sufficient
  for a binary classifier on well-separated classes.
- [ ] **Features.** Start with simple features (duration, text
  length, presence of scripture references, ratio of first-person
  singular pronouns) before reaching for sentence-transformer
  embeddings.

## 4. Church-to-register matching

- [ ] **Analogue to Pew's InfoGroup RandomForest match.** Fuzzy-match
  every directory-crawled church against the ACNC religious-charity
  register to attach ABN, size, and reporting history.
- [ ] **Matching features.** Name (token-set ratio), postcode
  (exact), website domain (exact or eTLD+1), state. A two-stage
  approach (blocking on postcode, scoring within the block) will be
  fast enough to run over the full universe.
- [ ] **Reuse existing code.** Any matching utility already present
  in `src/church_data/discovery/acnc.py` or `discovery/dedup.py` is
  the starting point - avoid a from-scratch implementation.
- [ ] **Persist unmatched.** Churches with no ACNC match still
  belong in the sample; flag them as `acnc_match: none` rather than
  dropping them, and allow `Unclassifiable` as a valid tradition
  fallthrough.

## 5. Topic classification

- [ ] **Architecture.** DistilBERT fine-tuned on hand-labelled
  sermons, matching Pew. Replace only if a strong benchmark shows
  an alternative (sentence-transformers + logistic regression,
  small open-weight LLM zero-shot) outperforms on AU text.
- [ ] **Topic list - first pass.** Confirm a closed label set before
  labelling begins. Candidate topics (to be reviewed):
  - Referendum / Indigenous reconciliation
  - Cost of living / housing
  - Bushfires, floods, other AU natural-disaster response
  - International conflict (Ukraine, Israel/Gaza, etc.)
  - Gender, sexuality, marriage
  - Evangelism, mission, church planting
  - Bible exposition (with book tag)
  - Liturgical-calendar content (Lent, Advent, Easter, Christmas)
  - None of the above / pastoral general
- [ ] **Multi-label.** A sermon can carry more than one tag. Train a
  multi-label classifier (sigmoid head, per-label threshold).
- [ ] **Labelled set size.** Budget ~1,000 sermons (Pew's floor).
  Oversample within each candidate topic to ensure minimum positives
  per label.

## 6. Validation and reporting

- [ ] **Per-classifier holdout.** Reserve ~20% of the labelled set
  for each classifier. Report precision / recall / F1 per label.
- [ ] **Error bars on dashboard tiles.** Every aggregate visible to
  viewers must carry the confidence interval implied by the
  classifier's precision/recall on the holdout. Pew was good at
  this; no tile should imply a point-estimate it cannot back.
- [ ] **Inter-rater reliability.** If more than one labeller is
  used, publish Cohen's kappa on a shared subsample and require
  re-labelling if it drops below an agreed threshold.

## 7. Bias acknowledgement

- [ ] **Selection bias statement.** Churches publishing sermons
  online skew larger, wealthier, more urban, and more tech-forward.
  Every public output (dashboard, memo, blog post) must carry this
  caveat in a place the user cannot miss.
- [ ] **Tradition-specific skew.** Pentecostal networks publish
  sermon audio at much higher rates than liturgical traditions
  (Catholic, Orthodox). Any cross-tradition comparison must either
  weight or explicitly disclaim this.
- [ ] **AU vs. US contrast.** Where a pattern looks striking,
  caveat that Pew's findings were US-specific and AU replication
  has not been validated.

## 8. Deliverables gating Phase 2 kick-off

- [ ] Topic list (section 5) locked.
- [ ] Transcription pipeline end-to-end tested on 10 sermons.
- [ ] Validity-filter training set labelled (500 transcripts).
- [ ] Tradition map (`data/seeds/denomination_traditions.yml`) has
  zero `Unclassifiable` rows among the top 50 churches by feed
  volume.
- [ ] Dashboard bias-statement copy drafted and reviewed.
