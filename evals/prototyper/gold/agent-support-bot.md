# PRD: Help-centre answers for the support team

## Problem

Our support team of about forty people answers roughly six hundred customer questions a day. Most of them are about billing dates, refunds, and how to change account settings. The answers already exist in the help-centre articles, but finding the right article takes an agent several minutes, and different agents give slightly different answers to the same question.

## Users

Support agents on the first line, working inside the ticketing tool. A team lead reviews a sample of answers each week.

## What we want

When an agent pastes a customer question, the assistant should reply with a short draft answer written only from our published help-centre articles, and name the article it used so the agent can open it. If no article covers the question, it should say so plainly instead of guessing, and suggest which team to ask.

The agent always edits and sends the reply. The assistant never sends anything to a customer on its own.

## Content

About two hundred articles, in English, updated by the documentation team roughly weekly. Articles are public; no customer data is in them. Questions may mention a customer's name or order number, which should not be stored beyond the ticket.

## Success

- Agents find the right article in under a minute for most questions.
- Drafts that cite an article the agent opens and agrees with, at least nine times in ten, judged on a weekly sample.
- A question with no matching article is flagged as unanswerable rather than answered.

## Constraints

Answers must come from published articles only, never from general knowledge. Responses should arrive within ten seconds. The team lead needs a way to see which questions were unanswerable, so the documentation team can fill the gaps.

## Out of scope

Replying to customers directly, voice calls, languages other than English, and changes to the ticketing tool itself.
