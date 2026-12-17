# Claim Intake

**Streaming identity resolution and fraud screening for claims intake, on fully synthetic data.**

Claims arrive as a stream. Each one is compared with everyone already on file. Clear repeats are linked
automatically, clear strangers are left alone, and the uncertain ones go to a person, on a review screen that
shows the two records side by side. Shared payout accounts, phones and addresses across unrelated surnames are
flagged as possible organised fraud.

**[Try the review desk in your browser](https://huggingface.co/spaces/ASokirka/claim-intake)** (a read-only snapshot of one run)

![The review desk](docs/review-desk.jpg)

> Every person in this project is invented by a generator in this repository. Phone numbers use the 555-01xx
> range reserved for fiction and emails use `example.*` domains. No real claimant data is used anywhere.

## Why it is built this way

In claims administration the two expensive mistakes are opposite: paying one person twice, and merging two
different people into one. A single "match score cutoff" cannot avoid both. So the system makes three kinds of
decision and measures each:

| Decision | When | Who decides |
|---|---|---|
| **Link** | the score is high enough that 99.5% of such links are right | the system |
| **Ask** | anything in between | a reviewer |
| **Keep apart** | the score is low enough that at most 1% of true repeats fall here | the system |

Both lines are chosen on a validation set, never by hand, and are stored with the model in
[`claim_intake/model.json`](claim_intake/model.json).

## Measured results

A stream the model never saw (seed 101, 5,000 invented people) through the real worker and a real PostgreSQL.
Reproduce with `python -m claim_intake.evaluate`; the full output is in [`docs/results.json`](docs/results.json).

| | Result |
|---|---|
| Messages in | 6,915 claims + 68 redelivered copies + 36 broken messages |
| Claims stored | 6,915 exactly: nothing lost, nothing counted twice |
| Broken messages set aside with a reason | 36 of 36 |
| Throughput, one worker, laptop | about 1,150 messages per second |
| **Automatic links that are correct** | **99.7%** (1,088 of 1,091 pairs) |
| True repeats found with no person involved | 53.6% (1,088 of 2,030 pairs) |
| Questions sent to the review queue | 924 |
| True repeats found after the queue is answered correctly | **98.1%** (1,991 of 2,030), at 99.8% precision |
| Fraud-ring claims flagged | 88.3% (219 of 248), with 75.8% of flagged claims truly in a ring |

### What these numbers do not hide

- **Only about half of the repeats link automatically, on purpose.** The data includes twins at one address
  with near-identical first names, fathers and sons with the same name, and people who alter their own details
  to claim twice. From these fields a twin pair and a typo look the same. The table below is the price list,
  measured on validation. This project pays for 99.5%; a lower bar would link far more and would merge
  different people more often.

  | Precision required of automatic links | Share of true repeats linked automatically |
  |---|---|
  | 99.9% | 41% |
  | **99.5% (used)** | **55%** |
  | 99.0% | 59% |
  | 98.5% | 85% |
  | 98.0% | 92% |

- **A gradient-boosted model hit the same ceiling** as the logistic regression, so the simpler one is used:
  its weights are readable and every review item shows which fields pushed the score up or down.
- **"After review" assumes a reviewer who is always right.** It is the ceiling, not a forecast.
- **39 true pairs are still missed** after review: mostly pairs that share no lookup key at all, or score
  below the review line.
- **The fraud rule is deliberately simple** (distinct surnames per shared value). A quarter of its flags are
  not rings: unrelated people who really do share an address, such as an apartment block.
- **The data is synthetic.** The numbers show the method works and is honestly measured. They are not a claim
  about any real population.

## How it works

```
producer ──▶ claims.submitted ──▶ resolver ──▶ PostgreSQL ◀── API + review desk
             (Redpanda / Kafka)      │
                                     ├──▶ claims.decided
                                     └──▶ claims.dead-letter
```

1. **Normalize** ([`normalize.py`](claim_intake/normalize.py)): one form for names, dates, phones, addresses.
   Unusable claims are rejected with a reason.
2. **Block**: each claim gets lookup keys (name sound + birth year, birth date + initial, phone, email,
   account, address…), so a new claim is compared with a few dozen candidates instead of everyone. Blocking
   keeps 99.3% of true pairs on the test world.
3. **Score** ([`features.py`](claim_intake/features.py)): 22 comparison features into a logistic regression,
   stored as plain JSON, so serving needs no ML library.
4. **Decide and store** ([`store.py`](claim_intake/store.py)): the claim, its person, its questions and its
   lookup keys are written in one transaction.
5. **Review** ([`api.py`](claim_intake/api.py), [`web/index.html`](web/index.html)): "same person" merges the
   two records and closes every other question the merge has answered.

**Delivery guarantee.** The worker commits its position in the stream only after the database transaction
succeeds. If it crashes in between, the claim is delivered again and recognised as already stored. Tests cover
exactly this crash, and the CI job restarts the resolver mid-run and checks the counts again.

## Run it

**With Docker** (Redpanda, PostgreSQL, resolver, API):

```bash
docker compose up --build
# open http://localhost:8088
```

**Without Docker** (embedded PostgreSQL and an in-memory stream, same worker and API):

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m claim_intake.demo                        # open http://127.0.0.1:8088
```

**Tests and measurements:**

```bash
pytest -q                          # 36 tests, against a real PostgreSQL
python -m claim_intake.train       # retrain, re-pick both thresholds, rewrite model.json
python -m claim_intake.evaluate    # rerun the table above
```

The browser demo is built by `python scripts/build_space.py`.

CI runs the tests against a PostgreSQL service, then starts the whole Docker stack and drives it from the
outside with [`scripts/smoke.py`](scripts/smoke.py).

## Limits

- One partition and one resolver: claims are resolved in arrival order. Scaling out would need partitioning by
  blocking key and a way to reconcile people who span partitions.
- Entities only merge, and only through review. There is no "split" when a wrong automatic link is found.
- The review desk has no login and no audit trail of who decided what. A real one needs both.
- Thresholds are fitted to the generator. Real data would need its own labelled sample.

## License

MIT
