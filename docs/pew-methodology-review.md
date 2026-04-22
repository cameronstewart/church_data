# Pew Research "Digital Pulpit" methodology review

**Source:** <https://www.pewresearch.org/religion/2021/07/08/methodology-40-4/>

**Reviewed:** 2026-04-21

This note captures what is transferable (and what is not) from Pew
Research Center's 2020 US sermon-content study into the Australian
Church Data project. Pew's pipeline is a near-parallel of the pipeline
being built here, which makes their published methodology a useful
baseline.

## Study at a glance

| Dimension | Pew "Digital Pulpit" (2021) |
| --- | --- |
| Country | United States |
| Topic focus | 2020 US election, COVID-19, racism in sermon content |
| Delivery window | Sermons preached 31 Aug - 8 Nov 2020 |
| Collection window | 12 Nov - 21 Dec 2020 |
| Final sermon sample | 12,832 sermons |
| Final congregation sample | 2,146 churches |
| Universe | 478,699 churches identified; 19,085 after matching |
| Source of universe | Google Places API |
| Source of denomination labels | InfoGroup commercial database (539,778 congregations) |
| Transcription | AWS Transcribe |
| Classifiers used | Linear SVM (page identification), Random Forest (church matching), XGBoost (sermon validation), DistilBERT (topic classification) |
| Stratification | Seven strata: Catholic, Historically Black Protestant, Mainline Protestant, Evangelical Protestant, Unclassifiable, Not matched to InfoGroup, Other |
| Weighting | Post-stratification weights to reflect prevalence in the original universe |

## Pipeline comparison

| Stage | Pew | Church Data |
| --- | --- | --- |
| Universe discovery | Google Places API | `discovery/osm.py` (OSM) + `discovery/acnc.py` (ACNC register) |
| Denomination labelling | InfoGroup commercial lookup | `discovery/directory_crawler.py` (state/denominational directories) + ACNC main-activity field |
| Web discovery of sermons | Website scrape via LinearSVC page classifier | `ingest/rss.py` (RSS/podcast feed harvesting); page-level sermon discovery is not yet built |
| Audio to text | AWS Transcribe | Phase 2 - not yet selected; `transcribe` skill references local Whisper |
| Sermon validity filter | XGBoost binary classifier on labelled set | Phase 2 - not yet built |
| Topic tagging | DistilBERT fine-tuned on hand-labelled sermons | Phase 2 - not yet built |
| Stratification / weighting | Seven-way stratum + post-strat weights | Phase 2 - no stratification yet; flat pull from RSS feeds in seed list |

## Transferable ideas (keep)

- **Stratify before sampling.** Pew's stratified design means minority
  traditions remain representable even though they are small. This
  project already has the raw inputs to do the same once a tradition
  map exists (see `data/seeds/denomination_traditions.yml`).
- **Publish the taxonomy as an artefact.** Pew made their
  denomination-to-tradition mapping an explicit appendix. Shipping it
  as a checked-in YAML file (rather than hard-coded logic) lets
  dashboards, downstream users, and reviewers inspect and challenge
  the classification.
- **One classifier per decision, with a labelled holdout each.** Pew
  split the pipeline into distinct supervised problems (is-this-a-
  sermon-page, does-this-match-a-congregation, is-this-transcript-
  valid, what-topic-is-this) rather than one end-to-end model. That
  isolates error sources and makes each step replaceable.
- **DistilBERT as the default topic classifier.** It is cheap to run,
  well-documented, and Pew's precision/recall numbers were defensible
  on a ~1,000-sermon labelled set. Reasonable starting point unless a
  cheaper or stronger baseline emerges.
- **Document the sample-frame bias in publication.** Pew was explicit
  that churches posting sermons online skew larger, wealthier, more
  urban. This project has the same bias and should carry the same
  caveat on any dashboard that aggregates to population-level claims.

## Divergences (reject or adapt)

- **InfoGroup -> ACNC + directory crawl.** Pew paid for a commercial
  US religious-congregations dataset; AU has no equivalent commercial
  register, but the ACNC register (~10k religious charities) plus the
  denominational directory crawl already in place are a close-enough
  substitute and are open data.
- **Historically Black Protestant stratum -> Migrant Pentecostal.** The
  US racial-tradition category has no direct AU analog. The nearest
  functional equivalent (churches whose congregations are predominantly
  drawn from recent immigrant communities and whose preaching culture
  diverges meaningfully from the Anglo mainline) is the African-
  diaspora Pentecostal network: RCCG, Winners Chapel, MFM, Christ
  Apostolic Church. An additional `Migrant Protestant` bucket captures
  Chinese and Korean networks that sit outside the Pentecostal frame.
- **Evangelical vs. Mainline at diocese level, not denomination.** Pew
  resolves Evangelical / Mainline by denominational affiliation (SBC
  vs. UMC, etc.). In AU, the defining split within the largest
  Protestant body - Anglicanism - runs *within* the denomination: the
  Diocese of Sydney is firmly Evangelical, while most other Anglican
  dioceses sit in a Mainline position. The tradition map handles this
  via a `(denomination, diocese)` override rather than a flat mapping.
- **Transcription vendor.** AWS Transcribe is defensible but not the
  only option; for AU the `transcribe` skill already wires up local
  Whisper, which is cheaper and keeps audio on-premise. AWS is worth
  keeping as a fallback for very long-form audio where local compute
  is the bottleneck.

## Open questions for Phase 2

These questions are intentionally not answered here; they belong in the
Phase 2 methodology checklist (`docs/phase-2-methodology-checklist.md`).

- What is the target Phase 2 sample size, and how is the labelling
  budget split between sermon validity, topic classification, and
  church matching?
- Is local Whisper sufficient for the entire Phase 2 corpus, or is a
  hybrid local / AWS Transcribe pipeline warranted?
- Which topic list should the topic classifier be trained against
  (referendum, bushfires, cost of living, Indigenous reconciliation,
  etc.)?
- How are churches without a directory-assigned denomination (e.g.
  Non-denominational, or those only present via ACNC) allocated to a
  tradition for stratification?
- What is the bias statement that will accompany the dashboard, and
  where does it sit so it is visible to viewers who only read one tile?
