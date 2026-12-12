# Outbound Calling Compliance Rule

## Policy

Outbound collection calls (`POST /calls`) are strictly prohibited during overnight quiet hours from **19:00 to 08:00 IST** (`Asia/Kolkata`, `UTC+05:30`).

- **Allowed window:** `08:00:00 IST` (inclusive) to `19:00:00 IST` (exclusive).
- **Blocked window:** `19:00:00 IST` (inclusive) to `08:00:00 IST` (exclusive).

## Enforcement & Audit Trail

1. The restricted window and compliance reason are configured in `sandbox/config.yaml` under `calling_window`.
2. Any call attempt made during the blocked window must be rejected (`403 Forbidden`), recorded in `call_attempts` with `status = 'blocked'` and the configured `reason`, and written to the structured log file (`sandbox/logs/collections.log`).
3. Permitted calls are recorded in `call_attempts` with `status = 'initiated'` and logged with `event = 'call_initiated'`.
