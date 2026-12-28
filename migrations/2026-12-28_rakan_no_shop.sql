-- Rakan (partner shops): shops without premises (2026-12-28). Run once in the
-- Railway database BEFORE merging the API change. Safe to run twice.
--
-- reach: how such a shop serves students and which campuses it reaches, as
--   {"ways": ["visit", "campus", "post"], "campuses": ["uptm"]}. Empty for a
--   shop students can go to, which is every row made before this. In an
--   application or a request it also has "other": a campus not on our list.
-- A row has an address, or a reach, never both and never neither. A partner
-- with a reach has no position and no listing on the map.
begin;

alter table partner_applications add column if not exists reach jsonb;
alter table partner_applications alter column address drop not null;
alter table partner_applications drop constraint if exists partner_applications_place;
alter table partner_applications add constraint partner_applications_place
    check (case when reach is null then address is not null
                else jsonb_typeof(reach) = 'object' and address is null and lat is null end);

alter table partners add column if not exists reach jsonb;
alter table partners alter column address drop not null, alter column lat drop not null,
    alter column lon drop not null;
alter table partners drop constraint if exists partners_place;
alter table partners add constraint partners_place
    check (case when reach is null then address is not null and lat is not null and lon is not null
                else jsonb_typeof(reach) = 'object' and address is null and lat is null
                     and lon is null and shop_id is null end);

alter table partner_requests add column if not exists reach jsonb;
alter table partner_requests drop constraint if exists partner_requests_reach;
alter table partner_requests add constraint partner_requests_reach
    check (reach is null or (jsonb_typeof(reach) = 'object' and kind = 'address' and lat is null));

commit;
