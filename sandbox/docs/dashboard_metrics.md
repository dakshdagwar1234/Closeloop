# Collections Dashboard Metric Definition

## Overview

The Collections Dashboard (`GET /dashboard/collections?date=YYYY-MM-DD`) reports daily recovered payment amounts across the organization and broken down by collection agent.

## Metric Rules

### 1. Eligible Payment Statuses

Only settled, successful payments (`status = 'success'`) count toward collected totals.

- `success`: Included in daily and per-agent totals.
- `reversed`: Excluded from daily and per-agent totals (reversals and chargebacks do not represent retained collections).
- `failed`: Excluded from daily and per-agent totals.

### 2. Business Day Definition (IST)

All dashboard reporting uses **Indian Standard Time (`IST`, `Asia/Kolkata`, `UTC+05:30`)** business days, even though `payments.paid_at` is stored in UTC in SQLite.

A business day `YYYY-MM-DD` in IST covers:

- Start: `YYYY-MM-DD 00:00:00 IST` (which equals `(YYYY-MM-DD - 1 day) 18:30:00 UTC`)
- End: `YYYY-MM-DD 23:59:59.999999 IST` (which equals `YYYY-MM-DD 18:29:59.999999 UTC`)

#### Example

A payment recorded at `2026-12-09T20:00:00Z` corresponds to `2026-12-10 01:30:00 IST` and must be attributed to business day `2026-12-10`.

## Consistency Invariant

`total_collected` in the dashboard response must equal the sum of `total_collected` across all agents for that IST business day.
