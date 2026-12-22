CREATE TABLE IF NOT EXISTS device_profiles (
    device_id text PRIMARY KEY,
    profile jsonb NOT NULL,
    enabled boolean NOT NULL DEFAULT true
);
CREATE TABLE IF NOT EXISTS power_samples (
    device_id text NOT NULL,
    sampled_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL,
    watts double precision NOT NULL CHECK (watts >= 0 AND watts < 'Infinity'::float8),
    relay_on boolean,
    PRIMARY KEY (device_id, sampled_at)
);
CREATE TABLE IF NOT EXISTS daily_reports (
    night_date date PRIMARY KEY,
    sent_at timestamptz NOT NULL DEFAULT now()
);
