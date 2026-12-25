-- Rakan (partner shops): the position a shop marks on the map, in its
-- application and when it asks to change its address (2026-12-26). Run once in
-- the Railway database BEFORE merging the API change. Safe to run twice.
--
-- Empty when the map did not load, and in everything sent before this.
begin;

alter table partner_applications
    add column if not exists lat double precision,
    add column if not exists lon double precision;
alter table partner_applications drop constraint if exists partner_applications_pin;
alter table partner_applications add constraint partner_applications_pin
    check ((lat is null) = (lon is null) and lat between 0.8 and 7.5 and lon between 99.5 and 119.5);

alter table partner_requests
    add column if not exists lat double precision,
    add column if not exists lon double precision;
alter table partner_requests drop constraint if exists partner_requests_pin;
alter table partner_requests add constraint partner_requests_pin
    check ((lat is null) = (lon is null) and lat between 0.8 and 7.5 and lon between 99.5 and 119.5
           and (lat is null or kind = 'address'));

commit;
