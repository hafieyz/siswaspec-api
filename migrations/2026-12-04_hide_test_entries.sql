-- Hide the two test entries made while building the site (real-data-only spec,
-- site repo docs/specs/real-data-only.md). Nothing is deleted: the rows stay,
-- with a status that the API never serves (reads require status = 'approved').
--
--   review    s303b7a47061d  (2026-07-31, test text)
--   question  qa54cc5575403  "Test" (2026-07-30) and its answer a6647e7cdaac1
--
-- Each update is pinned to the id AND to is_seed = false, so it touches only
-- these rows. Runs in one transaction: if the status value is not allowed by a
-- CHECK constraint, nothing changes; run the query at the bottom and send the
-- allowed values.
--
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/2026-12-04_hide_test_entries.sql

begin;

update laptop_submissions set status = 'rejected'
 where id = 's303b7a47061d' and not is_seed;

update qa_answers set status = 'rejected'
 where question_id = 'qa54cc5575403' and not is_seed;

update qa_questions set status = 'rejected'
 where id = 'qa54cc5575403' and not is_seed;

-- Expect: 1 review, 1 question, 1 answer.
select 'laptop_submissions' as t, id, status from laptop_submissions where id = 's303b7a47061d'
union all
select 'qa_questions', id, status from qa_questions where id = 'qa54cc5575403'
union all
select 'qa_answers', id, status from qa_answers where question_id = 'qa54cc5575403';

commit;

-- If the updates fail on a CHECK constraint, this lists the allowed values:
--   select conrelid::regclass, pg_get_constraintdef(oid) from pg_constraint
--    where contype = 'c' and pg_get_constraintdef(oid) ilike '%status%';
