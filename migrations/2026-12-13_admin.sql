-- Admin login state (admin dashboard, 2026-12-13). Run once in the Railway
-- database BEFORE merging the admin API change. Until it runs, the admin
-- routes cannot record logins or actions.
--
-- admin_state: one row (id = 1) holding the failed-login counter, the lockout
--   end time and the last TOTP step accepted (so a code works only once).
-- admin_used_recovery: recovery codes already spent (SHA-256 hex of the code).
-- admin_log: every login, logout, hide and unhide. ip_hash is a salted hash,
--   never an IP.
begin;

create table if not exists admin_log (
    id      bigserial   primary key,
    at      timestamptz not null default now(),
    action  text        not null check (action in ('login', 'logout', 'hide', 'unhide')),
    ok      boolean     not null,
    kind    text,
    post_id text,
    detail  text        not null default '' check (length(detail) <= 200),
    ip_hash text        not null default ''
);

create index if not exists admin_log_recent on admin_log (at desc);

create table if not exists admin_state (
    id           int         primary key check (id = 1),
    failures     int         not null default 0,
    locked_until timestamptz,
    last_step    bigint      not null default 0
);

insert into admin_state (id) values (1) on conflict do nothing;

create table if not exists admin_used_recovery (
    hash    text        primary key,
    used_at timestamptz not null default now()
);

commit;
