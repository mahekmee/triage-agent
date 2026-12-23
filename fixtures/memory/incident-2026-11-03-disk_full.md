# Incident: Disk Full — 2026-11-03

**Severity:** SEV2

## Summary

The primary application host reached 100% disk utilization, causing write
failures and elevated error rates across the API tier. The incident was
resolved by clearing rotated log archives and restarting the affected service.

## Root Cause

Log rotation failed: the `logrotate` configuration was not reloaded after the
service's log path changed, so old archives accumulated until the volume filled.

## Evidence

- `disk_pct` climbed from 71% to 100% over roughly six hours.
- Application logs reported `No space left on device`.
- `/var/log/app` contained archives older than the configured retention window.

## Follow-up

Add a disk-usage alert and verify logrotate configuration during deployments.
