-- Rakan (partner shops): the SSM certificate (2026-12-28). Run once in the
-- Railway database BEFORE merging the API change. Safe to run twice.
-- Design: the site repo, docs/specs/ssm-certificate.md.
--
-- partner_certificates: a file that waits for the owner, at most one for each
--   shop. The picture is certificates/{id}.webp in the photo bucket. gone: nobody
--   can open it any more, and its file is about to be deleted.
-- partners.cert_*: the last check. No expiry date: a Sdn. Bhd. or PLT.
--   cert_reason: why the last file was refused; the shop sees it.
-- address_checked_on may be empty for a shop without premises: its address is
--   checked together with its certificate.
begin;

create table if not exists partner_certificates (
    id         text primary key check (id ~ '^[0-9a-f]{32}$'),
    partner_id text not null references partners(id) on delete cascade,
    gone       boolean not null default false,
    created_at timestamptz not null default now()
);
create unique index if not exists partner_certificates_one_waiting on partner_certificates (partner_id)
    where not gone;

alter table partners
    add column if not exists cert_checked_on date,
    add column if not exists cert_expires_on date,
    add column if not exists cert_asked_on   date,
    add column if not exists cert_wait_until date,
    add column if not exists cert_reason     text;
alter table partners drop constraint if exists partners_cert_dates;
alter table partners add constraint partners_cert_dates
    check (cert_expires_on is null or (cert_checked_on is not null and cert_expires_on > cert_checked_on));
alter table partners drop constraint if exists partners_cert_reason;
alter table partners add constraint partners_cert_reason
    check (cert_reason in ('blurry', 'expired', 'mismatch', 'ic', 'other', 'unchecked'));

alter table partners alter column address_checked_on drop not null;
alter table partners drop constraint if exists partners_address_checked;
alter table partners add constraint partners_address_checked
    check (address_checked_on is not null or reach is not null);

alter table admin_log drop constraint if exists admin_log_action_check;
alter table admin_log add constraint admin_log_action_check check (action in
    ('login', 'logout', 'hide', 'unhide', 'delete', 'photo-approve', 'photo-reject', 'photo-remove',
     'application-approve', 'application-status', 'application-delete',
     'partner-create', 'partner-details', 'partner-draft', 'partner-photo', 'partner-publish',
     'partner-hide', 'partner-end', 'partner-term', 'partner-delete',
     'partner-link', 'partner-logout', 'partner-reject', 'partner-request',
     'bot-key-create', 'bot-key-revoke',
     'certificate-verify', 'certificate-reject', 'certificate-ask', 'certificate-seen',
     'certificate-wait'));

commit;
