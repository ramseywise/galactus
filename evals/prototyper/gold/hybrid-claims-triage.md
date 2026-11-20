# PRD: Claims intake assistant

## Problem

Our claims team receives about three hundred new insurance claims a day by email and web form. A handler reads each one, works out what is missing, checks the policy, and decides how urgent it is. New handlers take months to do this consistently, and urgent injury claims sometimes wait behind routine ones.

## Users

Claims handlers (about thirty) and the triage lead, who assigns the queue each morning.

## What we want

An assistant that reads each incoming claim together with the customer's policy document and produces a one-page summary for the handler: what happened, which policy clauses look relevant with the clause quoted, which documents are still missing, and a suggested queue (urgent, standard, or specialist).

The suggested queue should come partly from a risk score. We already have three years of labelled historical claims, and we want a fitted scoring model, trained on them, that estimates how likely a claim is to need a specialist or to be disputed. The assistant shows the score and the main reasons behind it next to its own summary. The score informs the suggestion; it does not decide it.

## Rules

- A handler always makes the final decision on a claim. The assistant never approves, denies, or pays.
- Anything touching injury or a minor goes to the urgent queue for a human to look at first, regardless of score.
- If the claim text is unclear or the policy cannot be found, the summary says so instead of guessing.

## Success

Handlers confirm the suggested queue at least eight times in ten on a weekly sample, and no injury claim waits longer than the current baseline. Handlers report that the summary saves them time.

## Constraints

Claims contain personal and health information; nothing may leave our own cloud account. A summary must be ready within a minute of a claim arriving.

## Out of scope

Payments, fraud investigation, and customer-facing replies.
