---
doc_id: guide-enterprise-sso
title: Enterprise Single Sign-On Setup Guide
applies_to_tiers: [enterprise]
version: "3.2"
effective_date: 2026-06-15
category: guide
---
# Enterprise Single Sign-On Setup Guide

## Configure SAML
In Settings, then Security, choose Configure SAML. Copy the Acme Cloud entity ID and assertion consumer service URL into your identity provider, then upload the identity provider metadata file.

## Provision users with SCIM
Generate a SCIM token under Settings, then Security, then Provisioning, and add it to your identity provider to create and deactivate users automatically.

## Enforce SSO
After testing with at least one admin, turn on Enforce SSO. Password and two-factor sign-in are disabled for members, and authentication is handled by your identity provider.

## Troubleshooting sign-in
Most SSO errors come from a mismatched entity ID or an expired identity provider certificate. Check the SAML response in the browser developer tools and confirm the NameID is the user's email address.
