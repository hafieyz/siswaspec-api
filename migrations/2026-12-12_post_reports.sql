-- "Laporkan" (site audit, 2026-12-12). Run once in the Railway database
-- BEFORE merging the API change. Until it runs, POST .../report answers 503.
--
-- One row per visitor per post. The visitor is a salted hash of the IP,
-- never the IP. The API hides a post (status = 'pending') when 3 different
-- visitors have reported it; restore one with:
--   update laptop_submissions set status = 'approved' where id = '<id>';
--   (or qa_questions / qa_answers)
begin;

create table if not exists post_reports (
    kind       text        not null check (kind in ('submission', 'question', 'answer')),
    post_id    text        not null check (length(post_id) between 1 and 64),
    reporter   text        not null check (length(reporter) between 16 and 64),
    created_at timestamptz not null default now(),
    primary key (kind, post_id, reporter)
);

create index if not exists post_reports_recent on post_reports (created_at desc);

commit;
