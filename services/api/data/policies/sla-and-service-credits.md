---
doc_id: sla-and-service-credits
title: Service Level Agreement and Service Credits
applies_to_tiers: [all]
version: "4.2"
effective_date: 2026-07-01
category: sla
---
# Service Level Agreement and Service Credits

Acme Cloud measures availability as the percentage of minutes in a calendar month during which the API and dashboard respond successfully, excluding the exclusions listed below.

## Free plan
<!-- tiers: free -->
The Free plan is provided on a best-effort basis. There is no uptime commitment and Free accounts are not eligible for service credits. Customers who need an uptime commitment can upgrade to Pro or Enterprise at any time.

## Pro plan uptime target and credits
<!-- tiers: pro -->
Pro accounts have a monthly uptime target of 99.9%. If measured monthly uptime falls below the target, the account is eligible for a service credit calculated on the monthly fee for the affected month:

| Measured monthly uptime | Service credit |
|---|---|
| Below 99.9% but at least 99.0% | 10% of the monthly fee |
| Below 99.0% | 25% of the monthly fee |

## Enterprise plan uptime commitment and credits
<!-- tiers: enterprise -->
Enterprise contracts include a 99.95% monthly uptime commitment. If measured monthly uptime falls below the commitment, the account is eligible for a service credit calculated on the monthly fee for the affected month:

| Measured monthly uptime | Service credit |
|---|---|
| Below 99.95% but at least 99.9% | 10% of the monthly fee |
| Below 99.9% but at least 99.0% | 25% of the monthly fee |
| Below 99.0% | 50% of the monthly fee |

Service credits are capped at 50% of the monthly fee per month. Credits up to $5,000 can be issued directly by Support after identity verification. Credits above $5,000 require review by the customer's account manager.

## How to claim a credit
<!-- tiers: pro, enterprise -->
Credits must be requested within 30 days of the end of the incident. Support confirms the measured uptime from the incident record before issuing a credit. Approved credits appear as a line item on the next invoice. Service credits are not refundable as cash and cannot be transferred between accounts.

## Exclusions
Downtime does not count against the uptime target or commitment when it is caused by scheduled maintenance announced at least 72 hours in advance, by the customer's own systems or misuse, or by events outside Acme Cloud's reasonable control such as force majeure.
