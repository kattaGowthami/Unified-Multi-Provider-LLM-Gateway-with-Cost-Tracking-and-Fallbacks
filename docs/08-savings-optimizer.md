# 8. Savings optimizer

**The problem:** teams send every request to an expensive model because they can't tell which requests a cheap one
would handle just as well. **The optimizer finds out on real traffic**, moves only the task types where the cheap
model is proven good enough, and moves them back if quality drops.

## Try it (no API keys)

```bash
cd backend
uv run gateway                          # terminal 1
uv run python scripts/demo_savings.py   # terminal 2, then open the Savings page
```

The demo uses mock models, so its answers, prices and savings are **simulated**. The budget model is good at summaries
and translations and bad at maths. You should see the first two move to it while maths stays on the premium model.

## How it works

```mermaid
flowchart LR
    APP[App] --> GW{Gateway}
    GW -- "most requests" --> P[Premium model]
    GW -- "current rollout share" --> C[Cheap model]
    P --> U[Answer to the user]
    C --> U
    U -. "sample, in the background" .-> S[Ask the other model too]
    S --> Q[Compare the two answers]
    Q --> D{Enough evidence?}
    D -- "good enough" --> UP[Next step: 5% → 25% → 100%]
    D -- "too low, or unclear at the limit" --> DOWN[Back to 0%]
```

1. **Sort.** Each request gets a task type from simple keyword rules. Apps can name it with an `x-gateway-task` header,
   which is more reliable. Every task type is tested and rolled out separately.
2. **Compare.** For a sample of requests both models answer. The user gets their answer first and never waits.
3. **Score.** Free exact checks run first (same text, same JSON, invalid JSON, empty answer). Otherwise a judge model
   compares the answers **twice with their order swapped**; if it contradicts itself, the pair counts as a tie.
4. **Decide.** Every `look_every` comparisons, the gateway works out the range the true pass rate lies in. It moves up
   only if the *bottom* of that range reaches `min_pass_rate`, and rolls back if the *top* is below it.
5. **Keep watching.** Each step starts with fresh evidence, and testing continues at 100%.

If the cheap model fails on a live request, the premium model answers instead, and the failure counts against the
cheap one.

## Configuration

```yaml
experiments:
  - name: cheaper-support
    baseline: claude-sonnet     # the model your apps ask for today
    candidate: groq-fast        # the cheaper one to try
    judge: gemini-flash         # ideally neither of the two
    sample_rate: 0.1
```

| Setting | Default | Meaning |
|---|---|---|
| `enabled` | `true` | `false` sends everything to the baseline and stops testing |
| `sample_rate` | `0.1` | share of requests answered by both models |
| `min_pass_rate` | `0.9` | how often the cheap answer must be at least as good |
| `confidence` | `0.95` | how sure to be before moving |
| `look_every` | `25` | comparisons between decisions |
| `max_samples` | `500` | still unproven after this many: stop |
| `rollout` | `[0.05, 0.25, 1.0]` | traffic share at each step |
| `auto_rollout` | `false` | `false`: an admin approves each step up. Rolling back is always automatic |
| `store_text` | `false` | keep prompts and answers, which human review needs |
| `retention_days` | `7` | delete stored text after this |

Changing the models, prices aside, or the rules restarts testing from 0%, because the old evidence no longer applies.

Per request: `x-gateway-task: refunds` names the task type; `x-gateway-optimize: off` skips the optimizer.

## The statistics

**Why not just "92% passed, so move"?** 23 of 25 is 92%, but the true rate could easily be 75%. The gateway uses exact
Clopper-Pearson bounds, so small samples give wide ranges and no decision.

**Why does the range look wider than usual?** Checking again and again gives luck more chances. Look number *k* may only
use `alpha / (k(k+1))` of the 5% error budget. Those shares sum to 5%, so within one round a model below the target has at
most a 5% chance of being promoted, however many looks there are. `test_repeated_looks_keep_the_error_promise` checks
this by simulation. With perfect answers and the defaults, promotion needs 50 comparisons per step.

The guarantee is per round and per task type, assumes comparisons are independent, and is about **the judge's verdicts**.
It is only as good as the judge, which is why the next section matters.

## Can the judge be trusted?

* **Human review:** with `store_text: true`, the Savings page shows pairs without saying which model wrote which, then
  reports how often people agree with the judge and how many bad answers it missed.
* **Benchmark:** `scripts/benchmark.py` grades both models by code on tasks with known answers. With `--judge` it also
  reports how often the judge picks the right side.

```bash
uv run python scripts/benchmark.py --baseline claude-sonnet --candidate groq-fast --judge gemini-flash
```

### First benchmark

Groq, 26 December 2026, `gpt-oss-120b` (baseline) against `gpt-oss-20b` (candidate), low reasoning effort:

| Task | Questions | Baseline correct | Candidate correct | At least as good, 95% interval |
|---|---|---|---|---|
| Classification | 22 | 100% | 100% | 85% to 100% |
| Extraction | 24 | 100% | 100% | 86% to 100% |
| Maths | 22 | 100% | 100% | 85% to 100% |
| Sorting | 24 | 100% | 100% | 86% to 100% |
| **All** | **92** | **100%** | **100%** | **96% to 100%** |

Cost: $0.004392 against $0.003061, which is 30% less, using the prices in `pricing.py`.

What this does and doesn't show:

* 96 questions were planned. 43 calls first failed on rate limits and were asked again; 4 of those then failed on a
  network error and are left out. No answered question was dropped.
* Both models got everything right, so these questions are too easy to show where a small model breaks. The next
  benchmark does.
* The judge was never needed here.
* No single task type has enough questions to clear a 90% target on its own.

### Second benchmark: harder questions, local model

26 December 2026, `gemini-3.5-flash-lite` (baseline) against `qwen2.5:3b` running on a laptop CPU (candidate), 12
questions per task that need several steps (`--hard`):

| Task | Baseline correct | Local model correct | 95% interval |
|---|---|---|---|
| Percentages | 100% | 92% | 62% to 100% |
| Ordering clues | 100% | 50% | 21% to 79% |
| Dates | 100% | 17% | 2% to 48% |
| Following changes to an order | 100% | 0% | 0% to 26% |
| **All (48)** | **100%** | **40%** | **26% to 55%** |

The average hides the point: the same free model is nearly as good at one task and useless at another. That is why the
optimizer decides per task type. The local model also took 15 s per answer, against 4.6 s.

**The judge** (`qwen3.8-27b`) was asked about the 37 pairs that differed under strict grading. It caught 27 of the 29 wrong
answers, called one a tie and gave no readable verdict once. It also rejected 8 answers with the right value; all 8 had
left out the final `ANSWER:` line the question asked for.

Notes: the first grading required that line too and gave the local model 23%. The table counts the value, wherever it
stands. With 12 questions per task the ranges are wide, so percentages is not proven to be good enough.

## How the saving is calculated

```
saved on answers = cost of cheap answers × (premium cost / cheap cost − 1)
net saving       = saved on answers − background calls − judge calls
```

If the cheap model is free, the premium model's average cost per answer is used instead of the ratio.

The cost ratio comes from requests both models answered, so it includes one model writing longer answers. It is an
**estimate**, since the premium model never answered the moved requests. Background calls appear in the logs and spend
under the key name `optimizer`, and are not charged to a team's key.

Testing costs money first and pays back later. With low traffic it may never pay back, and the page will show a
negative number.

## Limits

* Text chat only. Requests with tools, images or `n > 1` skip the optimizer.
* A key that may not use the candidate model is never part of an experiment.
* Background calls send the conversation to the candidate and judge providers. Check that this is allowed for your data.
* Run one gateway process: running comparisons are kept in memory, and those in progress are lost on restart.
* Keyword rules can mix easy and hard requests in one task type. Use `x-gateway-task` for anything important.
