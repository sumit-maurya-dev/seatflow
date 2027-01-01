import argparse

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session

from app.database import get_engine
from app.holds import database_now, mark_expired
from app.models import EventSeat, Hold, HoldSeat


def expire_holds(session: Session, limit: int = 100) -> int:
    """Caller commits/rolls back the entire bounded batch."""
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    now = database_now(session)
    owns_seat = exists(select(EventSeat.id).where(EventSeat.current_hold_id == Hold.id))
    ids = session.scalars(select(Hold.id).where(or_(
        and_(Hold.state == "ACTIVE", Hold.expires_at <= now),
        and_(Hold.state == "EXPIRED", owns_seat),
    )).order_by(Hold.id).limit(limit)).all()
    seat_ids = select(HoldSeat.seat_id).where(HoldSeat.hold_id.in_(ids))
    seats = session.scalars(select(EventSeat).where(EventSeat.id.in_(seat_ids)).order_by(EventSeat.id)
                            .with_for_update().execution_options(populate_existing=True)).all()
    holds = session.scalars(select(Hold).where(Hold.id.in_(ids)).order_by(Hold.id)
                            .with_for_update().execution_options(populate_existing=True)).all()
    now = database_now(session)
    expired = [h for h in holds if h.state == "EXPIRED" or (h.state == "ACTIVE" and h.expires_at <= now)]
    mark_expired(session, expired)
    expired_ids = {h.id for h in expired}
    for seat in seats:
        if seat.current_hold_id in expired_ids:
            seat.current_hold_id = None
    session.flush()
    return len(expired)


def main():
    parser = argparse.ArgumentParser(description="Expire a bounded batch of SeatFlow holds")
    parser.add_argument("--limit", type=int, choices=range(1, 101), default=100, metavar="1..100")
    args = parser.parse_args()
    with Session(get_engine()) as session, session.begin():
        count = expire_holds(session, args.limit)
    print(f"Expired/cleaned holds: {count}")


if __name__ == "__main__":
    main()
