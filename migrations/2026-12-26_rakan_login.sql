-- Rakan (partner shops), part B: shop login, waiting changes, requests and
-- closing dates (2026-12-26). Run once in the Railway database BEFORE merging
-- the API change. Safe to run twice.
--
-- partners: sent_at is set while the shop's changes wait for the owner;
--   reject_reason is what the owner answered last time. Passwords are kept
--   only as a scrypt hash.
-- partner_links and partner_sessions keep a hash of the code, never the code.
-- partner_requests: what a shop asked the owner to do. Deleted 90 days after
--   the owner decided.
begin;

alter table partners
    add column if not exists password_hash text,
    add column if not exists sent_at       timestamptz,
    add column if not exists reject_reason text,
    add column if not exists closed_day    date,
    add column if not exists closed_from   date,
    add column if not exists closed_to     date;
alter table partners drop constraint if exists partners_reject_reason_length;
alter table partners add constraint partners_reject_reason_length
    check (length(reject_reason) between 1 and 300);
alter table partners drop constraint if exists partners_closing_dates;
alter table partners add constraint partners_closing_dates
    check ((closed_from is null) = (closed_to is null) and closed_from <= closed_to);

-- One link per shop: a new one replaces the old one.
create table if not exists partner_links (
    partner_id text primary key references partners(id) on delete cascade,
    code_hash  text not null unique,
    expires_at timestamptz not null
);

create table if not exists partner_sessions (
    token_hash text primary key,
    partner_id text not null references partners(id) on delete cascade,
    expires_at timestamptz not null
);
create index if not exists partner_sessions_partner on partner_sessions (partner_id);

create table if not exists partner_requests (
    id         text primary key,
    partner_id text not null references partners(id) on delete cascade,
    kind       text not null check (kind in ('password', 'address', 'number', 'continue')),
    value      text check (length(value) between 1 and 300),
    status     text not null default 'open' check (status in ('open', 'done', 'dismissed')),
    created_at timestamptz not null default now(),
    decided_at timestamptz,
    check ((value is not null) = (kind in ('address', 'number'))),
    check ((status = 'open') = (decided_at is null))
);
-- One open request of each kind per shop.
create unique index if not exists partner_requests_one_open on partner_requests (partner_id, kind)
    where status = 'open';

alter table admin_log drop constraint if exists admin_log_action_check;
alter table admin_log add constraint admin_log_action_check check (action in
    ('login', 'logout', 'hide', 'unhide', 'photo-approve', 'photo-reject', 'photo-remove',
     'application-approve', 'application-status', 'application-delete',
     'partner-create', 'partner-details', 'partner-draft', 'partner-photo', 'partner-publish',
     'partner-hide', 'partner-end', 'partner-term', 'partner-delete',
     'partner-link', 'partner-logout', 'partner-reject', 'partner-request'));

commit;
