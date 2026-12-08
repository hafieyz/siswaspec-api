-- Local test schema: a throwaway copy of the production tables, for
-- dev/test-local.sh only. Never run this against Railway.
--
-- Rebuilt from main.py, db.py, models.py and migrations/ (the original
-- production schema.sql is not in this repo). The CHECKs mirror models.py;
-- the production database may name or word them differently.

create table course_requirements (
    category           text primary key,
    min_ram_gb         int not null,
    needs_discrete_gpu boolean not null,
    min_storage_gb     int not null,
    description        text not null
);

create table laptop_submissions (
    id              text primary key,
    name            text not null check (char_length(name) between 1 and 60),
    university      text not null check (char_length(university) between 1 and 120),
    course          text not null check (char_length(course) between 1 and 160),
    course_category text not null,
    laptop_brand    text not null check (char_length(laptop_brand) between 1 and 40),
    laptop_model    text not null check (char_length(laptop_model) between 1 and 80),
    cpu             text check (char_length(cpu) <= 80),
    gpu             text check (char_length(gpu) <= 80),
    ram_gb          int not null check (ram_gb between 2 and 256),
    storage_gb      int not null check (storage_gb between 64 and 8192),
    price_rm        int not null check (price_rm between 500 and 30000),
    rating          int not null check (rating between 1 and 5),
    review_text     text not null check (char_length(review_text) between 1 and 2000),
    helpful_count   int not null default 0 check (helpful_count >= 0),
    is_seed         boolean not null default false,
    status          text not null default 'approved' check (status in ('approved', 'pending', 'rejected')),
    created_at      timestamptz not null default now(),
    -- Replaced by migrations/2026-12-04_submission_categories_8.sql.
    constraint laptop_submissions_course_category_check
        check (course_category in ('CS', 'Engineering', 'Art-Design', 'Business-Humanities'))
);

create table qa_questions (
    id             text primary key,
    question_title text not null check (char_length(question_title) between 1 and 200),
    question_body  text not null check (char_length(question_body) between 1 and 2000),
    asked_by       text not null check (char_length(asked_by) between 1 and 60),
    course_tag     text check (char_length(course_tag) <= 60),
    is_seed        boolean not null default false,
    status         text not null default 'approved' check (status in ('approved', 'pending', 'rejected')),
    created_at     timestamptz not null default now()
);

create table qa_answers (
    id          text primary key,
    question_id text not null references qa_questions (id),
    body        text not null check (char_length(body) between 1 and 2000),
    answered_by text not null check (char_length(answered_by) between 1 and 60),
    is_seed     boolean not null default false,
    status      text not null default 'approved' check (status in ('approved', 'pending', 'rejected')),
    created_at  timestamptz not null default now()
);

create table survival_tips (
    id       text primary key,
    title    text not null,
    content  text not null,
    category text not null,
    icon     text
);

-- Seed rows the tests expect: the original 4 categories (the v2 migration
-- adds the rest), one hidden sample review, question and answer, and 6 tips.
insert into course_requirements values
('CS', 16, false, 512, 'Memerlukan RAM tinggi untuk IDE, Docker, VM'),
('Engineering', 16, true, 512, 'GPU diskrit diperlukan untuk CAD/simulation'),
('Art-Design', 16, true, 512, 'Skrin warna tepat untuk kerja kreatif'),
('Business-Humanities', 8, false, 256, 'Laptop ringan dengan bateri tahan lama mencukupi');

insert into laptop_submissions
    (id, name, university, course, course_category, laptop_brand, laptop_model,
     ram_gb, storage_gb, price_rm, rating, review_text, is_seed)
values ('seed-s1', 'Contoh', 'Universiti Contoh', 'Sains Komputer', 'CS', 'Contoh', 'Model 1',
        16, 512, 3000, 4, 'Ulasan contoh.', true);

insert into qa_questions (id, question_title, question_body, asked_by, is_seed)
values ('seed-q1', 'Soalan contoh?', 'Badan contoh.', 'Contoh', true);
insert into qa_answers (id, question_id, body, answered_by, is_seed)
values ('seed-a1', 'seed-q1', 'Jawapan contoh.', 'Contoh', true);

insert into survival_tips values
('t1', 'Tip 1', 'Isi.', 'CS', null),
('t2', 'Tip 2', 'Isi.', 'Engineering', null),
('t3', 'Tip 3', 'Isi.', 'Art-Design', null),
('t4', 'Tip 4', 'Isi.', 'Business-Humanities', null),
('t5', 'Tip 5', 'Isi.', 'General', null),
('t6', 'Tip 6', 'Isi.', 'General', null);
