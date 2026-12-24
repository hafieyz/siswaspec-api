-- Rakan (partner shops), part A: applications and partner cards (2026-12-25).
-- Run once in the Railway database BEFORE merging the API change. Until it
-- runs, the new routes answer 503 and the rest of the site works as before.
-- Safe to run twice.
--
-- partner_applications: what a shop sent on Jadi Rakan. Deleted when approved
--   (the details move to partners), and after 90 days or 12 months otherwise.
-- partners: private details are columns. The card is one JSON value kept
--   twice: draft (being edited) and live (what students see). Publishing
--   copies draft to live.
-- partner_photos: id also names the two files in the bucket. gone means the
--   photo is off the card and its files are waiting to be deleted.
-- admin_log: accepts the new actions.
begin;

create table if not exists partner_applications (
    id            text primary key,
    shop_name     text not null check (length(shop_name) between 1 and 80),
    address       text not null check (length(address) between 1 and 300),
    area          text not null check (length(area) between 1 and 80),
    contact_name  text not null check (length(contact_name) between 1 and 80),
    contact_phone text not null check (contact_phone ~ '^60[0-9]{8,10}$'),
    ssm           text not null check (length(ssm) between 5 and 40),
    ssm_key       text not null,
    services      text[] not null,
    status        text not null default 'new'
                  check (status in ('new', 'info', 'waitlist', 'rejected')),
    reason        text check (reason in ('area', 'ssm', 'address', 'details')),
    created_at    timestamptz not null default now(),
    decided_at    timestamptz,
    check ((status = 'rejected') = (reason is not null))
);

create table if not exists partners (
    id                 text primary key check (id ~ '^rk-[0-9a-f]{12}$'),
    shop_id            text check (shop_id ~ '^[a-z0-9][a-z0-9-]{1,59}$'),
    contact_name       text not null check (length(contact_name) between 1 and 80),
    contact_phone      text not null check (contact_phone ~ '^60[0-9]{8,10}$'),
    ssm                text not null check (length(ssm) between 5 and 40),
    ssm_key            text not null,
    address            text not null check (length(address) between 1 and 300),
    lat                double precision not null check (lat between 0.8 and 7.5),
    lon                double precision not null check (lon between 99.5 and 119.5),
    notes              text not null default '' check (length(notes) <= 500),
    agreed_on          date not null,
    ssm_checked_on     date not null,
    address_checked_on date not null,
    status             text not null default 'draft'
                       check (status in ('draft', 'published', 'ended')),
    draft              jsonb not null,
    live               jsonb,
    rev                integer not null default 1,
    plan               text not null default 'trial' check (plan in ('trial', 'paid')),
    amount_rm          integer check (amount_rm between 1 and 9999),
    paid_on            date,
    starts_on          date,
    ends_on            date,
    ended_on           date,
    created_at         timestamptz not null default now(),
    published_at       timestamptz,
    check (status <> 'published' or (live is not null and ends_on is not null)),
    check (status = 'published' or live is null),
    check ((status = 'ended') = (ended_on is not null))
);

-- A shop on our list belongs to one partner at a time.
create unique index if not exists partners_one_per_listing on partners (shop_id)
    where status <> 'ended';

create table if not exists partner_photos (
    id         text primary key check (id ~ '^[0-9a-f]{32}$'),
    partner_id text not null references partners(id) on delete cascade,
    gone       boolean not null default false,
    created_at timestamptz not null default now()
);
create index if not exists partner_photos_partner on partner_photos (partner_id);

alter table admin_log drop constraint if exists admin_log_action_check;
alter table admin_log add constraint admin_log_action_check check (action in
    ('login', 'logout', 'hide', 'unhide', 'photo-approve', 'photo-reject', 'photo-remove',
     'application-approve', 'application-status', 'application-delete',
     'partner-create', 'partner-details', 'partner-draft', 'partner-photo', 'partner-publish',
     'partner-hide', 'partner-end', 'partner-term', 'partner-delete'));

commit;
