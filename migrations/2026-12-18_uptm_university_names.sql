-- One-time fix: merge the six spellings of UPTM that students typed before
-- the share form had a university list (site repo docs/specs/university-list.md).
-- They all become the official name on the list, 'Universiti Poly-Tech Malaysia',
-- so the leaderboard counts UPTM once.
--
-- Only these exact six values change, and only on real posts (is_seed = false).
-- Nothing is deleted. One transaction: the first select shows the rows that
-- will change (expect 6 today), the last shows the result.
--
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/2026-12-18_uptm_university_names.sql

begin;

-- Before: the rows that will change.
select id, university, status from laptop_submissions
 where not is_seed and university in (
   'Universiti polytech malaysia', 'University Poly-Tech Malaysia UPTM',
   'Universiti Poly Tech Malaysia', 'UNIVERSITI POLY-TECH MALAYSIA',
   'UPTM', 'University Poly-Tech Malaysia')
 order by created_at;

update laptop_submissions set university = 'Universiti Poly-Tech Malaysia'
 where not is_seed and university in (
   'Universiti polytech malaysia', 'University Poly-Tech Malaysia UPTM',
   'Universiti Poly Tech Malaysia', 'UNIVERSITI POLY-TECH MALAYSIA',
   'UPTM', 'University Poly-Tech Malaysia');

-- After: every university name on real posts, with its count.
select university, count(*) from laptop_submissions
 where not is_seed group by 1 order by 2 desc, 1;

commit;
