-- Rakan (partner shops): branches (2026-12-31). Run once in the Railway database
-- BEFORE merging the API change. Safe to run twice.
-- Design: the site repo, docs/specs/shop-branches.md.
--
-- partner_branches: every place of a shop besides its main one. draft and live
--   have the same shape, as on partners: area, address, position, hours, phone,
--   WhatsApp (empty: the main branch's) and photos. live is empty until the owner
--   approves. sent_at: it waits for the owner. reject_reason: the shop sees it.
--   shop_id: the shop on our list that it is, if any.
-- partner_branch_photos: like partner_photos, in a table of its own, so that
--   saving the shop's card never deletes a branch's photo.
-- partner_applications: one more reason for a rejection, "it is a branch".
-- admin_log: accepts the new actions.
begin;

create table if not exists partner_branches (
    id            text primary key check (id ~ '^br-[0-9a-f]{12}$'),
    partner_id    text not null references partners(id) on delete cascade,
    shop_id       text check (shop_id ~ '^[a-z0-9][a-z0-9-]{1,59}$'),
    draft         jsonb not null,
    live          jsonb,
    rev           integer not null default 1,
    sent_at       timestamptz,
    reject_reason text,
    closed_day    date,
    closed_from   date,
    closed_to     date,
    created_at    timestamptz not null default now(),
    check (sent_at is null or reject_reason is null),
    check ((closed_from is null) = (closed_to is null))
);
create index if not exists partner_branches_partner on partner_branches (partner_id);

create table if not exists partner_branch_photos (
    id         text primary key check (id ~ '^[0-9a-f]{32}$'),
    partner_id text not null references partners(id) on delete cascade,
    gone       boolean not null default false,
    created_at timestamptz not null default now()
);
create index if not exists partner_branch_photos_partner on partner_branch_photos (partner_id);

alter table partner_applications drop constraint if exists partner_applications_reason_check;
alter table partner_applications add constraint partner_applications_reason_check
    check (reason in ('area', 'ssm', 'address', 'details', 'branch'));

alter table admin_log drop constraint if exists admin_log_action_check;
alter table admin_log add constraint admin_log_action_check check (action in
    ('login', 'logout', 'hide', 'unhide', 'delete', 'photo-approve', 'photo-reject', 'photo-remove',
     'application-approve', 'application-status', 'application-delete',
     'partner-create', 'partner-details', 'partner-draft', 'partner-photo', 'partner-publish',
     'partner-hide', 'partner-end', 'partner-term', 'partner-delete',
     'partner-link', 'partner-logout', 'partner-reject', 'partner-request',
     'bot-key-create', 'bot-key-revoke',
     'certificate-verify', 'certificate-reject', 'certificate-ask', 'certificate-seen',
     'certificate-wait', 'message-send', 'message-delete',
     'branch-add', 'branch-approve', 'branch-reject', 'branch-save', 'branch-remove'));

commit;
