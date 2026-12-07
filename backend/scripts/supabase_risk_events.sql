-- Challenge risk audit (additive).
-- Run once in the Supabase SQL editor. Safe to re-run.
-- The API keeps working if this table is missing: guard events still
-- land in notifications, and the entry gate still fails closed.
-- Existing rows are not read or rewritten by this file.

create table if not exists risk_events (
  id text primary key,
  data jsonb not null
);

create index if not exists idx_risk_events_user_created
  on risk_events ((data->>'userId'), (data->>'createdAt') desc);
