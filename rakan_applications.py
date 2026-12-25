"""Applications from the Jadi Rakan page, before anyone is a partner.

The sender always gets the same answer, also for a repeated phone or SSM
number: only the owner is told, so the form can't show who has applied.
"""
import secrets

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
        conn.execute(
            'insert into partner_applications (id, shop_name, address, area, contact_name, '
            'contact_phone, ssm, ssm_key, services) values (%s, %s, %s, %s, %s, %s, %s, %s, %s)',
            (aid, a.shopName, a.address, a.area, a.contactName, a.whatsapp,
             a.ssm, rules.ssm_key(a.ssm), a.services))
        if a.lat is not None:  # on its own: without a pin, the columns are not needed
            conn.execute('update partner_applications set lat = %s, lon = %s where id = %s',
                         (a.lat, a.lon, aid))


def for_owner() -> list[dict]:
    """Waiting first, oldest first. repeat: the phone or SSM number is also in
    another application or belongs to a partner."""
    with db.pool().connection() as conn:
        return conn.execute("""
            select a.*, exists (
                select 1 from partner_applications b where b.id <> a.id
                and (b.contact_phone = a.contact_phone or b.ssm_key = a.ssm_key)
            ) or exists (
                select 1 from partners p
                where p.contact_phone = a.contact_phone or p.ssm_key = a.ssm_key
            ) as repeat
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
