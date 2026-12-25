# Claim analysis in detail

Part of the [Insurance Assistant](../README.md). This page describes the claim analysis: its routes, what each agent may use, the tools of an insurer's system (MCP), how the terms of a contract are read, the events and queues behind it, and what it cannot do.

## How a claim travels

1. **Submit.** A signed-in user sends a description, the documents as text and the contract with `POST /claims/analyses`, or through the form at `/claims`. The API answers 202 with an `id`.
2. **Save.** The API writes the claim and the event `claim.submitted` to PostgreSQL in one transaction, so neither exists without the other.
3. **Queue.** The relay publishes the event to RabbitMQ, and a worker takes it. A failed attempt is repeated after 10, 60 and 300 seconds, and agents that had finished do not run again.
4. **Claims agent.** Extracts events, dates, amounts and missing documents. With a claim reference it fetches the documents of the claim through MCP.
5. **Policy agent.** Reads the contract and, with a policy number, asks the insurer's system for the record of the policy.
6. **Legal agent.** Searches the legal texts for the provisions that fit the claim.
7. **Risk agent.** Looks for contradictions between the claim, the contract and the law, and for earlier claims of the policy.
8. **Recommendation.** Code applies [the decision rule](#the-decision-rule): approve with an amount, deny, ask the claimant for information, or leave the case open for the expert.
9. **Expert.** The workflow pauses with the status `awaiting_review`. A reviewer approves, edits or rejects with `POST /claims/analyses/{id}/decision`.
10. **Decision.** The review and the event `review.recorded` are saved in one transaction, the worker lets the workflow finish, and the decision is recorded. Nothing is paid or sent.

```mermaid
flowchart TD
    submit["1. Claim is submitted"] --> save["2. Claim and event are saved together"]
    save --> queue["3. Event goes through RabbitMQ to a worker"]
    queue --> claims["4. Claims agent: events, dates, amounts"]
    claims --> policy["5. Policy agent: contract and insurer's record"]
    policy --> legal["6. Legal agent: search in the legal texts"]
    legal --> risk["7. Risk agent: contradictions, earlier claims"]
    risk --> rule["8. Recommendation, computed in code"]
    rule --> expert{"9. Expert: approve, edit or reject"}
    expert --> decision["10. Decision is recorded"]
```

`GET /claims/analyses/{id}` shows the status, the findings, the sources, the recommendation and the decision at every step.

## The decision rule

**The text can stop an approval, but it can never give one by itself. A doubtful case goes to the expert.**

- **Only the insurer's record approves.** The period, the deductible, the limit for property and the currency that decide come from the fields of the record that `get_policy` returns. Without a period in a record, no claim is found covered.
- **The text only stops.** What the model reads in the contract (period, limit, deductible) is kept apart as unverified and shown to the expert. It never approves a claim and never sets an amount. An exclusion or a denying clause whose quote stands in the contract can still lead to a recommendation to deny.
- **The model never has the last word.** Dates, limits and the recommendation are computed in code, and a decision exists only after the expert has made it.

The recommendation is one of `approve`, `deny` and `request_information`, or none. With none, the expert gets the reasons:

| Reason | When |
|---|---|
| `policy_period_unknown` | No insurer's record states the period of the contract |
| `contract_differs_from_record` | The model read another period or deductible in the text than the record states |
| `event_outside_recorded_period` | Only the period of the record leaves the event out. The record alone never denies |
| `event_date_not_confirmed` | The quote of the date does not state that day |
| `claim_exceeds_unverified_limit` | The text states a limit below the claimed amount, or in another currency |
| `claim_exceeds_property_limit` | The claim is higher than the record's limit for property. The limit never cuts an amount by itself |
| `currency_unclear` | The amount or its currency is missing, or differs from the currency of the record |
| a risk of high severity, or a contradiction of medium severity that the model found | The texts contradict each other, so the amount or the date stays open |
| `<agent>_agent_failed` | An agent failed after every attempt |

`deny` follows from a contract that does not cover the event: an exclusion or a denying clause that is quoted from it, or a period that leaves the event out by the days of the record and by the days found in the text alike. `request_information` follows from missing information or documents, or from a policy number that the insurer does not know. A recommendation to approve names the claimed amount. The deductible is never subtracted: the reason `deductible_not_subtracted` leaves it to the expert.

## Routes, agents and tools

The `agents` module reads an insurance claim with four agents and prepares a recommendation. An expert decides. It is off unless `AGENTS_ENABLED=1`, and then adds these routes, which need a signed-in account:

| Route | Purpose |
|---|---|
| `POST /claims/analyses` | Save a description, documents (as text) and a contract for analysis. Returns 202 with an `id` |
| `GET /claims/analyses` | List analyses, newest first. `?status=awaiting_review` shows the open cases |
| `GET /claims/analyses/{id}` | Status, findings, sources, recommendation and decision |
| `POST /claims/analyses/{id}/decision` | `approve`, `reject` or `edit`, for reviewers only. Returns 202 with the status `finalizing` |

Both `POST` routes answer as soon as the request is saved, and a worker process does the rest. Ask `GET /claims/analyses/{id}` until the `status` moves on. Its `job` field shows the background work: `pending`, `running`, `succeeded` or `failed`, with the number of `attempts`.

```text
supervisor -> claims -> policy -> legal -> risk -> recommendation -> human review (pause) -> final decision
```

- **Claims** extracts events, dates, amounts and missing documents. **Policy** checks the contract. **Legal** searches the index of this application. **Risk** compares everything and looks for contradictions.
- A clause or legal finding counts only if its quote occurs in the text. A date counts only if its quote states that day, as numbers (`12.05.2026`, `2026-05-12`) or with the name of the month in Azerbaijani, English or Russian, and an amount only if its quote holds that number. The terms of a contract that decide (period, deductible, limit for property) come only from the fields of the insurer's record (see `get_policy` below). What the model reads in the text of a contract is shown to the expert as unverified. Legal references are copied from the index, never written by the model. The **Legal** agent uses only laws that fit the type of insurance in the contract. It lists the sources it left out in `excluded_sources`. Dates, limits and the recommendation are computed in code.
- If a model, a tool or the search does not answer, the analysis is tried again later and the agents that had finished do not run again. If the last attempt fails too, or an agent fails for another reason, the case goes to the expert without a recommendation.
- `approve` accepts the recommendation, `edit` replaces it, and `reject` closes the case without a decision. To deny a claim, approve a recommendation to deny it or edit the outcome. `reject` and `edit` need a comment.
- The graph pauses in PostgreSQL, so a decision can come after a restart. The reviewer, time, comment and changes are kept in `claim_reviews`, and they are saved before the route answers, whatever happens to the worker afterwards. The saved progress is deleted after the decision.
- Submitters do not see risk signals, the recommendation or the expert's comment. Where the expert reads the reason `policy_not_found`, the submitter reads `contract_not_confirmed`, and no model whose words the submitter reads is given the exact reason. This hides the wording and not the fact: for a number that the insurer knows, the submitter's own analysis names the insurer's system as the source of the contract and shows the terms found for it, so a submitter can tell a known number from an unknown one. Reviewers cannot decide on their own claims.
- A decision is only recorded here. Nothing is paid or sent.

The frontend has screens for this at `/claims`, in Azerbaijani: submit a claim, follow your own claims, and, for reviewers, check the findings and decide. The landing page links to them only when the module is on. Documents are pasted as text, because there is no file upload. The form has no field for a policy number or a claim reference, and the expert's page does not show them, so the tools of an insurer's system are asked only for claims that arrive through the API. `GET /auth/session` tells the frontend whether the account is a reviewer, and the backend checks that right again on every request.

Let a registered account review claims, or take the right away:

```sh
docker compose --env-file App/.env run --rm api python -m App.migrate --grant-reviewer expert@example.com
docker compose --env-file App/.env run --rm api python -m App.migrate --revoke-reviewer expert@example.com
```

Email addresses are not verified, so make sure the account belongs to that person first.

| Variable | Default | Meaning |
|---|---|---|
| `AGENTS_ENABLED` | off | Turns the module on |
| `AGENT_LLM_MODEL` | `LLM_MODEL` | OpenRouter model of the agents. One of the two has to be set: the default of the answer model does not apply to the agents, and without a name the API and the worker stop at startup |
| `AGENT_LLM_TIMEOUT_MS` | 60000 | Time limit of one model call |
| `AGENT_MAX_OUTPUT_TOKENS` | 4096 | Size limit of one reply |
| `AGENT_WORKERS` | 2 | Analyses that one worker process runs at the same time |
| `AGENT_EARLY_CLAIM_DAYS` | 30 | Days after the start of the contract in which an event is marked as a risk. **An assumption that the business has to confirm** |
| `MCP_SERVERS_FILE` | none | JSON file with the MCP servers |

The agents reach external systems only through [MCP](https://modelcontextprotocol.io) servers. No server is included in the application. Without one, no contract has a record of an insurer, so no claim is found covered and none gets a recommendation to approve: the claim goes to the expert with the reason `policy_period_unknown` and with what the model read in the text. An exclusion or a denying clause that is quoted from the contract can still lead to a recommendation to deny. List servers like this:

```json
{"servers": {"insurer": {
  "url": "https://mcp.insurer.example/mcp",
  "token_env": "INSURER_MCP_TOKEN",
  "timeout_seconds": 10,
  "tools": {"policy": ["get_policy"], "claims": ["get_claim_documents"], "risk": ["find_related_claims"]}
}}}
```

`token_env` names the environment variable with the token, so the file holds no secret. A local server uses `command`, `args` and `env` (names of variables to pass on) instead of `url`. `tools` lists what each agent may call, and everything else is refused. With Docker, mount the file into the `api` and `worker` containers. A server has to offer:

| Tool | Arguments | Result |
|---|---|---|
| `get_policy` | `policy_number` | `{"policy_number": "...", "text": "..."}`, or `{"policy_number": "...", "found": false}` for a number the insurer does not know |
| `get_claim_documents` | `claim_reference` | `{"documents": [{"name": "...", "text": "..."}]}` |
| `find_related_claims` | `policy_number` | `{"claims": [{"reference": "...", "event_date": "2026-05-12"}]}` |

`get_policy` may also state terms of the contract as fields of their own:

| Field | Form | Use |
|---|---|---|
| `start`, `end` | a day written as `2026-12-31` | The period of the contract. Without both days in the record, no claim is found covered. |
| `deductible` | an amount of zero or more: a JSON number, or text such as `100` or `100.50` (digits, then at most a dot and one or two decimals) | The deductible of the contract. The code does not subtract it: the recommendation carries `deductible_not_subtracted` and the expert applies it. |
| `property_limit` | an amount above zero, written like `deductible` | The most that is paid for damage to property. The record has no field for the limit of the whole contract. This one never cuts an amount by itself. Nothing establishes which part of a claim is damage to property, so it is compared with the whole claimed amount: when a claim of any kind is higher, no amount is recommended, and the expert gets the reason and the medium risk `claim_exceeds_property_limit` as a question to check. |
| `currency` | three letters | Required with an amount. |

`found` is `true`, `false` or left out. A term that the insurer does not state is left out or `null`, and never an empty text.

- What the model reads in the text of the contract (period, limit, deductible) is kept apart in `coverage.unverified`, and the expert's page shows it under "read in the text, not confirmed". Submitters do not see it. By itself it never approves a claim and never sets an amount.
- Where the model reports another value for `start`, `end` or `deductible` than the record, coverage is left to the expert with the reason `contract_differs_from_record` and the term, such as `end_differs_from_record`. The finding shows the value of the record. An exclusion that stands in the contract still denies such a claim, and so does a period that leaves the event out by the days of the record and by the days found in the text alike. Both carry these reasons as well.
- Where the text states a limit below the claimed amount, or a limit in another currency than the claim, no amount is recommended and the expert gets the reason `claim_exceeds_unverified_limit`.
- A date of the event whose quote does not state that day is dropped, also when the quote names a month that the code cannot read. The claim then goes to the expert with the reason `event_date_not_confirmed`, unless the contract denies it anyway.
- The period of the record alone never denies a claim. If it leaves the event out and the days found in the text do not, or the text states no period, the reason `event_outside_recorded_period` and a high risk of that name go to the expert. The claim is then denied only when the contract denies it for another reason, which is an exclusion that stands in it or a clause that denies coverage. Otherwise the finding is `undetermined` and the expert decides.
- The reply `{"policy_number": "...", "found": false}` is not a failure. It may hold no text, no term and no other field with a value: `{"policy_number": "...", "found": false, "error": "timeout"}` is refused, because it may be a failure that the server reports in its own words. The model is not asked and a copy of a contract that came with the claim is not used. The coverage finding carries the reason `policy_not_found`. The recommendation is to ask for information and names that reason, unless the claim itself lacks information, which is then named instead. If a contract came in the contract field of the claim (`policy_text`), the expert also gets the high risk `contract_for_unknown_policy`; a contract that was pasted as one of the documents does not raise it. An MCP error is still a failed tool.
- A reply that is a JSON object in another form, such as a date written `31.12.2026`, an amount written `40.000` or `100 AZN`, or an amount without a currency, is refused as a whole and the step of the agent fails. The log line `agent_tool_reply_refused` then names the analysis, the agent, the tool, the fields and the rules they broke, for example `end: date_not_iso` or `property_limit: greater_than`. It holds no value of the reply. The server did answer, so `agents_tool_calls_total` counts the call as `ok` and the alert `ToolServerFailing` does not fire: look for this log line, or for `agent_step` lines with the error `ToolFailed`. A reply that is no JSON object at all, such as plain words or a list, is refused earlier by the gateway, which logs the tool and the type of the error and not this line.
- **When a server already sends fields with these names.** A version that knew only `policy_number` and `text` ignored every other field. This one reads `found`, `start`, `end`, `deductible`, `property_limit` and `currency`. A server that sends one of them in another form, such as a date with a time, `"found": "yes"` or an empty text for a term it does not state, fails the policy step of every claim with a number until it sends the forms above. Fields with other names are still ignored for a contract that is found.

`tests/agents/demo_insurer/server.py` is a stand-in for such a server with invented data, which never holds data of a real customer. The tests beside it start it as a command, check its replies to correct and to wrong values, and show what the agents make of a known contract, an unknown contract, the documents of a claim and the earlier claims of a policy. One of them is marked as a known defect and counts as an expected failure: a limit that the model reports as a deductible is shown to the expert as an unverified deductible (see [Limitations](#limitations)).

Each agent writes one `agent_step` log line with its status, time, tokens and counts, without any text of the claim.

## Events, queues and workers

The API only writes to PostgreSQL. The agents run in a separate worker process, and the two are connected by events:

```text
API    -- one transaction -->  PostgreSQL: claim_analyses + outbox_events
relay  -- reads the outbox -->  RabbitMQ exchange claims.events (topic)
                                  claim.submitted -> queue claims.analysis     -> worker: runs the agents
                                  review.recorded -> queue claims.finalization -> worker: makes the decision final
worker -- one transaction -->  PostgreSQL: new status + next event + receipt

a failed attempt:    claims.analysis -> claims.analysis.retry.1 (10 s) -> claims.analysis
                                        ... retry.2 (60 s), retry.3 (300 s)
after attempt four:  claims.analysis -> claims.analysis.dead
(claims.finalization has the same retry queues and dead letters)
```

| Event | Written when | Read by |
|---|---|---|
| `claim.submitted` | a claim is saved | the worker, which runs the agents |
| `review.required` | the agents are done | nobody yet |
| `review.recorded` | the expert has decided | the worker, which lets the paused workflow finish |
| `decision.finalized` | the decision took effect | nobody yet |
| `analysis.failed` | every attempt of a stage failed | nobody yet |

Every event has an `event_id`, a `type` and `version`, the `aggregate_id` of its analysis, a timestamp and a `correlation_id`. It holds ids and codes, never text of a claim.

- **Outbox.** A claim or a decision is saved in the same transaction as its event, so neither exists without the other. The relay publishes waiting events with `FOR UPDATE SKIP LOCKED` and marks them after the broker has confirmed them. While the broker is away, the events wait in the table.
- **Once only.** An event can arrive twice, for example after a relay or worker was stopped at the wrong moment. The worker saves the new status, the next event and a receipt in `processed_events` in one transaction, so the second arrival changes nothing.
- **Retries and dead letters.** A failed attempt waits 10, 60 and then 300 seconds, each changed by up to 20 % at random. After four attempts the event goes to the dead letters with the reason and its headers, and the analysis shows `job.status` `failed`. A message that cannot be read goes there at once.
- **Circuit breaker.** After five failures in a row, a model, the search or a tool server is not called for 30 seconds, then tested with one call. The worker starts no new analysis meanwhile, and an attempt that failed for this reason is not repeated before the pause is over.
- **Stops and failures.** Queues and messages are durable. A worker that is stopped finishes its running work first, and whatever it did not acknowledge is delivered again. Relay and worker reconnect to RabbitMQ and PostgreSQL on their own. Every database statement, model call, tool call and search has a time limit.

Set a broker password of letters and digits in `App/.env`, and start the three additional containers with the `agents` profile:

```dotenv
AGENTS_ENABLED=1
RABBITMQ_PASSWORD=your_broker_password
```

```sh
docker compose --env-file App/.env --profile agents up -d
```

Without the profile, Compose starts what it started before, and with `AGENTS_ENABLED` off the worker and the relay refuse to run. The worker loads the search models and needs about as much memory as the API. Outside Docker, the same processes are `python -m App.worker relay` and `python -m App.worker analysis`, and they need `RABBITMQ_URL`. RabbitMQ's management pages are at `http://127.0.0.1:15672` (user `insurance`).

Look at the queues and the events that were given up, and send those again once the cause is fixed:

```sh
docker compose --env-file App/.env --profile agents exec worker python -m App.worker status
docker compose --env-file App/.env --profile agents exec worker python -m App.worker dlq list
docker compose --env-file App/.env --profile agents exec worker python -m App.worker dlq replay --queue analysis --event-id EVENT_ID
```

`status` prints the queue depth, the events that wait for a retry, the size of the dead letters and the outbox lag. The relay writes the same numbers to its log once a minute as `event_metrics`. Worker and relay log JSON lines, and each line written for a claim carries its `correlation_id`, which is the id of the analysis. A replayed event starts as a first attempt, and a failed analysis runs again from the beginning.

| Variable | Default | Meaning |
|---|---|---|
| `RABBITMQ_URL` | set by Compose | Address of the broker, with user and password |
| `EVENT_RETRY_DELAYS_SECONDS` | `10,60,300` | Waits between attempts. One more attempt than waits |
| `EVENT_RETRY_JITTER` | 0.2 | Random share by which each wait varies |
| `OUTBOX_POLL_MS` | 1000 | How often the relay looks for new events |
| `OUTBOX_BATCH` | 50 | Events the relay publishes in one transaction |
| `BREAKER_FAILURES` | 5 | Failures in a row that stop the calls to a service |
| `BREAKER_COOLDOWN_SECONDS` | 30 | Pause before the service is tested again |
| `AGENT_DB_STATEMENT_TIMEOUT_MS` | 30000 | Time limit of one database statement of this module |
| `WORKER_SHUTDOWN_SECONDS` | 120 | Time a stopping worker gives its running work |
| `EVENT_METRICS_SECONDS` | 60 | How often the relay logs the metrics |

## Limitations

This is a portfolio project. It shows an architecture and its tests, and it is not fit to handle real claims.

**Data**

- All claims, contracts, policies, customers and insurer records are invented. The project was never run on real ones.
- The legal texts in `data/` are copies that were fetched once and may be out of date. The evaluation sets are small and synthetic, so their numbers say nothing about accuracy on real questions.
- There is no file upload: documents and contracts are pasted as text.

**Claim analysis**

- How often the agents read a claim correctly was never measured. With a real model they ran only by hand, on invented claims on 17 and 19 December 2026: every agent answered, and an analysis took 76 to 89 seconds. The first run showed laws of another type of insurance among the legal findings, which was fixed (the test `test_laws_on_other_types_of_insurance_never_reach_the_model` repeats the mistake). In the run on a voluntary motor contract the Legal agent then found no fitting provision: the Civil Code is a staged text and not in the default index. The rule that only the record approves came after those runs, on 25 December 2026, and has run only with prepared model replies.
- Only the fields of an insurer's record can lead to a recommendation to approve. No MCP server is included, and the web form has no field for a policy number, so every claim that is sent through the web form goes to the expert. An approval can be recommended only for a claim that arrives through the API with a policy number that a connected server knows.
- The record is trusted. If a record states a wrong period and the model does not report the period of the text, the code follows the record.
- The record has no field for the limit of the whole contract. A limit is known only from the text: one below the claimed amount sends the claim to the expert, and one that the model does not report is not applied at all, so the whole claimed amount is recommended.
- An amount is checked only by whether its number occurs in its quote. A year, or a part of a longer number, that the model reports as the claimed amount is accepted.
- A date is read from numbers with a year of four digits (`12.05.2026`, `2026-05-12`) or from one of the twelve names of the months in Azerbaijani, English or Russian. Other forms, such as `12.05.26`, `05/12/2026` (month first) or `12 V 2026`, are not read, and the claim goes to the expert.
- A limit that the model reports as a deductible is shown to the expert as an unverified deductible. One test is kept as an expected failure for it.
- A clause or an exclusion counts when its quote stands in the contract. Whether the quote means what the model says is not checked.
- The deductible is never subtracted and the limit for property never cuts an amount. Both are left to the expert.
- The threshold of 30 days for an early claim (`AGENT_EARLY_CLAIM_DAYS`) is an assumption.

These rules were compared once on 7,000 invented cases with prepared model replies, many of them with a deliberate mistake of the model. No model was called. The script is not part of the repository.

| Record of the insurer | Cases | Wrongly approved | Approved with a wrong amount | Left to the expert | Claimant asked | Right |
|---|---|---|---|---|---|---|
| None, or without terms | 2,800 | 0 | 0 | 1,612 | 96 | 1,092 |
| Terms agree with the contract | 1,400 | 0 | 37 | 445 | 20 | 898 |
| Terms differ from the contract | 2,800 | 10 | 0 | 1,574 | 86 | 1,130 |

The 10 wrong approvals are cases of a record that ends later than the contract, where the model did not report the period of the text. The 37 wrong amounts come from the amount and limit checks above. The price of these rules is the work of the expert: more than half of all cases are left to a person, also where the model read everything correctly.

**Operation**

- Questions and search need no login, and email addresses are not verified. See [Security and privacy](configuration.md#security-and-privacy).
- Claims, contracts and documents are sent to the model provider. Only patterns such as email addresses and card numbers are removed first.
- The type check of the frontend (`tsc --noEmit`) reports 30 errors in `live-workspace.tsx`, `platform.tsx`, `assistant-api.ts` and `live-workspace.test.tsx`. CI runs the frontend tests, not the type check.
