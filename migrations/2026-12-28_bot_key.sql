-- The key OpenBot uses to read the owner's notices. Run once in the Railway
-- database BEFORE merging the API change. Safe to run again.
--
-- admin_bot_key: at most one key. Only its SHA-256 is kept, never the key.
-- admin_log: accepts the two new actions.
begin;

create table if not exists admin_bot_key (
    id           int primary key default 1 check (id = 1),
    key_hash     text not null check (key_hash ~ '^[0-9a-f]{64}$'),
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
     'bot-key-create', 'bot-key-revoke'));

commit;
