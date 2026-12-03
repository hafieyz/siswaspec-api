-- Course requirements v2 (AI advisor spec, decisions Q2/Q17/Q18/Q23).
--
-- Adds typical software, supported operating systems and source links to each
-- category, and adds 4 new categories. The numeric minimums of the existing
-- rows are left as they are, with one owner-approved exception: Art-Design no
-- longer requires a discrete GPU (Photoshop, Illustrator and Figma run well on
-- integrated graphics and Apple silicon).
--
-- Safe to re-run: every step is idempotent. Runs in one transaction, so a
-- failure leaves the table untouched.
--
-- Run once against the Railway Postgres:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/2026-12-03_course_requirements_v2.sql

begin;

alter table course_requirements
    add column if not exists typical_software text[] not null default '{}',
    add column if not exists supported_os     text[] not null default '{windows,macos}',
    add column if not exists source_urls      text[] not null default '{}';

-- Only these four OS names are meaningful to the advisor's filter.
alter table course_requirements
    drop constraint if exists course_requirements_supported_os_check;
alter table course_requirements
    add constraint course_requirements_supported_os_check
    check (supported_os <@ array['windows', 'macos', 'chromeos', 'linux']::text[]
           and cardinality(supported_os) >= 1);

-- The original schema may restrict `category` to the first 4 names. Drop any
-- CHECK constraint on this table that mentions `category`, so the new
-- categories can be inserted. Non-category checks are left alone.
do $$
declare c record;
begin
    for c in
        select conname
        from pg_constraint
        where conrelid = 'course_requirements'::regclass
          and contype = 'c'
          and pg_get_constraintdef(oid) ilike '%category%'
    loop
        execute format('alter table course_requirements drop constraint %I', c.conname);
    end loop;
end $$;

-- Desired rows. For existing categories only the three new columns are
-- written, except the Art-Design update below.
create temporary table _req (
    category           text primary key,
    min_ram_gb         int,
    needs_discrete_gpu boolean,
    min_storage_gb     int,
    description        text,
    typical_software   text[],
    supported_os       text[],
    source_urls        text[]
) on commit drop;

insert into _req values
('CS', 16, false, 512,
 'Memerlukan RAM tinggi untuk IDE, Docker, VM',
 array['VS Code', 'IntelliJ IDEA', 'Android Studio', 'Docker Desktop', 'Python'],
 array['windows', 'macos', 'linux'],
 array['https://developer.android.com/studio/install',
       'https://docs.docker.com/desktop/setup/install/windows-install/']),
('Engineering', 16, true, 512,
 'GPU diskrit diperlukan untuk CAD/simulation',
 array['SOLIDWORKS', 'AutoCAD', 'MATLAB', 'ANSYS Student'],
 array['windows'],
 array['https://www.solidworks.com/support/system-requirements',
       'https://www.mathworks.com/support/sysreq',
       'https://autodesk.com/support/technical/article/System-requirements-for-AutoCAD-2025-including-Specialized-Toolsets']),
('Architecture', 16, true, 512,
 'Revit dan AutoCAD hanya untuk Windows; GPU diskrit dengan 4GB VRAM untuk model 3D',
 array['Revit', 'AutoCAD', 'SketchUp', 'Enscape/Lumion'],
 array['windows'],
 array['https://www.autodesk.com/products/revit/product-details',
       'https://www.autodesk.com/blogs/aec/2025/04/09/accelerated-graphics-tech-preview-revit-2026/']),
('Art-Design', 16, false, 512,
 'RAM 16GB dan skrin warna tepat untuk kerja kreatif; grafik terbina atau Apple silicon mencukupi',
 array['Photoshop', 'Illustrator', 'InDesign', 'Figma'],
 array['windows', 'macos'],
 array['https://helpx.adobe.com/photoshop/system-requirements.html']),
('Multimedia-Film', 16, true, 1024,
 'Suntingan video dan 3D: GPU 4GB+ (atau Apple silicon) dan storan besar untuk projek video',
 array['Premiere Pro', 'After Effects', 'DaVinci Resolve', 'Blender'],
 array['windows', 'macos'],
 array['https://helpx.adobe.com/premiere/desktop/get-started/technical-requirements/adobe-premiere-pro-technical-requirements.html',
       'https://www.blender.org/download/requirements/']),
('Health-Medicine', 8, false, 256,
 'Laptop ringan untuk nota, kuliah video dan aplikasi anatomi; semak perisian peperiksaan fakulti',
 array['Microsoft 365', 'University LMS', 'Complete Anatomy', 'Online exam software'],
 array['windows', 'macos'],
 array['https://support.microsoft.com/en-us/office/system-requirements/system-requirements-for-microsoft-365-for-home-use']),
('Data-Science-AI', 16, false, 512,
 'RAM 16GB untuk data besar; latihan model berat biasanya di Google Colab. Power BI hanya Windows',
 array['Python/Jupyter', 'RStudio', 'SPSS', 'Tableau', 'Power BI Desktop'],
 array['windows', 'macos', 'linux'],
 array['https://it.cornell.edu/software-licensing/spss-licensing',
       'https://developer.apple.com/metal/pytorch']),
('Business-Humanities', 8, false, 256,
 'Laptop ringan dengan bateri tahan lama mencukupi',
 array['Microsoft 365', 'SPSS', 'Zoom/Teams'],
 array['windows', 'macos'],
 array['https://support.microsoft.com/en-us/office/system-requirements/system-requirements-for-microsoft-365-for-home-use',
       'https://it.cornell.edu/software-licensing/spss-licensing']);

-- Owner-approved change to an existing row (decision 2026-12-03, flag 1).
update course_requirements cr
set needs_discrete_gpu = r.needs_discrete_gpu,
    description        = r.description
from _req r
where cr.category = r.category and r.category = 'Art-Design';

-- Existing rows: write the new columns.
update course_requirements cr
set typical_software = r.typical_software,
    supported_os     = r.supported_os,
    source_urls      = r.source_urls
from _req r
where cr.category = r.category;

-- New rows: insert in full.
insert into course_requirements
    (category, min_ram_gb, needs_discrete_gpu, min_storage_gb, description,
     typical_software, supported_os, source_urls)
select category, min_ram_gb, needs_discrete_gpu, min_storage_gb, description,
       typical_software, supported_os, source_urls
from _req r
where not exists (select 1 from course_requirements cr where cr.category = r.category);

commit;
