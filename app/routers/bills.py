"""Vendor Bills — the accounts-payable counterpart to Invoice. See
app/models.py's Bill/BillItem/BillPayment docstrings and
claude/vendor-bills-design.md for the agreed design.

Two entry points, both landing on this router's /bills/new:
  - From a received Purchase Order's own detail page ("Record Bill" button)
    — po_id is passed, and this bill is a document-level record only
    (vendor's bill number/date/amount/GST/attachment); stock was already
    moved when the PO was received.
  - Standalone, for a purchase made with no PO at all — no po_id, and
    submitting this bill is what moves stock (and captures serials for a
    has_serial item), same effect as a PO receive, in one step.
"""
import os
import re
import uuid
from datetime import datetime
from decimal import Decimal
from urllib.parse import quote

from fastapi import APIRouter, Request, Depends, Query
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.auth import require_module_permission, get_user_module_permissions
from app.formatting import format_qty, format_inr, format_dt, format_price, parse_round_off, parse_freight, FREIGHT_GST_PERCENT
from app.models import (
    Bill, BillItem, BillPayment, PurchaseOrder, PurchaseOrderItem, Vendor,
    Item, ItemSerial, StockTransaction, User,
)
from app.audit import log_action
from app.payments_service import BADGE, STATUS_TEXT, bill_summary, mask, queue_bill
from app.po_advances import apply_po_advances
from app.requirements import OPEN_PO_STATUSES
from app.confidential import guard_doc, visible, visible_docs

router = APIRouter(prefix="/bills", tags=["bills"], dependencies=[Depends(guard_doc(Bill, "bill_id")), Depends(guard_doc(PurchaseOrder, "po_id"))])
templates = Jinja2Templates(directory="app/templates")
templates.env.filters["qty"] = format_qty
templates.env.filters["inr"] = format_inr
templates.env.filters["price"] = format_price
templates.env.filters["dt"] = format_dt

# Same flat-folder-on-disk pattern as ItemAttachment (app/routers/items.py) —
# only the generated filename + original name are stored in the DB, never
# the file bytes. Shares the folder with item attachments; the unique
# uuid-based stored filename keeps the two from ever colliding.
ATTACHMENT_DIR = "app/static/uploads"
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
PDF_EXTENSIONS = {".pdf"}


def _attachment_kind(filename: str) -> str | None:
    ext = os.path.splitext(filename)[1].lower()
    if ext in IMAGE_EXTENSIONS or ext in PDF_EXTENSIONS:
        return ext
    return None


def _parse_date(value: str):
    """Same as sales.py/invoices.py's own _parse_date — HTML <input
    type=date> gives 'YYYY-MM-DD' or ''."""
    value = (value or "").strip()
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%d")


def _split_serials(raw: str) -> list[str]:
    """Same helper as purchase.py's receive flow / inventory.py's serial
    entry — split a textarea of serial numbers on commas and/or newlines."""
    parts = re.split(r"[\n,]+", raw or "")
    return [p.strip() for p in parts if p.strip()]


def _financial_year_label(dt: datetime) -> str:
    """Same as invoices.py's own _financial_year_label — '25-26' for any
    date between 1-Apr-2025 and 31-Mar-2026."""
    start = dt.year if dt.month >= 4 else dt.year - 1
    end = start + 1
    return f"{start % 100:02d}-{end % 100:02d}"


def next_bill_ref(db: Session, bill_date: datetime) -> str:
    """BILL/<FY>/0001, resetting every financial year (1-Apr) — derived from
    the highest existing numeric suffix within this FY's prefix, not a row
    count, same reasoning as next_invoice_no/next_order_no."""
    prefix = f"BILL/{_financial_year_label(bill_date)}/"
    existing = db.query(Bill.bill_ref).filter(Bill.bill_ref.like(f"{prefix}%")).all()
    max_n = 0
    for (bill_ref,) in existing:
        suffix = bill_ref[len(prefix):]
        if suffix.isdigit():
            max_n = max(max_n, int(suffix))
    return f"{prefix}{max_n + 1:04d}"


def recompute_bill_status(bill: Bill) -> None:
    """Derive amount_paid/status from this bill's own (non-deleted)
    payments — never hand-edited, same 'derive, don't hand-maintain'
    approach as InvoiceItem/remaining_to_invoice. Leaves a 'cancelled' bill
    alone; call this before checking bill.status == 'cancelled' if that
    matters to the caller."""
    if bill.status == "cancelled":
        return
    paid = sum(float(p.amount) for p in bill.payments)
    bill.amount_paid = paid
    total = float(bill.total_amount or 0)
    if paid <= 1e-9:
        bill.status = "unpaid"
    elif paid + 1e-9 >= total:
        bill.status = "paid"
    else:
        bill.status = "partially_paid"


def record_po_bill(
    db: Session, order: PurchaseOrder, user: User,
    vendor_bill_no: str, bill_date: datetime, due_date, notes: str,
    attachment_filename: str = None, attachment_bytes: bytes = None,
    quantities: dict = None,
) -> Bill:
    """Quick-entry path used by Purchase's own Receive step (an optional
    'enter the bill while you're here' section — see
    purchase.py:receive_purchase_order) as well as anywhere else that wants
    a document-level bill at the PO's own quantities/prices with no line
    editing. One BillItem per PO line, at that line's own quantity/price —
    never the fuller, editable-line version that /bills/new's PO-based form
    offers. `quantities` ({po_line_id: qty}) limits the bill to what arrived
    in one shipment — the Receive step passes exactly the qty received
    now, so a partial receipt gets a bill for just that part; lines missing
    from it (or 0) are left off the bill. None = every line at its full
    ordered qty. Caller commits;
    stock/serials are never touched here (purchase_order_item_id is set on
    every line, exactly like a PO-based /bills/new submission)."""
    bill = Bill(
        bill_ref=next_bill_ref(db, bill_date),
        vendor_id=order.vendor_id, purchase_order_id=order.id,
        vendor_bill_no=vendor_bill_no, bill_date=bill_date, due_date=due_date,
        notes=notes, status="unpaid", amount_paid=0, stock_updated=False,
        created_by=user.id,
    )
    taxable_total = 0.0
    gst_total = 0.0
    for po_line in order.items:
        qty = po_line.quantity if quantities is None else quantities.get(po_line.id, 0)
        if not qty or float(qty) <= 0:
            continue
        line_total = round(float(qty) * float(po_line.unit_price), 2)
        gst_pct = float(po_line.item.gst_percentage or 0)
        taxable_total += line_total
        gst_total += line_total * gst_pct / 100
        bill.items.append(BillItem(
            purchase_order_item_id=po_line.id, item_id=po_line.item_id,
            quantity=qty, unit_price=po_line.unit_price,
            gst_percentage=gst_pct, hsn_code=po_line.item.hsn_code, total=line_total,
        ))
    bill.taxable_amount = taxable_total
    bill.gst_amount = gst_total
    bill.total_amount = taxable_total + gst_total

    if attachment_filename and attachment_bytes is not None:
        kind = _attachment_kind(attachment_filename)
        if kind:
            os.makedirs(ATTACHMENT_DIR, exist_ok=True)
            stored_filename = f"{uuid.uuid4().hex}{kind}"
            with open(os.path.join(ATTACHMENT_DIR, stored_filename), "wb") as f:
                f.write(attachment_bytes)
            bill.attachment_original_filename = attachment_filename
            bill.attachment_stored_filename = stored_filename

    db.add(bill)
    # Any advance already paid against this PO goes straight onto the new bill.
    db.flush()
    apply_po_advances(db, order, user)
    return bill


# A PO can be billed as soon as anything has arrived — vendors usually bill
# each dispatch separately when a PO is delivered in parts.
BILLABLE_PO_STATUSES = ("partially_received", "received")


def unbilled_qty_by_po_line(db: Session, order: PurchaseOrder) -> dict:
    """{po_line_id: received qty not yet covered by a (non-cancelled) bill}
    — the default qty the Record Bill form pre-fills per line, so billing
    shipment-by-shipment never double-counts. Only a default: the form
    stays editable to match whatever the vendor actually invoiced."""
    billed = {}
    for b in order.bills:
        if b.status == "cancelled":
            continue
        for bi in b.items:
            if bi.purchase_order_item_id:
                billed[bi.purchase_order_item_id] = billed.get(bi.purchase_order_item_id, 0.0) + float(bi.quantity or 0)
    return {
        line.id: max(float(line.received_quantity or 0) - billed.get(line.id, 0.0), 0.0)
        for line in order.items
    }


@router.get("")
def list_bills(request: Request, db: Session = Depends(get_db), user: User = Depends(require_module_permission("bills", "view"))):
    bills = (
        visible_docs(db.query(Bill), Bill, user, db)
        .options(joinedload(Bill.vendor), joinedload(Bill.purchase_order))
        .order_by(Bill.bill_date.desc(), Bill.id.desc())
        .all()
    )
    perms = get_user_module_permissions(user, db, "bills")
    return templates.TemplateResponse("bills/list.html", {"request": request, "user": user, "bills": bills, "perms": perms})


@router.get("/new")
def new_bill_form(
    request: Request, po_id: int = Query(None),
    db: Session = Depends(get_db), user: User = Depends(require_module_permission("bills", "add")),
):
    order = None
    unbilled = {}
    if po_id:
        order = (
            db.query(PurchaseOrder)
            .options(joinedload(PurchaseOrder.vendor), joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.item))
            .get(po_id)
        )
        if not order:
            return RedirectResponse(url="/purchase?error=Purchase order not found", status_code=303)
        if order.status not in BILLABLE_PO_STATUSES:
            return RedirectResponse(
                url=f"/purchase/{po_id}?error=Only a received (or partially received) order can have a bill recorded against it",
                status_code=303,
            )
        unbilled = unbilled_qty_by_po_line(db, order)

    vendors = visible(db.query(Vendor), Vendor, user, db).order_by(Vendor.name).all()
    items = visible(db.query(Item), Item, user, db).filter(Item.is_active == True).order_by(Item.name).all()  # noqa: E712
    return templates.TemplateResponse(
        "bills/new.html",
        {
            "request": request, "user": user, "order": order, "vendors": vendors, "items": items,
            "bill_date": datetime.utcnow().strftime("%Y-%m-%d"),
            "submitted": {}, "errors": {}, "unbilled": unbilled,
        },
    )


@router.get("/new/from-po")
def pick_po_for_bill(
    request: Request,
    db: Session = Depends(get_db), user: User = Depends(require_module_permission("bills", "add")),
):
    """Bills list → "New Bill (against PO)". A PO with goods still to come
    goes to the receive screen (bill + stock together, needs purchase/edit);
    goods already received but not billed go to /bills/new?po_id=. POs with
    nothing left to receive or bill go last."""
    may_receive = get_user_module_permissions(user, db, "purchase")["edit"]
    statuses = set(BILLABLE_PO_STATUSES) | (set(OPEN_PO_STATUSES) if may_receive else set())
    orders = (
        visible_docs(db.query(PurchaseOrder), PurchaseOrder, user, db)
        .options(joinedload(PurchaseOrder.vendor), joinedload(PurchaseOrder.items), joinedload(PurchaseOrder.bills).joinedload(Bill.items))
        .filter(PurchaseOrder.status.in_(statuses))
        .order_by(PurchaseOrder.order_date.desc(), PurchaseOrder.id.desc())
        .all()
    )
    rows = []
    for o in orders:
        unbilled = unbilled_qty_by_po_line(db, o)
        rows.append({"order": o, "can_receive": may_receive and o.status in OPEN_PO_STATUSES, "unbilled_qty": sum(unbilled.values()), "bill_count": sum(1 for b in o.bills if b.status != "cancelled")})
    rows.sort(key=lambda r: not r["can_receive"] and r["unbilled_qty"] <= 0)  # stable: keeps date order within each group
    return templates.TemplateResponse("bills/pick_po.html", {"request": request, "user": user, "rows": rows})


@router.post("/new")
async def create_bill(
    request: Request,
    db: Session = Depends(get_db), user: User = Depends(require_module_permission("bills", "add")),
):
    form = await request.form()
    po_id_str = (form.get("purchase_order_id") or "").strip()
    vendor_bill_no = (form.get("vendor_bill_no") or "").strip()
    bill_date = _parse_date(form.get("bill_date", "")) or datetime.utcnow()
    due_date = _parse_date(form.get("due_date", ""))
    notes = form.get("notes", "")

    order = None
    if po_id_str:
        order = (
            db.query(PurchaseOrder)
            .options(joinedload(PurchaseOrder.vendor), joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.item))
            .get(int(po_id_str))
        )
        if not order or order.status not in BILLABLE_PO_STATUSES:
            return RedirectResponse(url="/purchase?error=Only a received (or partially received) order can have a bill recorded against it", status_code=303)
        vendor_id = order.vendor_id
    else:
        vendor_id_str = (form.get("vendor_id") or "").strip()
        if not vendor_id_str:
            return await _rerender_new_form(request, db, user, order, {"vendor_id": "Select a vendor."}, form)
        vendor_id = int(vendor_id_str)

    if not vendor_bill_no:
        return await _rerender_new_form(request, db, user, order, {"vendor_bill_no": "Enter the vendor's bill number."}, form)

    bill = Bill(
        bill_ref=next_bill_ref(db, bill_date),
        vendor_id=vendor_id, purchase_order_id=order.id if order else None,
        vendor_bill_no=vendor_bill_no, bill_date=bill_date, due_date=due_date,
        notes=notes, status="unpaid", amount_paid=0, stock_updated=False,
        created_by=user.id,
    )

    taxable_total = 0.0
    gst_total = 0.0
    errors = {}

    if order:
        # PO-based: document-level only, no stock/serial effect — the PO's
        # own Receive step already moved stock. Lines are keyed by
        # purchase_order_item_id so bill.items still traces back to the
        # exact PO line even if qty/price were touched up to match what the
        # vendor actually billed.
        line_ids = form.getlist("purchase_order_item_id")
        quantities = form.getlist("quantity")
        unit_prices = form.getlist("unit_price")
        lines_by_id = {line.id: line for line in order.items}
        for line_id_str, qty_str, price_str in zip(line_ids, quantities, unit_prices):
            if not line_id_str or not qty_str:
                continue
            po_line = lines_by_id.get(int(line_id_str))
            if not po_line:
                continue
            try:
                qty = float(qty_str)
                unit_price = float(price_str)
            except (TypeError, ValueError):
                continue
            if qty <= 0:
                continue
            line_total = round(qty * unit_price, 2)
            gst_pct = float(po_line.item.gst_percentage or 0)
            taxable_total += line_total
            gst_total += line_total * gst_pct / 100
            bill.items.append(BillItem(
                purchase_order_item_id=po_line.id, item_id=po_line.item_id,
                quantity=qty, unit_price=unit_price, gst_percentage=gst_pct,
                hsn_code=po_line.item.hsn_code, total=line_total,
            ))
        if not bill.items:
            return await _rerender_new_form(request, db, user, order, {"_general": "Enter a quantity for at least one line."}, form)
    else:
        # No-PO: this bill is what records the purchase at all, so it moves
        # stock itself — same shape as purchase.py:receive_purchase_order's
        # validate-everything-then-write-everything flow, just with fresh
        # item lines instead of existing PO lines.
        item_ids = form.getlist("item_id")
        quantities = form.getlist("quantity")
        unit_prices = form.getlist("unit_price")

        parsed_lines = []
        for idx, (item_id_str, qty_str, price_str) in enumerate(zip(item_ids, quantities, unit_prices)):
            if not item_id_str or not qty_str:
                continue
            item = db.query(Item).get(int(item_id_str))
            if not item:
                continue
            try:
                qty = float(qty_str)
                unit_price = float(price_str)
            except (TypeError, ValueError):
                continue
            if qty <= 0:
                continue
            parsed_lines.append({"idx": idx, "item": item, "qty": qty, "unit_price": unit_price})

        if not parsed_lines:
            return await _rerender_new_form(request, db, user, order, {"_general": "Add at least one item line."}, form)

        # Pass 1: validate serial counts for every serialized line before
        # writing anything.
        serials_by_idx = {}
        for line in parsed_lines:
            if not line["item"].has_serial:
                continue
            raw = form.get(f"serials_{line['idx']}", "")
            serials = _split_serials(raw)
            serials_by_idx[line["idx"]] = serials
            if len(serials) != line["qty"]:
                errors[line["idx"]] = f"Expected {line['qty']:g} serial number(s), got {len(serials)}."
            elif len(set(serials)) != len(serials):
                errors[line["idx"]] = "Duplicate serial numbers entered for this line."

        if not errors:
            for line in parsed_lines:
                if not line["item"].has_serial:
                    continue
                existing = {s for (s,) in db.query(ItemSerial.serial_number).filter(ItemSerial.item_id == line["item"].id).all()}
                clashes = existing.intersection(serials_by_idx.get(line["idx"], []))
                if clashes:
                    errors[line["idx"]] = f"Already recorded for this item: {', '.join(sorted(clashes))}"

        if errors:
            return await _rerender_new_form(request, db, user, order, errors, form)

        for line in parsed_lines:
            item = line["item"]
            line_total = round(line["qty"] * line["unit_price"], 2)
            gst_pct = float(item.gst_percentage or 0)
            taxable_total += line_total
            gst_total += line_total * gst_pct / 100
            bill_item = BillItem(
                item_id=item.id, quantity=line["qty"], unit_price=line["unit_price"],
                gst_percentage=gst_pct, hsn_code=item.hsn_code, total=line_total,
            )
            bill.items.append(bill_item)
        bill.stock_updated = True

    freight = parse_freight(form.get("freight_amount"))
    taxable_total += freight
    gst_total += freight * FREIGHT_GST_PERCENT / 100
    round_off = parse_round_off(form.get("round_off_amount"))
    bill.freight_amount = freight
    bill.taxable_amount = round(taxable_total, 2)
    bill.gst_amount = round(gst_total, 2)
    bill.round_off_amount = round_off
    bill.total_amount = round(taxable_total + gst_total + round_off, 2)

    # Attachment — optional. Same save-to-disk pattern as items.py's
    # upload_attachments; unsupported types are silently skipped rather
    # than blocking the whole bill, since the attachment is a convenience,
    # not the record itself.
    upload = form.get("attachment")
    if upload is not None and getattr(upload, "filename", ""):
        kind = _attachment_kind(upload.filename)
        if kind:
            os.makedirs(ATTACHMENT_DIR, exist_ok=True)
            stored_filename = f"{uuid.uuid4().hex}{kind}"
            contents = await upload.read()
            with open(os.path.join(ATTACHMENT_DIR, stored_filename), "wb") as f:
                f.write(contents)
            bill.attachment_original_filename = upload.filename
            bill.attachment_stored_filename = stored_filename

    db.add(bill)
    db.flush()  # need bill.id / bill_item.id before writing stock+serials

    if not order:
        # Now that every BillItem has a real id, actually move stock and
        # capture serials — mirrors receive_purchase_order's write phase.
        for bill_item in bill.items:
            item = bill_item.item
            if not item.track_inventory:
                continue
            item.current_stock = float(item.current_stock or 0) + float(bill_item.quantity)
            db.add(StockTransaction(
                item_id=item.id, transaction_type="IN", quantity=bill_item.quantity,
                reference_type="bill", reference_id=bill.id,
                notes=f"Received against {bill.bill_ref} (no PO)",
            ))
        # Serials need the original form-index -> BillItem mapping; rebuild
        # it in the same order the lines were appended above (bill.items is
        # still in insertion order at this point, pre-commit).
        for line, bill_item in zip(parsed_lines, bill.items):
            for serial in serials_by_idx.get(line["idx"], []):
                db.add(ItemSerial(item_id=bill_item.item_id, serial_number=serial, bill_item_id=bill_item.id))

    log_action(
        db, user, "bill", bill.id, bill.bill_ref, "create",
        summary=(f"Recorded against {order.order_no}" if order else "Recorded directly (no PO)")
        + f" — {len(bill.items)} line(s), total {bill.total_amount}"
        + (", stock and serials updated" if bill.stock_updated else ""),
    )
    advance_note = ""
    if order:
        before = float(bill.amount_paid or 0)
        apply_po_advances(db, order, user)
        applied = float(bill.amount_paid or 0) - before
        if applied > 0.005:
            advance_note = f" Advance of {applied:,.2f} paid earlier was applied to it."
    db.commit()
    return RedirectResponse(url=f"/bills/{bill.id}?success={quote('Bill recorded.' + advance_note)}", status_code=303)


async def _rerender_new_form(request, db, user, order, errors, form):
    vendors = visible(db.query(Vendor), Vendor, user, db).order_by(Vendor.name).all()
    items = visible(db.query(Item), Item, user, db).filter(Item.is_active == True).order_by(Item.name).all()  # noqa: E712
    submitted = {
        "vendor_id": form.get("vendor_id", ""),
        "vendor_bill_no": form.get("vendor_bill_no", ""),
        "bill_date": form.get("bill_date", ""),
        "due_date": form.get("due_date", ""),
        "notes": form.get("notes", ""),
        "freight_amount": form.get("freight_amount", ""),
        "round_off_amount": form.get("round_off_amount", ""),
        "lines": [],
    }
    if order:
        for line_id, qty, price in zip(form.getlist("purchase_order_item_id"), form.getlist("quantity"), form.getlist("unit_price")):
            submitted["lines"].append({"purchase_order_item_id": line_id, "quantity": qty, "unit_price": price})
    else:
        for i, (item_id, qty, price) in enumerate(zip(form.getlist("item_id"), form.getlist("quantity"), form.getlist("unit_price"))):
            submitted["lines"].append({"item_id": item_id, "quantity": qty, "unit_price": price, "serials": form.get(f"serials_{i}", "")})
    return templates.TemplateResponse(
        "bills/new.html",
        {
            "request": request, "user": user, "order": order, "vendors": vendors, "items": items,
            "bill_date": submitted["bill_date"] or datetime.utcnow().strftime("%Y-%m-%d"),
            "submitted": submitted, "errors": errors,
        },
        status_code=400,
    )


@router.get("/{bill_id}")
def bill_detail(bill_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_module_permission("bills", "view"))):
    bill = (
        db.query(Bill)
        .options(
            joinedload(Bill.vendor), joinedload(Bill.purchase_order),
            joinedload(Bill.items).joinedload(BillItem.item),
            joinedload(Bill.items).joinedload(BillItem.serials),
            joinedload(Bill.payments),
        )
        .get(bill_id)
    )
    if not bill:
        return RedirectResponse(url="/bills?error=Bill not found", status_code=303)
    perms = get_user_module_permissions(user, db, "bills")
    bank = bill_summary(db, bill)
    return templates.TemplateResponse(
        "bills/detail.html",
        {"request": request, "user": user, "bill": bill, "perms": perms, "today": datetime.utcnow().strftime("%Y-%m-%d"),
         "bank": bank, "bank_badge": BADGE, "bank_status_text": STATUS_TEXT, "mask": mask,
         "send_balance": max(bank["balance"], 0)},
    )


def _render_edit(request, user, bill, form_values=None, error=None, status_code=200, line_values=None):
    values = form_values or {
        "vendor_bill_no": bill.vendor_bill_no,
        "bill_date": bill.bill_date.strftime("%Y-%m-%d"),
        "due_date": bill.due_date.strftime("%Y-%m-%d") if bill.due_date else "",
        "notes": bill.notes or "",
        "freight_amount": float(bill.freight_amount or 0) or "",
        "round_off_amount": float(bill.round_off_amount or 0) or "",
    }
    return templates.TemplateResponse(
        "bills/edit.html",
        {"request": request, "user": user, "bill": bill, "values": values, "error": error,
         "line_values": line_values or {}},
        status_code=status_code,
    )


@router.get("/{bill_id}/edit")
def edit_bill_form(bill_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_module_permission("bills", "edit"))):
    bill = db.query(Bill).options(joinedload(Bill.vendor), joinedload(Bill.items).joinedload(BillItem.item)).get(bill_id)
    if not bill:
        return RedirectResponse(url="/bills?error=Bill not found", status_code=303)
    if bill.status == "cancelled":
        return RedirectResponse(url=f"/bills/{bill_id}?error=A cancelled bill cannot be edited", status_code=303)
    return _render_edit(request, user, bill)


@router.post("/{bill_id}/edit")
async def edit_bill(bill_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_module_permission("bills", "edit"))):
    """Edit the document-level details of a bill: vendor's bill number, bill date, due date, notes and the attached
    scan. Line quantities/prices can be corrected too, as long as the new total isn't below what is already paid or
    queued. A PO-based bill is document-level (never moved stock). A direct (no-PO) bill did add stock, so changing a
    quantity adds/removes the difference in stock (logged as bill_edit) and is refused if that stock is already used;
    serial-tracked lines can change price only."""
    bill = (
        db.query(Bill)
        .options(joinedload(Bill.vendor), joinedload(Bill.items).joinedload(BillItem.item), joinedload(Bill.payments))
        .get(bill_id)
    )
    if not bill:
        return RedirectResponse(url="/bills?error=Bill not found", status_code=303)
    if bill.status == "cancelled":
        return RedirectResponse(url=f"/bills/{bill_id}?error=A cancelled bill cannot be edited", status_code=303)

    form = await request.form()
    values = {
        "vendor_bill_no": (form.get("vendor_bill_no") or "").strip(),
        "bill_date": (form.get("bill_date") or "").strip(),
        "due_date": (form.get("due_date") or "").strip(),
        "notes": form.get("notes", ""),
        "freight_amount": (form.get("freight_amount") or "").strip(),
        "round_off_amount": (form.get("round_off_amount") or "").strip(),
    }
    new_freight = parse_freight(values["freight_amount"])
    new_round = parse_round_off(values["round_off_amount"])
    if not values["vendor_bill_no"]:
        return _render_edit(request, user, bill, values, "Enter the vendor's bill number.", 400)
    try:
        new_bill_date = _parse_date(values["bill_date"])
        new_due_date = _parse_date(values["due_date"])
    except ValueError:
        return _render_edit(request, user, bill, values, "Enter valid dates.", 400)
    if new_bill_date is None:
        return _render_edit(request, user, bill, values, "Bill date is required.", 400)

    # Line quantities / prices — only for a bill raised against a PO (document-level: stock was already moved by the
    # PO's receipt, so changing a line here never touches stock). A quantity of 0 drops the line.
    changes = []
    if form.getlist("bill_item_id"):
        submitted = {}
        for bid, qty_s, price_s in zip(form.getlist("bill_item_id"), form.getlist("quantity"), form.getlist("unit_price")):
            submitted[bid] = {"quantity": qty_s, "unit_price": price_s}
        parsed, bad = {}, None
        for bi in bill.items:
            row = submitted.get(str(bi.id))
            if row is None:
                continue
            try:
                qty, price = float(row["quantity"]), float(row["unit_price"])
            except (TypeError, ValueError):
                bad = f"Enter a valid quantity and price for {bi.item.name}."
                break
            if qty < 0 or price < 0:
                bad = f"Quantity and price for {bi.item.name} can't be negative."
                break
            if bill.stock_updated and bi.item.has_serial and abs(qty - float(bi.quantity)) > 1e-9:
                bad = (f"{bi.item.name} is serial-tracked, so its quantity can't be changed here "
                       f"(only the price). Cancel the bill and record it again to change serials.")
                break
            parsed[bi.id] = (qty, price)
        stock_delta = {}
        if not bad and bill.stock_updated:
            for bi in bill.items:
                if bi.id in parsed and bi.item.track_inventory:
                    stock_delta[bi.item_id] = stock_delta.get(bi.item_id, 0.0) + (parsed[bi.id][0] - float(bi.quantity))
            for bi in bill.items:
                d = stock_delta.get(bi.item_id, 0.0)
                if d < -1e-9 and float(bi.item.current_stock or 0) + d < -1e-9:
                    bad = (f"Can't reduce {bi.item.name} by {-d:g}: only {float(bi.item.current_stock or 0):g} in stock "
                           f"(the rest has already been used).")
                    break
        keep = [bi for bi in bill.items if bi.id not in parsed or parsed[bi.id][0] > 0]
        if not bad and not keep:
            bad = "A bill needs at least one line. Cancel the bill instead if it was recorded by mistake."
        if not bad:
            line_amt = {bi.id: (round(parsed[bi.id][0] * parsed[bi.id][1], 2) if bi.id in parsed else float(bi.total)) for bi in keep}
            taxable = sum(line_amt.values()) + new_freight
            gst = (sum(line_amt[bi.id] * float(bi.gst_percentage or 0) / 100 for bi in keep)
                   + new_freight * FREIGHT_GST_PERCENT / 100)
            new_total = round(taxable + gst + new_round, 2)
            committed = float(bill.amount_paid or 0) + float(bill_summary(db, bill)["in_progress"])
            if new_total + 0.005 < committed:
                bad = (f"New total {new_total:,.2f} is less than the {committed:,.2f} already paid or sent for bank "
                       f"payment. Remove or withdraw those payments first.")
        if bad:
            return _render_edit(request, user, bill, values, bad, 400, line_values=submitted)
        line_changes = []
        old_total = float(bill.total_amount or 0)
        for item_id, d in stock_delta.items():
            if abs(d) < 1e-9:
                continue
            item = next(bi.item for bi in bill.items if bi.item_id == item_id)
            item.current_stock = float(item.current_stock or 0) + d
            db.add(StockTransaction(
                item_id=item_id, transaction_type="IN" if d > 0 else "OUT", quantity=abs(d),
                reference_type="bill_edit", reference_id=bill.id,
                notes=f"{bill.bill_ref} edited — stock {'added' if d > 0 else 'reversed'}",
            ))
            line_changes.append(f"stock of {item.name} {d:+g}")
        for bi in list(bill.items):
            if bi.id not in parsed:
                continue
            qty, price = parsed[bi.id]
            if qty <= 0:
                line_changes.append(f"{bi.item.name} removed")
                bill.items.remove(bi)
                db.delete(bi)
                continue
            if abs(qty - float(bi.quantity)) > 1e-9 or abs(price - float(bi.unit_price)) > 1e-9:
                line_changes.append(f"{bi.item.name} {float(bi.quantity):g}x{float(bi.unit_price):g} -> {qty:g}x{price:g}")
                bi.quantity, bi.unit_price, bi.total = qty, price, round(qty * price, 2)
        round_changed = abs(new_round - float(bill.round_off_amount or 0)) > 1e-9
        freight_changed = abs(new_freight - float(bill.freight_amount or 0)) > 1e-9
        if line_changes or round_changed or freight_changed:
            bill.freight_amount = new_freight
            bill.round_off_amount = new_round
            bill.taxable_amount = round(sum(float(bi.total) for bi in bill.items) + new_freight, 2)
            bill.gst_amount = round(
                sum(float(bi.total) * float(bi.gst_percentage or 0) / 100 for bi in bill.items)
                + new_freight * FREIGHT_GST_PERCENT / 100, 2)
            bill.total_amount = round(float(bill.taxable_amount) + float(bill.gst_amount) + new_round, 2)
            recompute_bill_status(bill)
            if freight_changed:
                line_changes.append(f"freight {new_freight:,.2f}")
            if round_changed:
                line_changes.append(f"round off {new_round:+.2f}")
            changes.append("lines: " + ", ".join(line_changes) + f" (total {old_total:,.2f} -> {float(bill.total_amount):,.2f})")

    if values["vendor_bill_no"] != bill.vendor_bill_no:
        changes.append(f"bill no {bill.vendor_bill_no} -> {values['vendor_bill_no']}")
        bill.vendor_bill_no = values["vendor_bill_no"]
    if new_bill_date != bill.bill_date:
        changes.append(f"bill date {bill.bill_date:%d-%b-%Y} -> {new_bill_date:%d-%b-%Y}")
        bill.bill_date = new_bill_date
    if new_due_date != bill.due_date:
        changes.append("due date changed")
        bill.due_date = new_due_date
    if (values["notes"] or "") != (bill.notes or ""):
        changes.append("notes changed")
        bill.notes = values["notes"] or None

    upload = form.get("attachment")
    if upload is not None and getattr(upload, "filename", ""):
        kind = _attachment_kind(upload.filename)
        if not kind:
            return _render_edit(request, user, bill, values, "Attach an image (jpg, png, gif, webp) or a PDF.", 400)
        os.makedirs(ATTACHMENT_DIR, exist_ok=True)
        stored_filename = f"{uuid.uuid4().hex}{kind}"
        with open(os.path.join(ATTACHMENT_DIR, stored_filename), "wb") as f:
            f.write(await upload.read())
        old_file = bill.attachment_stored_filename
        bill.attachment_original_filename = upload.filename
        bill.attachment_stored_filename = stored_filename
        if old_file:
            try:
                os.remove(os.path.join(ATTACHMENT_DIR, old_file))
            except OSError:
                pass
        changes.append("attachment replaced")

    if changes:
        log_action(db, user, "bill", bill.id, bill.bill_ref, "edit", summary="; ".join(changes))
        db.commit()
    return RedirectResponse(url=f"/bills/{bill_id}?success={quote('Bill updated.' if changes else 'No changes.')}", status_code=303)


@router.post("/{bill_id}/send-payment")
async def send_for_bank_payment(
    bill_id: int, request: Request,
    db: Session = Depends(get_db), user: User = Depends(require_module_permission("bills", "edit")),
):
    """Put (part of) this bill's unpaid balance on the Bank Payments queue. The payment is recorded against the
    bill (BillPayment) only once the bank's confirmation is loaded — see app/payments_service.py."""
    bill = db.query(Bill).options(joinedload(Bill.vendor), joinedload(Bill.payments)).get(bill_id)
    if not bill:
        return RedirectResponse(url="/bills?error=Bill not found", status_code=303)
    form = await request.form()
    try:
        pay_date = _parse_date(form.get("pay_date", ""))
        if pay_date is None:
            raise ValueError("Choose the pay date")
        amount = Decimal(str(form.get("amount", "")).replace(",", "").strip() or "0").quantize(Decimal("0.01"))
        queue_bill(db, user, bill, amount, pay_date.date())
    except (ValueError, ArithmeticError) as ex:
        msg = str(ex) if isinstance(ex, ValueError) else "Enter a valid amount"
        return RedirectResponse(url=f"/bills/{bill_id}?error={quote(msg)}", status_code=303)
    db.commit()
    return RedirectResponse(url=f"/bills/{bill_id}?success={quote('Sent for bank payment. It now waits on the Bank Payments page.')}", status_code=303)


@router.post("/{bill_id}/payments")
async def record_payment(
    bill_id: int, request: Request,
    db: Session = Depends(get_db), user: User = Depends(require_module_permission("bills", "edit")),
):
    bill = db.query(Bill).options(joinedload(Bill.payments)).get(bill_id)
    if not bill:
        return RedirectResponse(url="/bills?error=Bill not found", status_code=303)
    if bill.status == "cancelled":
        return RedirectResponse(url=f"/bills/{bill_id}?error=Cannot record a payment against a cancelled bill", status_code=303)

    form = await request.form()
    try:
        amount = float(form.get("amount", ""))
    except (TypeError, ValueError):
        return RedirectResponse(url=f"/bills/{bill_id}?error=Enter a valid payment amount", status_code=303)
    if amount <= 0:
        return RedirectResponse(url=f"/bills/{bill_id}?error=Payment amount must be greater than zero", status_code=303)

    balance = float(bill.total_amount) - float(bill.amount_paid)
    if amount - balance > 1e-9:
        return RedirectResponse(url=f"/bills/{bill_id}?error=Payment of {amount:g} exceeds the outstanding balance of {balance:.2f}", status_code=303)

    payment_date = _parse_date(form.get("payment_date", "")) or datetime.utcnow()
    bill.payments.append(BillPayment(
        payment_date=payment_date, amount=amount,
        mode=form.get("mode", "") or None, reference_no=form.get("reference_no", "") or None,
        notes=form.get("notes", "") or None, created_by=user.id,
    ))
    recompute_bill_status(bill)
    log_action(
        db, user, "bill", bill.id, bill.bill_ref, "payment",
        summary=f"Payment of {amount:.2f} recorded — status now {bill.status}",
    )
    db.commit()
    return RedirectResponse(url=f"/bills/{bill_id}?success=Payment recorded", status_code=303)


@router.post("/{bill_id}/payments/{payment_id}/delete")
def delete_payment(bill_id: int, payment_id: int, db: Session = Depends(get_db), user: User = Depends(require_module_permission("bills", "edit"))):
    bill = db.query(Bill).options(joinedload(Bill.payments)).get(bill_id)
    if not bill:
        return RedirectResponse(url="/bills?error=Bill not found", status_code=303)
    if bill.status == "cancelled":
        return RedirectResponse(url=f"/bills/{bill_id}?error=This bill is cancelled", status_code=303)
    payment = next((p for p in bill.payments if p.id == payment_id), None)
    if not payment:
        return RedirectResponse(url=f"/bills/{bill_id}?error=Payment not found", status_code=303)
    if payment.payment_line_id:
        return RedirectResponse(url=f"/bills/{bill_id}?error=This payment was confirmed by the bank and cannot be removed", status_code=303)
    db.delete(payment)
    db.flush()
    bill.payments = [p for p in bill.payments if p.id != payment_id]
    recompute_bill_status(bill)
    log_action(db, user, "bill", bill.id, bill.bill_ref, "payment_delete", summary=f"Removed payment of {payment.amount} — status now {bill.status}")
    db.commit()
    return RedirectResponse(url=f"/bills/{bill_id}?success=Payment removed", status_code=303)


@router.post("/{bill_id}/cancel")
def cancel_bill(bill_id: int, db: Session = Depends(get_db), user: User = Depends(require_module_permission("bills", "edit"))):
    bill = (
        db.query(Bill)
        .options(joinedload(Bill.items).joinedload(BillItem.item), joinedload(Bill.items).joinedload(BillItem.serials), joinedload(Bill.payments))
        .get(bill_id)
    )
    if not bill:
        return RedirectResponse(url="/bills?error=Bill not found", status_code=303)
    if bill.status == "cancelled":
        return RedirectResponse(url=f"/bills/{bill_id}?error=Already cancelled", status_code=303)
    # Advance applied from the PO is just a transfer of money already paid - cancelling the bill hands it back to
    # the PO's unused advance. Real payments still have to be removed by hand first.
    for p in [p for p in bill.payments if p.po_advance_id]:
        db.delete(p)
    db.flush()
    bill.payments = [p for p in bill.payments if not p.po_advance_id]
    if bill.payments:
        db.rollback()
        return RedirectResponse(url=f"/bills/{bill_id}?error=Remove the recorded payment(s) before cancelling this bill", status_code=303)

    if bill.stock_updated:
        shortages = []
        for line in bill.items:
            available = float(line.item.current_stock or 0)
            if available < float(line.quantity):
                shortages.append(f"{line.item.name}: only {available:g} left, this bill added {line.quantity:g}")
        if shortages:
            return RedirectResponse(
                url=f"/bills/{bill_id}?error=Cannot cancel — stock already used: " + "; ".join(shortages),
                status_code=303,
            )
        for line in bill.items:
            item = line.item
            item.current_stock = float(item.current_stock or 0) - float(line.quantity)
            db.add(StockTransaction(
                item_id=item.id, transaction_type="OUT", quantity=line.quantity,
                reference_type="bill_cancel", reference_id=bill.id,
                notes=f"{bill.bill_ref} cancelled — stock reversed",
            ))
            for serial in list(line.serials):
                db.delete(serial)

    bill.status = "cancelled"
    bill.cancelled_by = user.id
    bill.cancelled_at = datetime.utcnow()
    log_action(
        db, user, "bill", bill.id, bill.bill_ref, "cancel",
        summary="Cancelled" + (" — stock and serials reversed" if bill.stock_updated else " (document only, no stock movement to reverse)"),
    )
    db.commit()
    return RedirectResponse(url=f"/bills/{bill_id}?success=Bill cancelled", status_code=303)
