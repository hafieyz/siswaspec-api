-- Laptop aid for students (site repo, docs/specs/laptop-aid.md). Run once in the
-- Railway database BEFORE merging the API change. Safe to run again.
--
-- laptop_aids: what students see. link_bad_at: when the official page was gone.
-- aid_proposals: what OpenBot sent: a new aid, or changed facts of one. Nothing
--   in it reaches students until the owner approves it. rejected_key: whose aid,
--   its dates and its address, for knowing a rejected one again.
-- aid_reports: "Maklumat salah?", one per visitor and aid, as a scrambled code.
-- aid_taps: one total per aid, button and Malaysian day.
-- admin_aid_key: at most one key, only its SHA-256.
-- admin_log: accepts the new actions.
begin;

create table if not exists laptop_aids (
    id          text        primary key check (id ~ '^aid-[0-9a-f]{12}$'),
    data        jsonb       not null,
    rev         integer     not null default 1,
    hidden      boolean     not null default false,
    checked_on  date        not null,
    link_bad_at timestamptz,
    created_at  timestamptz not null default now()
);

create table if not exists aid_proposals (
    id           text        primary key check (id ~ '^ap-[0-9a-f]{12}$'),
    aid_id       text        references laptop_aids(id) on delete cascade,
    data         jsonb       not null,
    quote        text        not null,
    rev          integer     not null default 1,
    state        text        not null default 'waiting' check (state in ('waiting', 'approved', 'rejected')),
    created_at   timestamptz not null default now(),
    sent_at      timestamptz not null default now(),
    seen_on      date        not null,
    decided_at   timestamptz,
    rejected_key text,
    check ((state = 'waiting') = (decided_at is null)),
    check ((state = 'rejected') = (rejected_key is not null))
);
create unique index if not exists aid_proposals_one_change on aid_proposals (aid_id)
    where state = 'waiting' and aid_id is not null;
create index if not exists aid_proposals_rejected on aid_proposals (rejected_key);

create table if not exists aid_reports (
    aid_id     text        not null references laptop_aids(id) on delete cascade,
    reporter   text        not null check (length(reporter) between 16 and 64),
    created_at timestamptz not null default now(),
    primary key (aid_id, reporter)
);

create table if not exists aid_taps (
    day    date    not null,
    aid_id text    not null references laptop_aids(id) on delete cascade,
    kind   text    not null check (kind in ('page', 'whatsapp')),
    count  integer not null default 0 check (count >= 0),
    primary key (day, aid_id, kind)
);

create table if not exists admin_aid_key (
    id           int         primary key default 1 check (id = 1),
    key_hash     text        not null check (key_hash ~ '^[0-9a-f]{64}$'),
    created_at   timestamptz not null default now(),
    last_used_at timestamptz
);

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
     'branch-add', 'branch-approve', 'branch-reject', 'branch-save', 'branch-remove',
     'aid-add', 'aid-save', 'aid-hide', 'aid-show', 'aid-right', 'aid-opens',
     'aid-approve', 'aid-reject', 'aid-key-create', 'aid-key-revoke'));

commit;
