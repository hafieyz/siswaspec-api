"""Applications from the Jadi Rakan page, before anyone is a partner.

The sender always gets the same answer, also for a repeated phone or SSM
number: only the owner is told, so the form can't show who has applied.
"""
import secrets

from psycopg.types.json import Jsonb

import db
import rakan_rules as rules

WAITING_MAX = 300
REJECTED_DAYS = 90
LONG_MONTHS = 12  # outside the area, or on the waiting list: we may open there


class Paused(Exception):
    """Too many applications are waiting for the owner."""


def add(a: rules.ApplicationIn) -> None:
    with db.pool().connection() as conn:
        n = conn.execute("select count(*) as n from partner_applications "
                         "where status = 'new'").fetchone()['n']
        if n >= WAITING_MAX:
            raise Paused
        aid = secrets.token_hex(8)
        row = {'id': aid, 'shop_name': a.shopName, 'address': a.address, 'area': a.area,
               'contact_name': a.contactName, 'contact_phone': a.whatsapp, 'ssm': a.ssm,
               'ssm_key': rules.ssm_key(a.ssm), 'services': a.services}
        # Only when given: without them, their columns are not needed.
        if a.lat is not None:
            row |= {'lat': a.lat, 'lon': a.lon}
        if a.reach:
            row['reach'] = Jsonb(a.reach.model_dump())
        conn.execute(f"insert into partner_applications ({', '.join(row)}) "
                     f"values ({', '.join(f'%({k})s' for k in row)})", row)


def for_owner() -> list[dict]:
    """Waiting first, oldest first. repeat: the phone or SSM number is also in
    another application or belongs to a partner. branch_of: the shop with the same
    SSM number, when both have premises, so this may be one of its branches."""
    with db.pool().connection() as conn:
        return conn.execute("""
            select a.*, exists (
                select 1 from partner_applications b where b.id <> a.id
                and (b.contact_phone = a.contact_phone or b.ssm_key = a.ssm_key)
            ) or exists (
                select 1 from partners p
                where p.contact_phone = a.contact_phone or p.ssm_key = a.ssm_key
            ) as repeat, (
                select coalesce(p.live->>'name', p.draft->>'name') from partners p
                where p.ssm_key = a.ssm_key and p.status <> 'ended'
                and to_jsonb(p)->>'reach' is null  -- also before that column exists
                and to_jsonb(a)->>'reach' is null order by p.created_at limit 1
            ) as branch_of
            from partner_applications a order by a.created_at, a.id""").fetchall()


def set_status(app_id: str, status: str, reason: str | None) -> bool:
    with db.pool().connection() as conn:
        return conn.execute(
            'update partner_applications set status = %(s)s, reason = %(r)s, '
            "decided_at = case when %(s)s = 'new' then null else now() end where id = %(id)s",
            {'s': status, 'r': reason, 'id': app_id}).rowcount == 1


def delete(app_id: str) -> bool:
    with db.pool().connection() as conn:
        return conn.execute('delete from partner_applications where id = %s',
                            (app_id,)).rowcount == 1


def delete_old(conn, day) -> None:
    long_ago = rules.add_months(day, -LONG_MONTHS)
    conn.execute(
        'delete from partner_applications where '
        "(status = 'rejected' and reason <> 'area' "
        " and (decided_at at time zone 'Asia/Kuala_Lumpur')::date < %(day)s - %(days)s) "
        "or ((status = 'waitlist' or reason = 'area') "
        " and (decided_at at time zone 'Asia/Kuala_Lumpur')::date < %(long)s)",
        {'day': day, 'days': REJECTED_DAYS, 'long': long_ago})
