-- The empty key is the site-wide ceiling. Nonempty keys are shared model pools.
ALTER TABLE maintenance ADD COLUMN dispatch_limits jsonb NOT NULL DEFAULT '{}'
    CHECK (jsonb_typeof(dispatch_limits) = 'object');
