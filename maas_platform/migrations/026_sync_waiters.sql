CREATE TABLE sync_waiters (
  id          uuid PRIMARY KEY,
  seq         bigint GENERATED ALWAYS AS IDENTITY,
  pool        text NOT NULL,
  model       text NOT NULL,
  project     text NOT NULL,
  request_id  text,
  created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
  lease_until timestamptz NOT NULL
);

CREATE INDEX sync_waiters_pool_order ON sync_waiters (pool, seq);
CREATE INDEX sync_waiters_lease ON sync_waiters (lease_until);
