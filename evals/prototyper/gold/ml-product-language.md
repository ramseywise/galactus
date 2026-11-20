# PRD: Late-payment early warning for the finance team

## Problem

The finance team chases overdue invoices after they are already late. By then the customer has often stopped responding, and cash arrives weeks behind plan. The team has about two years of invoice history, including which invoices were eventually paid late, and wants to act before the due date instead of after.

## What we want

An assistant for the finance team that tells them which open invoices are likely to be paid late, so they can send a reminder or call the customer early. For each invoice it should say how likely it is to be late, and give the one or two plainest reasons, such as "this customer paid the last three invoices more than two weeks late".

The prediction should learn from what has really happened in our own history: which customers paid on time, which did not, how large the invoices were, and how long customers had been with us. It should get better as more invoices are paid and the finance team confirms what happened.

## Users

Six people in accounts receivable. They check the list each Monday morning and work down it from the top.

## Success

Of the invoices the list puts in its top fifth, clearly more are really paid late than in the rest of the book, checked on invoices the list had not seen when it was built. The team says the list changes who they call first. If the list is no better than the current habit of calling the biggest invoices, we stop.

## Constraints

Only invoice and customer payment history may be used. Nothing that is only known after an invoice is paid may be part of the prediction. The list must be refreshed each Sunday night. Customers are never contacted automatically.

## Out of scope

Credit decisions, changing payment terms, and collections from customers more than ninety days overdue.
