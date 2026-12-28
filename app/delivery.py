"""
"Calculated Delivery" for the Confirmed Orders page (/sales/confirmed).

Works out, live, when each confirmed sales order could be delivered from
current stock plus open purchase orders. Nothing is stored.

Orders are processed one after another against shared pools of stock and
incoming PO quantity, earliest Delivery Asked first (undated last), so the same
unit is never promised to two orders. Drafts do not reserve anything. Whatever
stock and POs can't cover is built from its BOM if the item is an assembly
(ASSEMBLY_DAYS after its last component arrives, per level that needs
building); otherwise the order has no date and says why.
"""
from datetime import datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.confidential import CONFIDENTIAL_CLAUSE
from app.formatting import IST_OFFSET, format_qty
from app.models import Invoice, InvoiceItem, PurchaseOrder, PurchaseOrderItem, SalesOrder, SalesOrderItem
from app.requirements import OPEN_PO_STATUSES

# Calendar days added for assembly and testing when an item has to be built.
ASSEMBLY_DAYS = 7

_EPS = 0.00005  # quantities are stored to 4 decimals


def _open_supplies(db: Session) -> dict:
    """{item_id: [supply, ...]} of not-yet-received PO quantity, earliest first,
    undated last. The supplier's confirmed date wins over our required date."""
    lines = (
        db.query(PurchaseOrderItem)
        .join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderItem.purchase_order_id)
        .options(joinedload(PurchaseOrderItem.purchase_order))
        .filter(PurchaseOrder.status.in_(OPEN_PO_STATUSES))
        .order_by(PurchaseOrderItem.id)
        .all()
    )
    supplies = {}
    for line in lines:
        if line.pending_quantity <= _EPS:
            continue
        when = line.supplier_confirmed_date or line.expected_delivery_date
        supplies.setdefault(line.item_id, []).append({
            "po": line.purchase_order,
            "qty": line.pending_quantity,
            "date": when.date() if when else None,
            "confirmed": line.supplier_confirmed_date is not None,
        })
    for rows in supplies.values():
        rows.sort(key=lambda s: (s["date"] is None, s["date"] or datetime.max.date()))
    return supplies


class _Planner:
    def __init__(self, db: Session, today, hide_confidential: bool):
        self.db = db
        self.today = today
        self.hide = hide_confidential
        self.stock = {}
        self.supplies = _open_supplies(db)
        self.hidden_pos = set()
        if hide_confidential:
            self.hidden_pos = {i for (i,) in db.query(PurchaseOrder.id).filter(CONFIDENTIAL_CLAUSE[PurchaseOrder]())}

    def _name(self, item):
        return "a confidential item" if self.hide and item.is_confidential else item.name

    def _po(self, po):
        return "a PO" if po.id in self.hidden_pos else po.order_no

    def need(self, item, qty, result, path=()):
        """Reserve `qty` of `item`; returns the date all of it is available.
        Problems are added to `result` (a blocker means there is no date)."""
        ready = self.today
        if not item.track_inventory or qty <= _EPS:
            return ready

        have = self.stock.setdefault(item.id, max(float(item.current_stock or 0), 0.0))
        used = min(have, qty)
        self.stock[item.id] = have - used
        qty -= used

        for supply in self.supplies.get(item.id, []):
            if qty <= _EPS:
                break
            used = min(supply["qty"], qty)
            if used <= _EPS:
                continue
            supply["qty"] -= used
            qty -= used
            label = f"{self._name(item)} ({self._po(supply['po'])})"
            if supply["date"] is None:
                result["blockers"].append(f"{label}: PO has no delivery date")
                continue
            if supply["date"] < self.today:
                result["overdue"].append(f"{label}: was due {supply['date'].strftime('%d-%b-%Y')}")
            if not supply["confirmed"]:
                result["unconfirmed"].append(label)
            ready = max(ready, supply["date"])

        if qty <= _EPS:
            return ready
        if item.is_assembly and item.bom_components:
            if item.id in path:
                result["blockers"].append(f"{self._name(item)}: BOM refers back to itself")
                return ready
            parts = self.today
            for comp in item.bom_components:
                parts = max(parts, self.need(comp.component_item, float(comp.quantity) * qty, result, path + (item.id,)))
            return max(ready, parts + timedelta(days=ASSEMBLY_DAYS))
        result["blockers"].append(f"{self._name(item)}: short {format_qty(qty)}, PO not placed")
        return ready


def compute_confirmed_deliveries(db: Session, hide_confidential: bool = False, today=None) -> list[dict]:
    """One row per confirmed order, earliest Delivery Asked first. Covers every
    confirmed order, since they compete for the same stock; the caller drops
    the ones a user may not see. `date` is None when there are `blockers`."""
    today = today or (datetime.utcnow() + IST_OFFSET).date()
    orders = (
        db.query(SalesOrder)
        .options(joinedload(SalesOrder.customer), joinedload(SalesOrder.items).joinedload(SalesOrderItem.item))
        .filter(SalesOrder.status == "confirmed")
        .order_by(SalesOrder.expected_shipment_date.is_(None), SalesOrder.expected_shipment_date, SalesOrder.id)
        .all()
    )
    # Only an *issued* invoice has taken its goods out of stock.
    issued = dict(
        db.query(InvoiceItem.sales_order_item_id, func.sum(InvoiceItem.quantity))
        .join(Invoice, Invoice.id == InvoiceItem.invoice_id)
        .filter(Invoice.status == "issued", InvoiceItem.sales_order_item_id.isnot(None))
        .group_by(InvoiceItem.sales_order_item_id)
        .all()
    )
    planner = _Planner(db, today, hide_confidential)
    rows = []
    for order in orders:
        result = {"blockers": [], "overdue": [], "unconfirmed": []}
        ready = today
        for line in order.items:
            to_ship = float(line.quantity) - float(issued.get(line.id) or 0)
            ready = max(ready, planner.need(line.item, to_ship, result))
        # The same part can be reached through several lines/BOMs.
        result = {k: list(dict.fromkeys(v)) for k, v in result.items()}
        asked = order.expected_shipment_date.date() if order.expected_shipment_date else None
        date = None if result["blockers"] else ready
        rows.append({
            "order": order, "asked": asked, "date": date,
            "ready_now": date == today and not result["overdue"],
            "late": bool(asked and (date or today) > asked),
            **result,
        })
    return rows
