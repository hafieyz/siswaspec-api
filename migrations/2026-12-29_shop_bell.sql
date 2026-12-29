-- Rakan (partner shops): the bell on the shop's own page (2026-12-29). Run once
-- in the Railway database BEFORE merging the API change. Safe to run twice.
-- Design: the site repo, docs/specs/shop-bell.md.
--
-- partner_messages: what the owner wrote. partner_id empty: to every shop that
--   was live at that moment; sent_to says how many.
-- partner_notices: one row for each shop that is told something, also for a
--   message to all. facts: dates, parts, a reason; the page writes the words.
--   ref: what it is about (a request, an end date), so that it comes only once
--   and can be taken back. seen_at: when the shop opened its list.
-- Both are deleted after 90 days, and with the shop.
begin;

create table if not exists partner_messages (
    id         text primary key check (id ~ '^[0-9a-f]{32}$'),
    partner_id text references partners(id) on delete cascade,
    title      text not null,
    body       text not null,
    title_en   text,
    body_en    text,
    go         text,
    sent_to    int  not null,
    created_at timestamptz not null default now(),
    check ((title_en is null) = (body_en is null))
);

create table if not exists partner_notices (
    id         bigint generated always as identity primary key,
    partner_id text  not null references partners(id) on delete cascade,
    kind       text  not null,
    facts      jsonb not null default '{}',
    message_id text  references partner_messages(id) on delete cascade,
    ref        text,
    seen_at    timestamptz,
    created_at timestamptz not null default now(),
    unique (partner_id, ref),
    check ((kind = 'message') = (message_id is not null))
);
create index if not exists partner_notices_list on partner_notices (partner_id, id desc);
create index if not exists partner_notices_message on partner_notices (message_id)
    where message_id is not null;

alter table admin_log drop constraint if exists admin_log_action_check;
alter table admin_log add constraint admin_log_action_check check (action in
    ('login', 'logout', 'hide', 'unhide', 'delete', 'photo-approve', 'photo-reject', 'photo-remove',
     'application-approve', 'application-status', 'application-delete',
     'partner-create', 'partner-details', 'partner-draft', 'partner-photo', 'partner-publish',
     'partner-hide', 'partner-end', 'partner-term', 'partner-delete',
     'partner-link', 'partner-logout', 'partner-reject', 'partner-request',
     'bot-key-create', 'bot-key-revoke',
     'certificate-verify', 'certificate-reject', 'certificate-ask', 'certificate-seen',
     'certificate-wait', 'message-send', 'message-delete'));

commit;
