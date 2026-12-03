-- Reviews in all 8 course categories (UI/UX spec, Phase 3b).
--
-- Safe to run whether or not laptop_submissions already has a CHECK on
-- course_category: it drops any such check (whatever its name) and adds one
-- that matches CourseCategory in models.py. Runs in one transaction, so if
-- anything fails (for example an existing row with an unexpected category)
-- nothing changes.
--
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/2026-12-04_submission_categories_8.sql
--
-- It prints what it found and did as NOTICE lines.

begin;

do $$
declare
    col_type text;
    r record;
begin
    select data_type into col_type
    from information_schema.columns
    where table_name = 'laptop_submissions' and column_name = 'course_category';
    if col_type is null then
        raise exception 'laptop_submissions.course_category not found';
    end if;
    if col_type = 'USER-DEFINED' then
        raise exception 'course_category is an enum type, not text: this migration does not handle that';
    end if;

    for r in
        select conname, pg_get_constraintdef(oid) as def
        from pg_constraint
        where conrelid = 'laptop_submissions'::regclass and contype = 'c'
          and pg_get_constraintdef(oid) ilike '%course_category%'
    loop
        raise notice 'dropping old check %: %', r.conname, r.def;
        execute format('alter table laptop_submissions drop constraint %I', r.conname);
    end loop;
end $$;

alter table laptop_submissions add constraint laptop_submissions_course_category_check
    check (course_category in ('CS', 'Data-Science-AI', 'Engineering', 'Architecture', 'Art-Design',
                               'Multimedia-Film', 'Health-Medicine', 'Business-Humanities'));

commit;

-- Check: should show laptop_submissions_course_category_check with all 8.
-- select conname, pg_get_constraintdef(oid) from pg_constraint
-- where conrelid = 'laptop_submissions'::regclass and contype = 'c';
