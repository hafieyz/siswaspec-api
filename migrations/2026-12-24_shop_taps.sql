-- Taps on the nearby shops' buttons (site repo,
-- docs/superpowers/specs/2026-12-24-rakan-shops-design.md, "Counting").
-- Run once in the Railway database BEFORE merging the API change. Until it
-- runs, POST /api/shops/.../tap/... answers 503 and the page works as usual.
--
-- One total per shop, button and Malaysian day. Nothing about the visitor is
-- stored. whatsapp, open and code are for partner shops (step 2).
begin;

create table if not exists shop_taps (
    day     date    not null,
    shop_id text    not null check (shop_id ~ '^[a-z0-9][a-z0-9-]{1,59}$'),
    kind    text    not null check (kind in ('directions', 'phone', 'whatsapp', 'open', 'code')),
    count   integer not null default 0 check (count >= 0),
    primary key (day, shop_id, kind)
);

commit;
