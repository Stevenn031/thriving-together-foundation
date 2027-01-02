CREATE TABLE IF NOT EXISTS contacts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    received_at timestamptz NOT NULL DEFAULT now(),
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 120),
    email text NOT NULL CHECK (char_length(email) BETWEEN 3 AND 200),
    interest text NOT NULL CHECK (interest IN ('general', 'donate', 'volunteer', 'partner')),
    message text NOT NULL DEFAULT '' CHECK (char_length(message) <= 4000)
);

CREATE TABLE IF NOT EXISTS donations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    received_at timestamptz NOT NULL DEFAULT now(),
    name text NOT NULL,
    email text NOT NULL,
    amount_cents integer NOT NULL CHECK (amount_cents > 0),
    currency text NOT NULL DEFAULT 'USD',
    note text NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS volunteer_signups (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    received_at timestamptz NOT NULL DEFAULT now(),
    name text NOT NULL,
    email text NOT NULL,
    role text NOT NULL DEFAULT '',
    message text NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title text NOT NULL,
    starts_at timestamptz NOT NULL,
    location text NOT NULL DEFAULT '',
    details text NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS event_registrations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id bigint NOT NULL REFERENCES events (id),
    received_at timestamptz NOT NULL DEFAULT now(),
    name text NOT NULL,
    email text NOT NULL
);


