# PRD: Subscription churn model

## Problem

Roughly one in twelve subscribers cancels each quarter. The retention team contacts customers by hand, but today they pick who to call from a spreadsheet filter and have no ranking. We want a fitted model that ranks active subscribers by their chance of cancelling in the next ninety days, so the team calls the riskiest first.

## Data

A tabular extract from the billing database: one row per subscriber per month, with plan, tenure in months, number of support contacts, payment failures, logins in the last thirty days, and whether the subscriber cancelled in the following ninety days. About four hundred thousand rows over three years. Cancelled subscribers are the minority class, so class imbalance has to be handled and reported.

## Method

Fit a gradient-boosted classifier and compare it with a logistic regression baseline. Use a train/test split by calendar time, never random, so the test set only contains months after the training months. Report AUC and precision at the top decile on the held-out months. Fix a random seed so the run can be repeated exactly.

## Success

The fitted model beats the logistic baseline on AUC on the held-out months, and the top decile of ranked subscribers contains at least three times the base cancellation rate. If it does not, we keep the spreadsheet filter and write down why.

## Constraints

Features may only use information available on the scoring date. The cancellation date and any field written after it must not be used. Scores are produced once a week as a file the retention team opens; there is no live service.

## Out of scope

Causal claims about why people cancel, discount recommendations, and any automatic outreach.
