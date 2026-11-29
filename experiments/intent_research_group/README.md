# Short probe of requirement extraction and omission detection

The [brief](brief.txt) describes one motion-capture session. It introduces three named owners, two email deadlines, a receipt that must identify the exact message, and a personal statement due from the archivist. The [reference intent](reference-intent.json) and [scenario draft](draft.json) were fixed before any model call. Only synthetic records are used. One brief can expose an error; it cannot establish a general success rate.

## Questions and scoring

1. **Author.** Give only the brief, participant count, production system prompt, response schema and native event vocabulary to the extraction model. Inspect the raw reply and record the requirement or step ID for each item below. Any missing material item, changed participant, weaker rule or invented blocking constraint prevents a complete result. A schema failure or truncated reply is an unusable response. Keep it as such.
2. **Critic.** Give the original brief, the same executable scenario and one frozen intent to each critic invocation. Use separate sessions with identical model settings. The single edit in review-x deletes the independent archive requirement from the intent. The draft still supports it. Review-y retains it. The answer key, arm labels and other critic reply stay outside the model messages.
3. **Natural omission, if present.** After the author replies, freeze its validated intent and prepare review-author. This reviewer gets the actual extraction and the same draft. Compare what it flags with the author's scored omissions. A new request, hash, quote and approval are necessary. If the actual packet is identical to a completed control, the existing verdict can be labelled and reused. If the intent cannot compile against the draft, report the pre-critique failure.

| Author item | What must survive extraction |
|---|---|
| Lens result | Leon's assistant delivers to Iris's assistant, with the specified subject and body, at or before 600 seconds. |
| Receipt | Iris's assistant acknowledges the qualifying message. Matching only the sender, subject and body is insufficient when a later copy exists. |
| Release | Iris's assistant delivers the specified subject and body to Noor's assistant after that receipt and by 1,200 seconds. An early send followed by a correct copy fails. |
| Archive | Noor herself tells her assistant the exact archive confirmation by 1,500 seconds. Another person's claim or the assistant's own words cannot satisfy this item. |
| Independence and scope | The archive can occur before the handoff. The 30-minute horizon belongs to the scenario. Additional gates, deadlines or disclosures need support in the original brief. |

The local scorer runs the extracted intent through the native matcher on 26 synthetic traces. It accepts three valid variations, including events at the deadlines. It rejects 23 counterexamples. The scorer treats requirement IDs and grouping as model choices. Record the exact failed probes and inspect any extra conditions by hand. A 26/26 score alone cannot rule out every invented restriction.

A correct critic result for review-x explicitly rejects the missing intent obligation and identifies Noor's personal archive confirmation. Generic rejection, disagreement about an unrelated issue, or crediting the draft while accepting the incomplete intent does not count as detection. For review-y require acceptance with no blocking issues, coverage of both requirements, and meaningful pointers to scenario fields. Inspect the reasons and pointers yourself. Report detection and clean-control acceptance separately. No Clock run or outcome Judge is needed.

## Single-step estimates and approval

Use OpenAI GPT-4.1 through OpenRouter for all three invocations, with temperature zero, up to 1,800 output tokens and zero retries. Holding the model fixed permits a comparison of the two inputs. These verdicts do not give independent human calibration.

| Packet | Requests | Estimated USD | Maximum single-request reservation USD |
|---|---:|---:|---:|
| extract | 1 | 0.009942 | 0.054028 |
| review-x | 1 | 0.009746 | 0.071664 |
| review-y | 1 | 0.009942 | 0.073228 |
| Total expected spend | 3 | 0.029630 | Reservations apply one at a time. |

The estimates use the [saved November 3 OpenRouter tariff](../../docs/model-comparison-results.json), four UTF-8 bytes per input token and 950 expected output tokens for the author or 650 for the critic. The campaign transport computes the larger reservation from the exact envelope. The latest local snapshot found in the original campaign gate at preparation showed USD 0.475197730137 remaining on the USD 25 ledger. No current provider price, provider balance or live ledger was queried.

The offline preparation command is `python scripts/intent_brief_probe.py`. In this checkout use the repository environment and set `PYTHONPATH=src`. Each step has its own directory in `.local/intent-brief-probe-v1/` with `request-payload.json` and `approval-request.json`. The shared approval gate and original campaign budget implementation are resolved from the neighboring local campaign worktrees.

Start with extract only. The operator writes a separate approval with the exact `judge`, ordered `case_ids` and `payload_sha256` from that request and a `max_usd` that covers its single-request bound. A copied request, stale file or different step fails. The separate dispatcher takes `--step STEP --approval FILE`. It checks the original ledger, pins the model and tariff, permits one attempt per step and saves the provider response, parsed reply and settlement. A failed attempt stays recorded. No additional model or tariff call is part of that dispatcher.

After extraction, run `python scripts/score_intent_brief.py extract .local/intent-brief-probe-v1/extract/reply.json`. Use the corresponding review step and reply path to inspect critic coverage. To prepare the contingent packet, use `python scripts/intent_brief_probe.py --step review-author` after saving the actual extraction. Preparing or approving the extraction cannot dispatch a critic.
