-- Run as the MaaS table owner after migrations 007 and 008. Provision the two
-- dedicated LOGIN roles, their database CONNECT privilege and credentials separately.
BEGIN;

GRANT USAGE ON SCHEMA e17 TO maas_e17_sampler, maas_e17_reporter;

GRANT INSERT ON e17.samples TO maas_e17_sampler;
-- The upsert compares the recorded first_seen with the new observation.
GRANT INSERT (uuid, first_seen), SELECT (uuid, first_seen), UPDATE (first_seen)
    ON e17.cards TO maas_e17_sampler;

GRANT SELECT, INSERT ON e17.daily_observations TO maas_e17_reporter;
-- The publisher checks which dates have been sealed. The API reads the payload.
GRANT SELECT (day), INSERT (day, payload)
    ON e17.daily_reports TO maas_e17_reporter;

COMMIT;
