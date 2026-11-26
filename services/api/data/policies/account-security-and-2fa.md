---
doc_id: account-security-and-2fa
title: Account Security, Identity Verification and Two-Factor Authentication
applies_to_tiers: [all]
version: "5.0"
effective_date: 2026-09-01
category: security
---
# Account Security, Identity Verification and Two-Factor Authentication

## Identity verification for support requests
Before Support discusses account details or makes any change, the customer must verify their identity with the account email or account number and a one-time verification code. Support agents never ask for passwords. After 5 failed verification attempts, verification is locked for 30 minutes.

## Resetting two-factor authentication
<!-- tiers: free, pro -->
For Free and Pro accounts, Support can reset two-factor authentication for a verified account owner. The owner must set up a new authenticator at the next sign-in. Resets are logged in the account's security history.

## Enterprise accounts with single sign-on
<!-- tiers: enterprise -->
When single sign-on (SSO) is enforced on an Enterprise workspace, two-factor authentication is managed by the customer's identity provider, not by Acme Cloud. Support cannot reset it. Users should contact their identity provider administrator. If the administrator is locked out, Support escalates the case to the Enterprise support team, which verifies the request with the account's designated security contact.

## Reporting a security issue
Suspected account compromise should be reported immediately. Support can revoke active sessions and API tokens for a verified owner.
