# PRD: Policy question assistant for the HR team

## Problem

The HR team spends a large part of every day answering the same questions from employees about leave, expenses, and benefits. The answers are written down in our policy documents, but employees do not read them, and HR staff have to look things up each time to be sure they give the current rule.

## Users

HR advisers, who answer employee questions through the HR inbox. Employees do not use the tool directly in this first version.

## What we want

An assistant that takes an employee question that an adviser pastes in, finds the relevant passages in the uploaded policy documents, and drafts a short answer that quotes the passage and names the document and section it came from. If the policies do not cover the question, it says so and does not answer from general knowledge. The adviser reviews and sends every reply.

## Content

The policy documents are PDFs maintained by HR. They are replaced when a policy changes, a few times a year. They contain no individual employee data, but questions sometimes do.

## Success

- Advisers can check the quoted passage quickly and trust it.
- A question the policies do not cover is flagged, not answered.
- Advisers stop re-reading the full policy for routine questions.

## Constraints

Answers must come only from the uploaded policies. Employee names in questions should not be kept after the reply is sent. The tool should work inside the company network and sign-in.

## Out of scope

Replying to employees directly, payroll questions, and any decision about an individual's entitlement.
