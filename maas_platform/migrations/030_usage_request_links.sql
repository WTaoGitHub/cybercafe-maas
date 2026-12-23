-- Existing successful calls without a receipt have no reliable exemption evidence.
ALTER TABLE sync_activity ADD COLUMN usage_exempt_reason text;

-- Written in the same transaction as sync_activity. As with the receipt ledger,
-- no FK or cascade: a missing source must remain detectable during retention/rollback.
CREATE TABLE usage_request_links (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project text NOT NULL,
    request_id_digest bytea NOT NULL CHECK (octet_length(request_id_digest) = 32),
    source_id text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX usage_request_links_lookup ON usage_request_links(project, request_id_digest, id);
