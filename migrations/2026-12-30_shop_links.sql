-- Rakan (partner shops): a shop's website and social media (2026-12-30). Run
-- once in the Railway database BEFORE merging the API change. Safe to run twice.
-- Design: the site repo, docs/specs/shop-links.md.
--
-- The links themselves are part of the card (partners.draft and live), so they
-- need nothing here. This only lets the daily totals count two more buttons.
begin;

alter table shop_taps drop constraint if exists shop_taps_kind_check;
alter table shop_taps add constraint shop_taps_kind_check check (kind in
    ('directions', 'phone', 'whatsapp', 'open', 'code', 'website', 'social'));

commit;
