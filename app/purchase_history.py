"""Past purchases of the items on a PO, shown on the PO page until it is
ordered so the approver can compare vendor and price before approving."""
from datetime import datetime

from sqlalchemy.orm import Session, joinedload

from app.confidential import visible_docs
from app.formatting import IST_OFFSET
from app.models import Bill, BillItem, PurchaseOrder, PurchaseOrderItem, User

# Statuses where the order was really placed with the vendor.
PURCHASED_STATUSES = ("ordered", "partially_received", "received")


def item_purchase_history(db: Session, item_ids, user: User, exclude_po_id: int = None) -> dict:
    """{item_id: [purchase, ...]}, newest first. Two sources: lines of placed
    POs, and lines of bills with no PO (a PO's own bill would only repeat it).
    Prices are per unit, before GST, in the purchase's own currency."""
    history = {item_id: [] for item_id in item_ids}
    if not history:
        return history

    po_lines = (
        visible_docs(db.query(PurchaseOrderItem).join(PurchaseOrderItem.purchase_order), PurchaseOrder, user, db)
        .options(joinedload(PurchaseOrderItem.purchase_order).joinedload(PurchaseOrder.vendor))
        .filter(PurchaseOrderItem.item_id.in_(history), PurchaseOrder.status.in_(PURCHASED_STATUSES))
    )
    if exclude_po_id is not None:
        po_lines = po_lines.filter(PurchaseOrder.id != exclude_po_id)
    for line in po_lines:
        po = line.purchase_order
        if po.short_closed_at and not line.received_quantity:
            continue  # vendor never supplied this line
        history[line.item_id].append({
            "date": po.order_date + IST_OFFSET if po.order_date else None,
            "vendor": po.vendor, "ref": po.order_no, "url": f"/purchase/{po.id}",
            "quantity": line.received_quantity if po.short_closed_at else line.quantity,
            "unit_price": line.unit_price, "currency": po.currency,
            "status": po.status,
        })

    bill_lines = (
        visible_docs(db.query(BillItem).join(BillItem.bill), Bill, user, db)
        .options(joinedload(BillItem.bill).joinedload(Bill.vendor))
        .filter(BillItem.item_id.in_(history), Bill.purchase_order_id.is_(None), Bill.status != "cancelled")
    )
    for line in bill_lines:
        bill = line.bill
        history[line.item_id].append({
            "date": bill.bill_date, "vendor": bill.vendor, "ref": bill.bill_ref, "url": f"/bills/{bill.id}",
            "quantity": line.quantity, "unit_price": line.unit_price, "currency": "INR",
            "status": "billed",
        })

    for rows in history.values():
        rows.sort(key=lambda r: r["date"] or datetime.min, reverse=True)
    return history


def price_change_percent(unit_price, currency: str, past: dict):
    """How much dearer (+) or cheaper (-) unit_price is than a past purchase,
    or None when they can't be compared (other currency, zero price)."""
    if past["currency"] != currency or not past["unit_price"]:
        return None
    return float((unit_price - past["unit_price"]) / past["unit_price"] * 100)
