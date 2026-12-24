-- Photos on reviews (2026-12-24). Run once in the Railway database BEFORE
-- adding the PHOTO_* variables. Until both are done, photos stay off and
-- reviews work as before.
--
-- submission_photos: at most one photo per review. file_key names its two
--   files in the bucket. 'deleting' means the bucket could not be reached
--   while the owner deleted it: never public, waiting for another try.
-- photo_upload_codes: the one-time code that lets the browser that has just
--   posted a review add its photo. Only a SHA-256 of the code is kept.
-- admin_log: accepts the three photo actions.
begin;

create table if not exists submission_photos (
    submission_id text primary key references laptop_submissions(id) on delete cascade,
    file_key      text not null unique check (file_key ~ '^[0-9a-f]{32}$'),
    status        text not null default 'pending' check (status in ('pending', 'approved', 'deleting')),
    created_at    timestamptz not null default now(),
    approved_at   timestamptz
);

create table if not exists photo_upload_codes (
    submission_id text primary key references laptop_submissions(id) on delete cascade,
    code_hash     text not null check (length(code_hash) = 64),
    expires_at    timestamptz not null
);

alter table admin_log drop constraint if exists admin_log_action_check;
alter table admin_log add constraint admin_log_action_check check (action in
    ('login', 'logout', 'hide', 'unhide', 'photo-approve', 'photo-reject', 'photo-remove'));

commit;
