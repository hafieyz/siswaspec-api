-- Reviews in "Lain-lain" (Other): a course that fits none of the 8 categories.
--
-- Widens the course_category CHECK on laptop_submissions to the 8 categories
-- plus 'Other', matching CourseCategory in models.py. Other has no
-- course_requirements row on purpose: it never sets laptop needs.
--
-- Safe to run more than once. Runs in one transaction, so if anything fails
-- nothing changes.
--
--   psql -U siswaspec -d siswaspec -v ON_ERROR_STOP=1 -f migrations/2026-12-18_submission_category_other.sql

begin;

alter table laptop_submissions drop constraint if exists laptop_submissions_course_category_check;

alter table laptop_submissions add constraint laptop_submissions_course_category_check
    check (course_category in ('CS', 'Data-Science-AI', 'Engineering', 'Architecture', 'Art-Design',
                               'Multimedia-Film', 'Health-Medicine', 'Business-Humanities', 'Other'));

commit;

-- Check: should show laptop_submissions_course_category_check with all 9.
-- select conname, pg_get_constraintdef(oid) from pg_constraint
-- where conrelid = 'laptop_submissions'::regclass and contype = 'c';
