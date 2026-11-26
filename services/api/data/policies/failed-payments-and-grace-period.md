---
doc_id: failed-payments-and-grace-period
title: Failed Payments, Past-Due Accounts and Grace Periods
applies_to_tiers: [pro, enterprise]
version: "2.4"
effective_date: 2026-05-01
category: billing
---
# Failed Payments, Past-Due Accounts and Grace Periods

## What happens when a payment fails
When a scheduled payment fails, the account is marked past due and Acme Cloud retries the charge automatically on day 3, day 5 and day 7. The billing contact receives an email after each failed attempt.

## Access while past due
A past-due account keeps full access for the first 7 days, becomes read-only (restricted) from day 8 to day 30, and is suspended after 30 days.

| Days past due | Account state |
|---|---|
| 1 to 7 | Full access. Retries continue. |
| 8 to 30 | Restricted: the workspace is read-only, new projects cannot be created and API requests are rate-limited to 10 per minute. |
| More than 30 | Suspended: sign-in is blocked. Data is retained for a further 30 days before deletion. |

## Restoring a past-due account
Updating the payment method triggers an immediate retry. When the retry succeeds, restrictions are lifted within 5 minutes. Support can send a secure payment-update link to the verified billing contact at any time.

## Enterprise invoicing
<!-- tiers: enterprise -->
Enterprise customers paying by invoice have 30-day payment terms. Overdue Enterprise invoices are handled by the account manager before any restriction is applied.
