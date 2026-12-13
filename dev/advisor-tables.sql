-- The advisor's tables, for local tests only.
--
-- Mirrors, in order, these files in the siswaspec-advisor repo (role, grants
-- and the \gexec step left out):
--   migrations/2026-12-03_advisor_tables.sql
--   migrations/2026-12-04_advisor_event_counts.sql
--   migrations/2026-12-13_admin_overview.sql
-- Used only by dev/test-local.sh. Never run it against a real database: the
-- advisor's own migrations create these tables there.

create table if not exists advisor_ip_usage (
    day      date    not null,
    ip_hash  text    not null check (length(ip_hash) between 16 and 64),
    messages integer not null default 0 check (messages >= 0),
    primary key (day, ip_hash)
);

create table if not exists advisor_spend (
    day date primary key,
    usd numeric(12, 6) not null default 0 check (usd >= 0)
);

create table if not exists advisor_counters (
    day   date    not null,
    name  text    not null check (name in ('chat_started', 'category', 'recommended', 'limit_hit', 'failover')),
    key   text    not null default '' check (length(key) <= 80),
    count integer not null default 0 check (count >= 0),
    primary key (day, name, key)
);

create table if not exists advisor_balance (
    checked_at    timestamptz primary key default now(),
    ok            boolean not null,
    available     boolean,
    amount        numeric(12,4),
    currency      text check (currency is null or length(currency) <= 8),
    daily_cap_usd numeric(8,2)
);

alter table advisor_counters drop constraint if exists advisor_counters_name_check;
alter table advisor_counters add constraint advisor_counters_name_check
    check (name in ('chat_started', 'category', 'recommended', 'limit_hit', 'failover', 'event', 'shop_click'));
