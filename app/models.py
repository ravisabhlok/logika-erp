"""
SQLAlchemy ORM models for the Logika Systems ERP.

Modules covered: Auth/Users, Company, Master data (Customers, Vendors,
Categories, Items), Sales, Purchase, Inventory (stock transactions).
"""
from datetime import datetime

from sqlalchemy import (
    Column, Integer, String, Text, DateTime, Numeric, ForeignKey,
    Boolean, Enum, UniqueConstraint, Table, Date, LargeBinary,
)
from sqlalchemy.sql.expression import true as sa_true
from sqlalchemy.orm import relationship

from app.database import Base


# ---------------------------------------------------------------------------
# Company / Users
# ---------------------------------------------------------------------------

class Company(Base):
    __tablename__ = "company"

    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False, default="Logika Systems India Pvt Ltd")
    address = Column(Text)
    gstin = Column(String(20))
    phone = Column(String(30))
    email = Column(String(120))
    # The company's own bank account that bank-payment files debit (ICICI
    # DEBIT_ACC_NO). Set on the Bank Payments page by an admin.
    bank_debit_acc = Column(String(30), nullable=True)


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    username = Column(String(80), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    full_name = Column(String(150))
    role = Column(Enum("admin", "staff", name="user_role"), default="staff", nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    # Fine-grained per-module permissions for staff users (see Role/RolePermission
    # below). Admins bypass this entirely and always have full access, so this is
    # only consulted when role == "staff". Deliberately a separate column from
    # the coarse admin/staff `role` enum above rather than repurposing it, so the
    # simple admin/staff switch and the fine-grained permission matrix don't get
    # tangled together.
    permission_role_id = Column(Integer, ForeignKey("roles.id"), nullable=True)
    permission_role = relationship("Role", back_populates="users")


class Role(Base):
    """A named, reusable set of per-module permissions (e.g. 'Sales Staff',
    'Warehouse Staff') that a staff User can be assigned to. Admin users don't
    need one — they always have full access regardless of this table."""
    __tablename__ = "roles"

    id = Column(Integer, primary_key=True)
    name = Column(String(100), unique=True, nullable=False)
    # May see records marked is_confidential (see app/confidential.py). Admins always can.
    can_view_confidential = Column(Boolean, default=False, server_default="0", nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    users = relationship("User", back_populates="permission_role")
    permissions = relationship("RolePermission", back_populates="role", cascade="all, delete-orphan")


class RolePermission(Base):
    """One row per (role, module): what a role can do in that module. `module`
    is a plain string (not a DB enum) — see app.auth.MODULES for the list this
    app currently understands — so adding a new gated module later doesn't
    require an Alembic migration just to widen an enum."""
    __tablename__ = "role_permissions"
    __table_args__ = (UniqueConstraint("role_id", "module", name="uq_role_module"),)

    id = Column(Integer, primary_key=True)
    role_id = Column(Integer, ForeignKey("roles.id"), nullable=False)
    module = Column(String(50), nullable=False)
    can_view = Column(Boolean, default=False, nullable=False)
    can_add = Column(Boolean, default=False, nullable=False)
    can_edit = Column(Boolean, default=False, nullable=False)
    can_delete = Column(Boolean, default=False, nullable=False)
    # Currently only meaningful for module="purchase" — see app.auth.ACTIONS
    # and confirm_purchase_order in app/routers/purchase.py. Still a plain
    # column on every module's row like the other four, not a
    # purchase-specific side table, for the same reason `module` above is a
    # free string rather than one row-shape per module.
    can_confirm = Column(Boolean, default=False, nullable=False)

    role = relationship("Role", back_populates="permissions")


# ---------------------------------------------------------------------------
# Master data
# ---------------------------------------------------------------------------

class Customer(Base):
    __tablename__ = "customers"

    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    nickname = Column(String(100), nullable=True)
    is_confidential = Column(Boolean, default=False, server_default="0", nullable=False)
    contact_person = Column(String(150))
    email = Column(String(120))
    phone = Column(String(50))
    address = Column(Text)
    city = Column(String(100), nullable=True)
    state = Column(String(100), nullable=True)
    country = Column(String(100), nullable=True)
    gstin = Column(String(20))
    category = Column(Enum("OEM", "Enduser", "Dealer", name="customer_category"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    sales_orders = relationship("SalesOrder", back_populates="customer", foreign_keys="SalesOrder.customer_id")
    addresses = relationship(
        "CustomerAddress", back_populates="customer",
        cascade="all, delete-orphan", order_by="CustomerAddress.id",
    )


class CustomerAddress(Base):
    """A saved address for a customer beyond the single `Customer.address`
    field — real customers often have more than one location (head office
    vs a warehouse, or a separate site per project), and a Sales Order's
    Bill To / Ship To should be able to pick from whichever of these
    applies rather than retyping it every time. `label` is a free-text
    identifier (e.g. "Head Office", "Warehouse - Pune") purely to tell
    addresses apart in the picker — not a controlled type like billing vs
    shipping, since either address can be used for either purpose on a
    given order. `gstin` is separate from `Customer.gstin` since a
    customer with multiple state registrations legitimately has a
    different GSTIN per address in India.

    Sales Order's `billing_address`/`shipping_address` are plain text
    snapshots (not a FK to a row here) — same reasoning as
    SalesOrderItem.unit_price snapshotting Item.sales_price: an order
    should keep whatever address text applied when it was placed, not
    silently change if this record is later edited or deleted, and it
    also needs to support a one-off address that was never worth saving
    here at all.
    """
    __tablename__ = "customer_addresses"

    id = Column(Integer, primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    label = Column(String(100), nullable=True)
    address = Column(Text, nullable=False)
    city = Column(String(100), nullable=True)
    state = Column(String(100), nullable=True)
    country = Column(String(100), nullable=True)
    gstin = Column(String(20), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    customer = relationship("Customer", back_populates="addresses")


class Vendor(Base):
    __tablename__ = "vendors"

    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    is_confidential = Column(Boolean, default=False, server_default="0", nullable=False)
    contact_person = Column(String(150))
    email = Column(String(120))
    phone = Column(String(30))
    address = Column(Text)
    gstin = Column(String(20))
    # Bank details the vendor is paid into by bank payment (admin-only to
    # change — see app/routers/vendors.py).
    bank_name = Column(String(60), nullable=True)
    bank_account_no = Column(String(30), nullable=True)
    bank_ifsc = Column(String(15), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    purchase_orders = relationship("PurchaseOrder", back_populates="vendor")
    bills = relationship("Bill", back_populates="vendor")


class Category(Base):
    """A tag-like label (e.g. 'Sensor', 'Spare', 'Cable'). An item can carry
    several of these at once so it can show up in more than one report."""
    __tablename__ = "categories"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), unique=True, nullable=False)


item_categories = Table(
    "item_categories",
    Base.metadata,
    Column("item_id", Integer, ForeignKey("items.id"), primary_key=True),
    Column("category_id", Integer, ForeignKey("categories.id"), primary_key=True),
)


class Item(Base):
    __tablename__ = "items"

    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    is_confidential = Column(Boolean, default=False, server_default="0", nullable=False)
    description = Column(Text, nullable=True)
    small_description = Column(String(255), nullable=True)
    unit = Column(String(20), default="Nos")
    hsn_code = Column(String(10), nullable=True)
    gst_percentage = Column(Numeric(5, 2), nullable=True, default=0)
    purchase_price = Column(Numeric(12, 2), default=0)
    sales_price = Column(Numeric(12, 2), default=0)
    reorder_level = Column(Numeric(14, 4), default=0)
    current_stock = Column(Numeric(14, 4), default=0, nullable=False)
    has_serial = Column(Boolean, default=False, nullable=False)
    is_assembly = Column(Boolean, default=False, nullable=False)
    # False for things that are bought/sold but never held in stock (services,
    # consumed-on-site goods, etc.): no stock check or movement on any
    # receipt/delivery/invoice/production, and excluded from the Inventory
    # page, low-stock alerts and "What to Order".
    track_inventory = Column(Boolean, default=True, server_default=sa_true(), nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    categories = relationship("Category", secondary=item_categories, backref="items")
    stock_transactions = relationship("StockTransaction", back_populates="item")
    bom_components = relationship(
        "BomComponent", foreign_keys="BomComponent.item_id",
        back_populates="item", cascade="all, delete-orphan",
        order_by="BomComponent.id",
    )
    # Reverse of bom_components: BOM rows on *other* items that list this
    # item as a component — i.e. "what is this item used to build". Read-only
    # from this side (no cascade) since deleting this item shouldn't delete
    # the assemblies that use it, just their (now-dangling) component rows —
    # same as any other FK; nothing currently blocks deleting a component
    # that's in use elsewhere.
    used_in_boms = relationship(
        "BomComponent", foreign_keys="BomComponent.component_item_id",
        back_populates="component_item", order_by="BomComponent.id",
    )
    attachments = relationship(
        "ItemAttachment", back_populates="item",
        cascade="all, delete-orphan", order_by="ItemAttachment.id",
    )


class ItemAttachment(Base):
    """A picture or PDF attached to an item. The file itself lives on disk
    under app/static/uploads/ (flat folder, unique stored filename) — only
    the metadata and path are kept in the database, never the file bytes."""
    __tablename__ = "item_attachments"

    id = Column(Integer, primary_key=True)
    item_id = Column(Integer, ForeignKey("items.id"), nullable=False)
    kind = Column(Enum("image", "pdf", name="attachment_kind"), nullable=False)
    original_filename = Column(String(255), nullable=False)
    stored_filename = Column(String(255), nullable=False, unique=True)
    uploaded_at = Column(DateTime, default=datetime.utcnow)

    item = relationship("Item", back_populates="attachments")


class BomComponent(Base):
    """One row of an assembled item's recipe: 'one unit of `item` requires
    `quantity` units of `component_item`'. Defined on the Item form itself."""
    __tablename__ = "bom_components"

    id = Column(Integer, primary_key=True)
    item_id = Column(Integer, ForeignKey("items.id"), nullable=False)
    component_item_id = Column(Integer, ForeignKey("items.id"), nullable=False)
    quantity = Column(Numeric(14, 4), nullable=False)

    item = relationship("Item", foreign_keys=[item_id], back_populates="bom_components")
    component_item = relationship("Item", foreign_keys=[component_item_id], back_populates="used_in_boms")


# ---------------------------------------------------------------------------
# Sales
# ---------------------------------------------------------------------------

class SalesOrder(Base):
    __tablename__ = "sales_orders"

    id = Column(Integer, primary_key=True)
    order_no = Column(String(40), unique=True, nullable=False, index=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    order_date = Column(DateTime, default=datetime.utcnow)
    status = Column(
        Enum("draft", "confirmed", "delivered", "cancelled", name="sales_status"),
        default="draft", nullable=False,
    )
    total_amount = Column(Numeric(14, 2), default=0)
    # Sum of each line's (Item.gst_percentage * line total), using each
    # item's *current* rate at the moment the order is saved — not stored
    # per line, since this app has no invoicing module yet and this is a
    # planning/estimate figure ("what will the invoice value be"), not a
    # legal tax record. Frozen at save time same as total_amount itself
    # (doesn't silently drift if an item's GST% changes later without the
    # order being re-saved); revisit with a real per-line rate snapshot if
    # a proper GST tax invoice gets built later. Grand total / "Invoice
    # Value" is total_amount + gst_amount, computed at display time rather
    # than stored a third time. No CGST/SGST/IGST split — deliberately one
    # blended figure, not a compliance-grade tax invoice.
    gst_amount = Column(Numeric(14, 2), default=0)
    # Freight charged on the order, before GST. Already INCLUDED in
    # total_amount (taxable value) and its 18% GST already included in
    # gst_amount, so every "total_amount + gst_amount" total stays right;
    # kept separately only so it can be shown and edited as its own row.
    freight_amount = Column(Numeric(14, 2), default=0, server_default="0", nullable=False)
    # Optional manual round-off typed in by the user (can be negative; 0 = none,
    # never auto-calculated). Already INCLUDED in total_amount, like freight_amount.
    round_off_amount = Column(Numeric(14, 2), default=0, server_default="0", nullable=False)
    notes = Column(Text)
    # The customer's own PO reference (their paperwork, not ours) — free text
    # since formats vary wildly by customer, plus the date on their PO,
    # which is often earlier than our order_date (their PO arrives, then we
    # get around to entering it). Both optional: not every order has a
    # formal customer PO behind it.
    customer_po_no = Column(String(80), nullable=True)
    customer_po_date = Column(DateTime, nullable=True)
    # Shown as "Delivery Asked": the date the customer wants the goods.
    expected_shipment_date = Column(DateTime, nullable=True)
    # Typed in by the team on the Confirmed Orders page (/sales/confirmed), not
    # on the order form. Date-only, same convention as the dates above.
    ready_for_dispatch_date = Column(DateTime, nullable=True)
    dispatch_comments = Column(Text, nullable=True)
    # Bill To / Ship To — plain text snapshots (see CustomerAddress's
    # docstring for why this isn't a FK to a saved address row), pre-filled
    # in the UI from a CustomerAddress pick but always freely editable.
    # `billing_address` always belongs to `customer` above; there's no
    # separate "bill to a different customer" concept, only ship-to.
    billing_address = Column(Text, nullable=True)
    shipping_address = Column(Text, nullable=True)
    # Set only when the delivery goes to a different party than the one
    # being billed (a dealer/OEM order shipped direct to their end
    # customer's site) — null means "ships to the same customer that's
    # billed". This is metadata for traceability/filtering; the address
    # that actually gets printed/used is still `shipping_address` above,
    # not derived from this at read time, same snapshot reasoning.
    ship_to_customer_id = Column(Integer, ForeignKey("customers.id"), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    customer = relationship("Customer", back_populates="sales_orders", foreign_keys=[customer_id])
    ship_to_customer = relationship("Customer", foreign_keys=[ship_to_customer_id])
    items = relationship("SalesOrderItem", back_populates="sales_order", cascade="all, delete-orphan")
    payment_terms = relationship(
        "SalesOrderPaymentTerm", back_populates="sales_order",
        cascade="all, delete-orphan", order_by="SalesOrderPaymentTerm.id",
    )
    # Not cascade="delete-orphan" — there's no delete route for a SalesOrder
    # today, but even if there were, an issued Invoice is its own financial
    # record and shouldn't vanish alongside the order. See Invoice's
    # docstring for the full Sales Order -> Invoice design.
    invoices = relationship("Invoice", back_populates="sales_order", order_by="Invoice.id")


class SalesOrderItem(Base):
    __tablename__ = "sales_order_items"

    id = Column(Integer, primary_key=True)
    sales_order_id = Column(Integer, ForeignKey("sales_orders.id"), nullable=False)
    item_id = Column(Integer, ForeignKey("items.id"), nullable=False)
    quantity = Column(Numeric(14, 4), nullable=False)
    unit_price = Column(Numeric(12, 2), nullable=False)
    total = Column(Numeric(14, 2), nullable=False)

    sales_order = relationship("SalesOrder", back_populates="items")
    item = relationship("Item")


class SalesOrderPaymentTerm(Base):
    """One milestone of a sales order's payment schedule — e.g. '30% Advance',
    'Balance on Delivery', 'Retention released after warranty'. Deliberately
    a free-text `description` rather than a fixed set of trigger types
    (advance/delivery/etc.): real payment terms are too varied to force into
    a rigid taxonomy, and `due_date` alone already gives the company-wide
    Payments Due view something concrete to sort and total by.

    `percentage` is optional and only used client-side to pre-fill `amount`
    (a % of the order's total at the moment it's typed) — same "computed
    default, editable afterward" pattern as SalesOrderItem.unit_price
    defaulting from Item.sales_price. `amount` is what's actually stored and
    used everywhere; nothing here re-derives it later if the order total
    changes, so a milestone's amount doesn't silently shift out from under
    a term that's already been agreed/invoiced.

    `secured_by` covers the case where a retention isn't literally withheld
    in cash but released against a bank guarantee instead — `bg_expiry_date`
    is only meaningful when `secured_by == 'bank_guarantee'`.

    `due_date` is the real, authoritative date once known, but most terms
    other than an advance aren't fixed dates at booking time — they're tied
    to a future invoice date this app doesn't have yet (no invoicing module
    exists — see "Known scope"). `days_after_invoice` captures that as a
    rule instead ("due 45 days after invoice") so it isn't lost while
    `due_date` sits blank. Deliberately not resolved into a real date by
    anything today; the natural place to do that is the future Sales
    Order → Invoice conversion, which will know the actual invoice date and
    can compute `due_date = invoice_date + days_after_invoice` for any term
    carried across. No `invoice_date` lives on `SalesOrder` for this reason
    either — that belongs on the future Invoice model, not guessed at here
    (a sales order could conceivably become more than one invoice later).
    If both `due_date` and `days_after_invoice` are set, `due_date` wins for
    display — it's the one you actually know for sure.

    `status`/`received_date` track whether the money has actually come in.
    Unlike the rest of a sales order (see SalesOrder.status and the edit
    routes in sales.py), payment terms are **not** locked by order status at
    all — editing them lives entirely in its own route
    (GET/POST /sales/{id}/payment-terms/edit), separate from the main order
    edit form, and works whether the order is draft, confirmed, delivered,
    or cancelled. That's deliberate: unlike line items, nothing about a
    payment term touches stock, so there's no integrity reason to lock it,
    and in practice most of these dates and amounts only become known well
    after the order itself is confirmed or even delivered. Marking a term
    received/pending is a further-separate action still
    (POST /sales/{id}/payment-terms/{term_id}/status) so a routine schedule
    edit can't accidentally revert one that's already been paid.
    `received_date` is asked for right on the Mark Received button (a date
    input defaulting to today, editable) rather than auto-stamped, since
    money that arrived a few days ago shouldn't have to be logged as today.

    **Known future extension**: which bank account the money actually
    landed in isn't tracked yet — there will eventually be a `BankAccount`
    model (the company holds more than one account) and this table will
    gain a nullable `bank_account_id` FK to it, filled in alongside
    `received_date` when a term is marked received. Not built yet since
    there's no bank account data anywhere in the app today; adding the
    column is a small, backward-compatible migration whenever that's
    needed, not something to design around prematurely now.
    """
    __tablename__ = "sales_order_payment_terms"

    id = Column(Integer, primary_key=True)
    sales_order_id = Column(Integer, ForeignKey("sales_orders.id"), nullable=False)
    description = Column(String(255), nullable=False)
    percentage = Column(Numeric(5, 2), nullable=True)
    amount = Column(Numeric(14, 2), nullable=False)
    due_date = Column(DateTime, nullable=True)
    days_after_invoice = Column(Integer, nullable=True)
    secured_by = Column(Enum("cash", "bank_guarantee", name="payment_term_security"), default="cash", nullable=False)
    bg_expiry_date = Column(DateTime, nullable=True)
    status = Column(Enum("pending", "received", name="payment_term_status"), default="pending", nullable=False)
    received_date = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    sales_order = relationship("SalesOrder", back_populates="payment_terms")


# ---------------------------------------------------------------------------
# Invoicing (Sales Order -> Invoice)
# ---------------------------------------------------------------------------

class Invoice(Base):
    """A (partial) tax invoice raised against a `confirmed` (or already
    `delivered`) Sales Order — one order can become more than one invoice
    (partial billing/shipment); one invoice always belongs to exactly one
    order. See claude/invoice-and-serial-tracking-design.md for the full
    design discussion this was built from.

    `invoice_no` is financial-year scoped (`INV/25-26/0001`, FY = Apr-Mar —
    see `next_invoice_no` in app/routers/invoices.py) and resets to 0001
    each April: same "count what's already there" approach as
    `SalesOrder.order_no`/`PurchaseOrder.order_no`, just counting rows that
    share this FY's prefix instead of the whole table.

    Bill To / Ship To are a full, independent snapshot (name, address, city,
    state, country, GSTIN) taken when the invoice is created — deliberately
    more complete than `SalesOrder.billing_address`/`shipping_address`
    (plain text only), since this is a real tax document rather than a
    planning one: it has to read exactly as issued even if the customer's
    saved details are edited later. Pre-filled from the order/customer, same
    "computed default, editable after" pattern used throughout this app.

    Lifecycle: `draft` (editable, no stock/serial effect) -> `issued`
    (locked; deducts stock per line and, for a `has_serial` line, consumes
    exactly `quantity` of that item's not-yet-shipped serials) ->
    `cancelled` (reverses both, if they happened — see `stock_deducted`).
    See app/routers/invoices.py: issue_invoice / cancel_invoice.

    `stock_deducted` records whether *issuing this invoice* itself actually
    moved stock — it doesn't for an invoice raised against an order that was
    already marked `delivered` via the Sales Order's own one-click button
    (stock already left then; this invoice is billing-only). Stored rather
    than re-derived from the order's status at cancel time, since the
    order's status can keep changing after this invoice is issued (e.g.
    another line's invoice later completing the order) — cancelling still
    needs to know what *this* invoice itself did, not what the order
    currently looks like.
    """
    __tablename__ = "invoices"

    id = Column(Integer, primary_key=True)
    invoice_no = Column(String(40), unique=True, nullable=False, index=True)
    sales_order_id = Column(Integer, ForeignKey("sales_orders.id"), nullable=False)
    invoice_date = Column(DateTime, default=datetime.utcnow, nullable=False)
    status = Column(
        Enum("draft", "issued", "cancelled", name="invoice_status"),
        default="draft", nullable=False,
    )

    bill_to_name = Column(String(200), nullable=True)
    bill_to_address = Column(Text, nullable=True)
    bill_to_city = Column(String(100), nullable=True)
    bill_to_state = Column(String(100), nullable=True)
    bill_to_country = Column(String(100), nullable=True)
    bill_to_gstin = Column(String(20), nullable=True)

    ship_to_name = Column(String(200), nullable=True)
    ship_to_address = Column(Text, nullable=True)
    ship_to_city = Column(String(100), nullable=True)
    ship_to_state = Column(String(100), nullable=True)
    ship_to_country = Column(String(100), nullable=True)
    ship_to_gstin = Column(String(20), nullable=True)

    notes = Column(Text, nullable=True)
    total_amount = Column(Numeric(14, 2), default=0)
    gst_amount = Column(Numeric(14, 2), default=0)
    stock_deducted = Column(Boolean, default=False, nullable=False)

    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    issued_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    issued_at = Column(DateTime, nullable=True)
    cancelled_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    cancelled_at = Column(DateTime, nullable=True)

    sales_order = relationship("SalesOrder", back_populates="invoices")
    items = relationship(
        "InvoiceItem", back_populates="invoice",
        cascade="all, delete-orphan", order_by="InvoiceItem.id",
    )
    created_by_user = relationship("User", foreign_keys=[created_by])
    issued_by_user = relationship("User", foreign_keys=[issued_by])
    cancelled_by_user = relationship("User", foreign_keys=[cancelled_by])


class InvoiceItem(Base):
    """One line of an Invoice — always traces back to the `SalesOrderItem`
    it was billed against (`sales_order_item_id`), so "how much of this
    order line has been invoiced" is always computed fresh by summing
    across an order's non-cancelled invoices (see
    app/routers/invoices.py:remaining_to_invoice), never a stored counter —
    same reasoning as compute_global_requirements/compute_demand_map.

    `unit_price`/`gst_percentage`/`hsn_code` are snapshotted here as of
    invoice time (not read live off `Item`), since this is a real tax
    document — same "freeze what was actually billed" reasoning as
    `SalesOrderItem.unit_price`, just carried one step further than
    `SalesOrder.gst_amount` currently does (see that column's docstring).
    A composite/assembly item appears as one line at its own price — no BOM
    explosion here, same as a Sales Order line.
    """
    __tablename__ = "invoice_items"

    id = Column(Integer, primary_key=True)
    invoice_id = Column(Integer, ForeignKey("invoices.id"), nullable=False)
    sales_order_item_id = Column(Integer, ForeignKey("sales_order_items.id"), nullable=False)
    item_id = Column(Integer, ForeignKey("items.id"), nullable=False)
    quantity = Column(Numeric(14, 4), nullable=False)
    unit_price = Column(Numeric(12, 2), nullable=False)
    gst_percentage = Column(Numeric(5, 2), nullable=True, default=0)
    hsn_code = Column(String(10), nullable=True)
    total = Column(Numeric(14, 2), nullable=False)

    invoice = relationship("Invoice", back_populates="items")
    sales_order_item = relationship("SalesOrderItem")
    item = relationship("Item")
    # The specific physical units shipped against this line, for a
    # has_serial item — populated when the invoice is issued (see
    # ItemSerial.invoice_item_id) and cleared again if the invoice is later
    # cancelled, freeing those serials back into the unshipped pool.
    serials = relationship("ItemSerial", back_populates="invoice_item")


# ---------------------------------------------------------------------------
# Purchase
# ---------------------------------------------------------------------------

class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"

    id = Column(Integer, primary_key=True)
    order_no = Column(String(40), unique=True, nullable=False, index=True)
    vendor_id = Column(Integer, ForeignKey("vendors.id"), nullable=False)
    order_date = Column(DateTime, default=datetime.utcnow)
    # draft -> pending_approval -> pending_confirmation -> ordered -> received
    # (or -> cancelled from any of the first four). Two separate sign-offs,
    # deliberately by two different gates:
    #   1. Staff moves a draft to pending_approval
    #      (send_purchase_order_for_approval). Only an admin account can
    #      then move it on to pending_confirmation (approve_purchase_order)
    #      or back to draft (reject_purchase_order) — see require_admin on
    #      both, in app/routers/purchase.py.
    #   2. Whoever holds the "confirm" permission on the Purchase module
    #      (a per-Role checkbox, assigned like any other permission — see
    #      RolePermission.can_confirm and app.auth.ACTIONS) then moves it on
    #      to ordered (confirm_purchase_order) or back to draft
    #      (reject_purchase_order_confirmation). Deliberately a different
    #      gate than step 1's admin-only approval — the point is a second,
    #      independent person, not the same admin confirming their own
    #      approval.
    # The PDF download (purchase_order_pdf) is gated on having reached
    # 'ordered' or later, so nothing goes out to a vendor until both sign-offs
    # are in.
    status = Column(
        Enum("draft", "pending_approval", "pending_confirmation", "ordered", "partially_received", "received", "cancelled", name="purchase_status"),
        default="draft", nullable=False,
    )
    # Partial receipts: vendors often ship part of a PO now and the rest
    # later. 'ordered' -> 'partially_received' once some but not all of the
    # ordered qty has come in (PurchaseOrderItem.received_quantity tracks it
    # per line), and the PO can be received again any number of times until
    # every line is complete -> 'received'. If the vendor won't supply the
    # balance, Short Close (purchase.py:short_close_purchase_order) moves a
    # 'partially_received' order straight to 'received' and records who/when/
    # why below — the un-received balance then simply stops counting as "on
    # order". All three stay null for an order that was received in full.
    short_closed_at = Column(DateTime, nullable=True)
    short_closed_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    short_close_reason = Column(Text, nullable=True)
    # 3-letter ISO code (INR, USD, ...) the vendor invoices this order in,
    # plus the INR-per-unit rate at order time — total_amount and every
    # PurchaseOrderItem.unit_price on this order are in `currency`, not
    # always INR. exchange_rate is captured for reference/audit only
    # (e.g. when an order was imported from an external system that
    # recorded its own rate); nothing in this app converts through it
    # automatically today. Added for vendors like an overseas parent
    # company that invoice in USD — see migration
    # d4f7a9c21b3e_add_purchase_order_currency.
    currency = Column(String(3), default="INR", nullable=False)
    exchange_rate = Column(Numeric(10, 4), default=1, nullable=False)
    total_amount = Column(Numeric(14, 2), default=0)  # subtotal, before GST
    # GST on the order (sum of line total x item.gst_percentage at save time;
    # INR orders only). Order value incl. GST = total_amount + gst_amount.
    gst_amount = Column(Numeric(14, 2), default=0, server_default="0", nullable=False)
    # Freight before GST; already included in total_amount, and its 18% GST
    # (INR orders only) in gst_amount. See SalesOrder.freight_amount.
    freight_amount = Column(Numeric(14, 2), default=0, server_default="0", nullable=False)
    # Optional manual round-off typed in by the user (can be negative; 0 = none,
    # never auto-calculated). Already INCLUDED in total_amount, like freight_amount.
    round_off_amount = Column(Numeric(14, 2), default=0, server_default="0", nullable=False)
    notes = Column(Text)
    # Free-text reference to the matching PO number(s) in Zoho (comma-separated
    # if several). Informational only.
    zoho_po_no = Column(String(255), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    # Set together by approve_purchase_order the moment an admin approves —
    # both stay null for an order that's never been through approval (e.g.
    # one from before this feature existed, still sitting in draft).
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    # Same idea, one step later: set together by confirm_purchase_order.
    # Deliberately a separate pair of columns from approved_by/approved_at
    # rather than reusing them — an order's approver and confirmer are
    # meant to be two different people, and this keeps both on the record.
    confirmed_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    confirmed_at = Column(DateTime, nullable=True)

    vendor = relationship("Vendor", back_populates="purchase_orders")
    items = relationship("PurchaseOrderItem", back_populates="purchase_order", cascade="all, delete-orphan")
    bills = relationship("Bill", back_populates="purchase_order")
    advances = relationship("PurchaseOrderAdvance", back_populates="purchase_order", order_by="PurchaseOrderAdvance.id")
    approved_by_user = relationship("User", foreign_keys=[approved_by])
    confirmed_by_user = relationship("User", foreign_keys=[confirmed_by])
    short_closed_by_user = relationship("User", foreign_keys=[short_closed_by])


class PurchaseOrderItem(Base):
    __tablename__ = "purchase_order_items"

    id = Column(Integer, primary_key=True)
    purchase_order_id = Column(Integer, ForeignKey("purchase_orders.id"), nullable=False)
    item_id = Column(Integer, ForeignKey("items.id"), nullable=False)
    quantity = Column(Numeric(14, 4), nullable=False)
    unit_price = Column(Numeric(14, 4), nullable=False)
    total = Column(Numeric(14, 2), nullable=False)
    # Per-line, not per-order: unlike SalesOrder.expected_shipment_date (one
    # date for the whole order), a single PO commonly bundles items from
    # different lead times off the same vendor, so each line tracks its own
    # expected delivery date. Optional/nullable so existing orders and lines
    # created without one aren't broken. Parsed from a bare <input
    # type=date> via purchase.py's _parse_date() as a naive midnight
    # datetime — same convention as SalesOrder.expected_shipment_date, so it
    # displays with a plain .strftime() in templates, never the IST-shifting
    # `dt` filter (see format_dt's docstring for why).
    # Shown as "Required Delivery": the date *we* need it by.
    expected_delivery_date = Column(DateTime, nullable=True)
    # The date the supplier says they can supply. Usually learnt after the PO
    # is ordered, so it is also editable on the PO page (update_supplier_dates).
    supplier_confirmed_date = Column(DateTime, nullable=True)
    # Running total of what has physically arrived against this line across
    # every receipt so far (see purchase.py:receive_purchase_order). Pending
    # = quantity - received_quantity. Never exceeds quantity — over-receipt
    # is rejected; edit the PO first if the vendor sends extra.
    received_quantity = Column(Numeric(14, 4), nullable=False, default=0, server_default="0")

    @property
    def pending_quantity(self):
        return max(float(self.quantity or 0) - float(self.received_quantity or 0), 0.0)

    purchase_order = relationship("PurchaseOrder", back_populates="items")
    item = relationship("Item")
    serials = relationship("ItemSerial", back_populates="purchase_order_item", cascade="all, delete-orphan")


# ---------------------------------------------------------------------------
# Bills (vendor bills / accounts payable) — see
# claude/vendor-bills-design.md for the full design discussion this was
# built from.
# ---------------------------------------------------------------------------

class Bill(Base):
    """A vendor's own bill/invoice for goods actually supplied — the
    accounts-payable counterpart to Invoice (accounts-receivable).
    `purchase_order_id` is set when this bill documents a PO that went
    through the normal approval -> ordered -> received workflow; left null
    for a purchase made with no PO at all.

    The two cases behave very differently underneath, both handled in
    app/routers/bills.py:
      - PO-based bill (purchase_order_id set): the PO's own Receive step
        already moved stock and captured serials
        (purchase.py:receive_purchase_order). This bill is a document-level
        record only — vendor's bill number/date, the billed amount and GST,
        an optional scanned attachment — and never touches stock itself.
        `stock_updated` stays False.
      - No-PO bill (purchase_order_id null): nothing has recorded this
        purchase anywhere yet, so *creating* this bill is what moves stock —
        its BillItem lines increase Item.current_stock (and, for a
        has_serial item, require serial numbers) exactly as a PO receipt
        would have, all in one step since the purchase already happened.
        `stock_updated` is set True once that's done.

    Payment tracking: `amount_paid`/`status` are kept in sync from the sum
    of this bill's BillPayment rows (see recompute_status in
    app/routers/bills.py) rather than being hand-edited — same
    "derive, don't hand-maintain" approach as
    InvoiceItem/remaining_to_invoice elsewhere in this app. BillPayment is
    kept as its own table (not just a running total) so a bulk bank-payment
    Excel export / payment report can be built as follow-up work without a
    schema change — not built yet, per the user's own "future plan" note.
    """
    __tablename__ = "bills"

    id = Column(Integer, primary_key=True)
    # Internal system reference, financial-year scoped like invoice_no
    # (BILL/25-26/0001, resets every April) — see next_bill_ref in
    # app/routers/bills.py. Distinct from vendor_bill_no below, which is
    # whatever number the vendor printed on their own bill.
    bill_ref = Column(String(40), unique=True, nullable=False, index=True)
    vendor_id = Column(Integer, ForeignKey("vendors.id"), nullable=False)
    purchase_order_id = Column(Integer, ForeignKey("purchase_orders.id"), nullable=True)

    vendor_bill_no = Column(String(60), nullable=False)
    bill_date = Column(DateTime, nullable=False)
    due_date = Column(DateTime, nullable=True)

    taxable_amount = Column(Numeric(14, 2), default=0)
    gst_amount = Column(Numeric(14, 2), default=0)
    # Freight billed by the vendor, before GST. Already INCLUDED in
    # taxable_amount, and its 18% GST (FREIGHT_GST_PERCENT) in gst_amount.
    freight_amount = Column(Numeric(14, 2), default=0, server_default="0", nullable=False)
    # Manual +/- adjustment so the bill total matches the vendor's printed total
    # (e.g. unit price 36.0656 x 305 m shown as 36.07 on the invoice).
    round_off_amount = Column(Numeric(14, 2), default=0, server_default="0", nullable=False)
    total_amount = Column(Numeric(14, 2), default=0, nullable=False)
    amount_paid = Column(Numeric(14, 2), default=0, nullable=False)

    status = Column(
        Enum("unpaid", "partially_paid", "paid", "cancelled", name="bill_status"),
        default="unpaid", nullable=False,
    )
    notes = Column(Text, nullable=True)

    attachment_original_filename = Column(String(255), nullable=True)
    attachment_stored_filename = Column(String(255), nullable=True)

    stock_updated = Column(Boolean, default=False, nullable=False)

    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    cancelled_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    cancelled_at = Column(DateTime, nullable=True)

    vendor = relationship("Vendor", back_populates="bills")
    purchase_order = relationship("PurchaseOrder", back_populates="bills")
    items = relationship("BillItem", back_populates="bill", cascade="all, delete-orphan", order_by="BillItem.id")
    payments = relationship("BillPayment", back_populates="bill", cascade="all, delete-orphan", order_by="BillPayment.id")
    created_by_user = relationship("User", foreign_keys=[created_by])
    cancelled_by_user = relationship("User", foreign_keys=[cancelled_by])


class BillItem(Base):
    """One line of a Bill. For a PO-based bill these are pre-filled from the
    PO's own lines (purchase_order_item_id set) purely for the record —
    quantities here never move stock, since the PO's Receive step already
    did that. For a no-PO bill, purchase_order_item_id is null and this
    line's quantity is exactly what create_bill adds to stock (and, for a
    has_serial item, the serials captured against it).

    unit_price/gst_percentage/hsn_code are snapshotted here as of bill time
    (not read live off Item) — same "freeze what was actually billed"
    reasoning as InvoiceItem.
    """
    __tablename__ = "bill_items"

    id = Column(Integer, primary_key=True)
    bill_id = Column(Integer, ForeignKey("bills.id"), nullable=False)
    purchase_order_item_id = Column(Integer, ForeignKey("purchase_order_items.id"), nullable=True)
    item_id = Column(Integer, ForeignKey("items.id"), nullable=False)
    quantity = Column(Numeric(14, 4), nullable=False)
    unit_price = Column(Numeric(14, 4), nullable=False)
    gst_percentage = Column(Numeric(5, 2), nullable=True, default=0)
    hsn_code = Column(String(10), nullable=True)
    total = Column(Numeric(14, 2), nullable=False)

    bill = relationship("Bill", back_populates="items")
    purchase_order_item = relationship("PurchaseOrderItem")
    item = relationship("Item")
    serials = relationship("ItemSerial", back_populates="bill_item")


class BillPayment(Base):
    """One payment made against a Bill. Kept as its own table (rather than a
    single amount_paid field the user edits directly) so each part-payment
    is on record with its own date/mode/reference — the base for the
    payment report / bulk-bank-payment Excel export the user wants as
    follow-up work; nothing here builds that yet. Bill.amount_paid/status
    are recomputed from these rows, never edited directly (see
    app/routers/bills.py:recompute_bill_status)."""
    __tablename__ = "bill_payments"

    id = Column(Integer, primary_key=True)
    bill_id = Column(Integer, ForeignKey("bills.id"), nullable=False)
    payment_date = Column(DateTime, default=datetime.utcnow, nullable=False)
    amount = Column(Numeric(14, 2), nullable=False)
    mode = Column(String(30), nullable=True)
    reference_no = Column(String(80), nullable=True)
    notes = Column(Text, nullable=True)
    # Set when a bank-confirmed PaymentLine created this payment
    # (app/payments_service.py:sync_source) rather than it being typed in.
    payment_line_id = Column(Integer, ForeignKey("payment_lines.id"), nullable=True, index=True)
    # Set when this payment is (part of) a PO advance applied to the bill
    # (app/po_advances.py:apply_po_advances).
    po_advance_id = Column(Integer, ForeignKey("purchase_order_advances.id"), nullable=True, index=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    bill = relationship("Bill", back_populates="payments")
    created_by_user = relationship("User", foreign_keys=[created_by])
    po_advance = relationship("PurchaseOrderAdvance")


class PurchaseOrderAdvance(Base):
    """Money actually paid to the vendor in advance against a PO, before (or
    between) shipments. A row exists only once the money has really gone out:
    on bank confirmation of a PO_ADVANCE PaymentLine (payment_line_id set), or
    when a cheque/cash advance is recorded by hand. Never edited: how much is
    still unused is amount minus the BillPayment rows that point at it
    (po_advance_id), so a vendor supplying a PO in parts consumes the advance
    bill by bill. See app/po_advances.py."""
    __tablename__ = "purchase_order_advances"

    id = Column(Integer, primary_key=True)
    purchase_order_id = Column(Integer, ForeignKey("purchase_orders.id"), nullable=False, index=True)
    amount = Column(Numeric(14, 2), nullable=False)
    paid_date = Column(DateTime, default=datetime.utcnow, nullable=False)
    mode = Column(String(30), nullable=True)
    reference_no = Column(String(80), nullable=True)
    notes = Column(Text, nullable=True)
    payment_line_id = Column(Integer, ForeignKey("payment_lines.id"), nullable=True, index=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    purchase_order = relationship("PurchaseOrder", back_populates="advances")


# ---------------------------------------------------------------------------
# Production (assembling stock of one item out of others, per its BOM)
# ---------------------------------------------------------------------------

class ProductionOrder(Base):
    __tablename__ = "production_orders"

    id = Column(Integer, primary_key=True)
    order_no = Column(String(40), unique=True, nullable=False, index=True)
    item_id = Column(Integer, ForeignKey("items.id"), nullable=False)
    quantity = Column(Numeric(14, 4), nullable=False)
    order_date = Column(DateTime, default=datetime.utcnow)
    status = Column(
        Enum("draft", "completed", "cancelled", name="production_status"),
        default="draft", nullable=False,
    )
    notes = Column(Text)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    item = relationship("Item", foreign_keys=[item_id])
    components = relationship("ProductionOrderComponent", back_populates="production_order", cascade="all, delete-orphan")
    # Serial numbers captured for the finished item when this order is
    # completed (only populated for a has_serial item — see
    # complete_production_order). Not cascade="delete-orphan": there's no
    # delete route for a ProductionOrder today, but even if there were,
    # a captured serial is inventory-audit data, not something that should
    # silently vanish alongside its originating order.
    serials = relationship("ItemSerial", back_populates="production_order")


class ProductionOrderComponent(Base):
    """A snapshot of one BOM line at the time the production order was
    created, so editing an item's recipe later doesn't rewrite history."""
    __tablename__ = "production_order_components"

    id = Column(Integer, primary_key=True)
    production_order_id = Column(Integer, ForeignKey("production_orders.id"), nullable=False)
    component_item_id = Column(Integer, ForeignKey("items.id"), nullable=False)
    quantity_per_unit = Column(Numeric(14, 4), nullable=False)
    quantity_required = Column(Numeric(14, 4), nullable=False)  # quantity_per_unit * order.quantity

    production_order = relationship("ProductionOrder", back_populates="components")
    component_item = relationship("Item")


# ---------------------------------------------------------------------------
# Inventory
# ---------------------------------------------------------------------------

class StockTransaction(Base):
    __tablename__ = "stock_transactions"

    id = Column(Integer, primary_key=True)
    item_id = Column(Integer, ForeignKey("items.id"), nullable=False)
    transaction_type = Column(Enum("IN", "OUT", "ADJUST", name="stock_txn_type"), nullable=False)
    quantity = Column(Numeric(14, 4), nullable=False)  # always positive; type determines direction
    reference_type = Column(String(30))  # 'sales_order' | 'purchase_order' | 'invoice' | 'manual' | 'production_order'
    reference_id = Column(Integer, nullable=True)
    notes = Column(Text)
    transaction_date = Column(DateTime, default=datetime.utcnow)

    item = relationship("Item", back_populates="stock_transactions")


class ItemSerial(Base):
    """One row per physical unit of a serialized item — captured either when
    a Purchase Order is received (goods receipt: `purchase_order_id` /
    `purchase_order_item_id`) or when a Production Order is completed
    (built in-house rather than bought: `production_order_id`, set by
    `complete_production_order`). Exactly one of those two origins is set
    per row in practice — nothing enforces that with a DB constraint (see
    this app's general style of validating in the route, not the schema),
    but the two capture flows each only ever populate their own side.

    Outbound side: `invoice_item_id`/`shipped_at` are set when this serial
    is consumed by issuing an Invoice for a `has_serial` line (see
    app/routers/invoices.py:issue_invoice) — both null means the unit is
    still physically in stock and unshipped. A row can go back to null if
    that invoice is later cancelled (app/routers/invoices.py:cancel_invoice),
    freeing the physical unit back into the unshipped pool exactly as if it
    had never been invoiced. "Unshipped serials for this item" is always
    `ItemSerial.invoice_item_id.is_(None)`, never a separate stored flag.
    """
    __tablename__ = "item_serials"
    __table_args__ = (UniqueConstraint("item_id", "serial_number", name="uq_item_serial"),)

    id = Column(Integer, primary_key=True)
    item_id = Column(Integer, ForeignKey("items.id"), nullable=False)
    serial_number = Column(String(120), nullable=False)
    purchase_order_id = Column(Integer, ForeignKey("purchase_orders.id"), nullable=True)
    purchase_order_item_id = Column(Integer, ForeignKey("purchase_order_items.id"), nullable=True)
    production_order_id = Column(Integer, ForeignKey("production_orders.id"), nullable=True)
    invoice_item_id = Column(Integer, ForeignKey("invoice_items.id"), nullable=True)
    # Set when this serial was captured by recording a no-PO Bill directly
    # (see BillItem/Bill in this file) rather than by receiving a Purchase
    # Order — exactly one of purchase_order_item_id / bill_item_id /
    # production_order_id is set per row in practice, same "validate in the
    # route, not the schema" style as the other two origins above.
    bill_item_id = Column(Integer, ForeignKey("bill_items.id"), nullable=True)
    received_at = Column(DateTime, default=datetime.utcnow)
    shipped_at = Column(DateTime, nullable=True)

    item = relationship("Item")
    purchase_order = relationship("PurchaseOrder")
    purchase_order_item = relationship("PurchaseOrderItem", back_populates="serials")
    invoice_item = relationship("InvoiceItem", back_populates="serials")
    bill_item = relationship("BillItem", back_populates="serials")
    production_order = relationship("ProductionOrder", back_populates="serials")


# ---------------------------------------------------------------------------
# Bank payments (send -> queue -> batch -> bank file -> bank confirmation)
# Ported from CRM2; see "Bank payments" in CLAUDE.md.
# ---------------------------------------------------------------------------

class Payee(Base):
    """A beneficiary that is not a Vendor (owner, landlord, utility, one-off).
    Vendors are paid from their bill, using the bank details on Vendor."""
    __tablename__ = "payees"

    id = Column(Integer, primary_key=True)
    name = Column(String(150), nullable=False)
    is_confidential = Column(Boolean, default=False, server_default="0", nullable=False)
    nickname = Column(String(60), nullable=True)
    category = Column(String(20), nullable=False, default="Other")
    bank_name = Column(String(60), nullable=True)
    account_no = Column(String(30), nullable=True)
    ifsc = Column(String(15), nullable=True)
    mobile = Column(String(15), nullable=True)
    email = Column(String(100), nullable=True)
    default_remark = Column(String(100), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    is_deleted = Column(Boolean, nullable=False, default=False)  # soft delete: history kept
    created_at = Column(DateTime, default=datetime.utcnow)


class ExpenseTemplate(Base):
    """A recurring expense (rent, electricity ...). Creates nothing by itself:
    'Prepare recurring' turns each active template into that month's entry."""
    __tablename__ = "expense_templates"

    id = Column(Integer, primary_key=True)
    payee_id = Column(Integer, ForeignKey("payees.id"), nullable=False)
    category = Column(String(20), nullable=False)
    description = Column(String(100), nullable=True)
    amount = Column(Numeric(12, 2), nullable=False)
    day_of_month = Column(Integer, nullable=False, default=1)  # 1-28
    is_active = Column(Boolean, nullable=False, default=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    payee = relationship("Payee")


class ExpenseEntry(Base):
    """One amount to pay one payee for one month. `status` mirrors the bank
    payment: Pending -> Queued -> In batch -> Downloaded -> Paid."""
    __tablename__ = "expense_entries"
    __table_args__ = (UniqueConstraint("template_id", "period_year", "period_month", name="uq_expense_template_period"),)

    id = Column(Integer, primary_key=True)
    payee_id = Column(Integer, ForeignKey("payees.id"), nullable=False)
    template_id = Column(Integer, ForeignKey("expense_templates.id"), nullable=True)
    category = Column(String(20), nullable=False)
    description = Column(String(100), nullable=True)
    bill_no = Column(String(40), nullable=True)
    amount = Column(Numeric(12, 2), nullable=False)
    due_date = Column(Date, nullable=False)
    period_year = Column(Integer, nullable=False)
    period_month = Column(Integer, nullable=False)
    status = Column(String(12), nullable=False, default="Pending")
    is_cancelled = Column(Boolean, nullable=False, default=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    payee = relationship("Payee")


class PaymentBatch(Base):
    """A bank bulk-upload file for one pay date. Open -> Downloaded (file
    made, NOT complete) -> Confirmed (bank confirmation loaded) / Cancelled."""
    __tablename__ = "payment_batches"

    id = Column(Integer, primary_key=True)
    batch_no = Column(String(30), nullable=False, unique=True)
    title = Column(String(100), nullable=True)
    pay_date = Column(Date, nullable=False)
    status = Column(String(12), nullable=False, default="Open")
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    exported_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    exported_at = Column(DateTime, nullable=True)
    cancel_reason = Column(String(200), nullable=True)
    file_name = Column(String(120), nullable=True)  # fixed at first download, never changed

    lines = relationship("PaymentLine", back_populates="batch", order_by="PaymentLine.id")


class PaymentLine(Base):
    """One payment. Created by the page it comes from (a bill, an expense, a
    payee) as Queued. Queued -> Batched -> Downloaded -> Confirmed (only when
    the bank's confirmation is loaded); Withdrawn = taken back out."""
    __tablename__ = "payment_lines"

    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("payment_batches.id"), nullable=True)
    source_type = Column(String(10), nullable=False)  # BILL / EXPENSE / PAYEE / PO_ADVANCE
    source_id = Column(Integer, nullable=True)
    payee_id = Column(Integer, ForeignKey("payees.id"), nullable=True)
    vendor_id = Column(Integer, ForeignKey("vendors.id"), nullable=True)
    beneficiary_name = Column(String(150), nullable=False)
    account_no = Column(String(30), nullable=True)
    ifsc = Column(String(15), nullable=True)
    bank_name = Column(String(60), nullable=True)
    mode = Column(String(6), nullable=False, default="NEFT")
    amount = Column(Numeric(12, 2), nullable=False)
    remark = Column(String(100), nullable=True)
    pay_date = Column(Date, nullable=True)
    requested_pay_date = Column(Date, nullable=True)
    status = Column(String(12), nullable=False, default="Queued", index=True)
    requested_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    requested_at = Column(DateTime, nullable=True)
    exported_at = Column(DateTime, nullable=True)
    bank_ref = Column(String(40), nullable=True)  # UTR
    confirmed_on = Column(Date, nullable=True)
    withdraw_reason = Column(String(200), nullable=True)
    bank_note = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    batch = relationship("PaymentBatch", back_populates="lines")


class PaymentConfirmation(Base):
    """The bank's confirmation file for a batch (first file per batch)."""
    __tablename__ = "payment_confirmations"

    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("payment_batches.id"), nullable=False, unique=True)
    file_name = Column(String(200), nullable=True)
    file_data = Column(LargeBinary(length=16777215), nullable=True)
    uploaded_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    uploaded_at = Column(DateTime, default=datetime.utcnow)
    lines_matched = Column(Integer, nullable=True)
    notes = Column(String(200), nullable=True)


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------

class AuditLog(Base):
    """One row per changed field on a tracked mutation — editing a Purchase
    Order's vendor and one line's price produces two rows sharing the same
    (entity_type, entity_id, action, created_at) grouping, one per field.
    A create/delete/status-change/receive-style event that isn't really a
    field-by-field diff gets exactly one row instead, with `field_name` left
    null and a short human-readable note in `new_value` (see
    app/audit.py:log_action).

    Deliberately explicit-per-route — every mutating route that's in scope
    calls into app/audit.py itself, right where it makes the change — rather
    than a generic SQLAlchemy `before_flush` hook that would fire for every
    column on every table. Same reasoning as this app's other transactional
    writes (StockTransaction, ItemSerial): a global hook can't easily attach
    a human-readable `entity_label`, can't tell "changed via the Edit form"
    apart from "system recomputed a total", and would need an equally
    explicit allow-list to avoid logging incidental columns nobody asked to
    track anyway. See CLAUDE.md's established pattern.

    Only wired into the high-value areas agreed on first: Items (pricing/
    stock-affecting fields), Sales Orders and Purchase Orders (including
    status transitions and receiving), Invoices (create/edit/issue/cancel —
    see app/routers/invoices.py), Inventory manual adjustments, and
    Users/Roles (permission changes). Customers, Vendors, and Production
    aren't covered yet — a deliberate first-pass scope, not an oversight;
    extend the same way (call log_field_changes/log_action from the route)
    if/when those need it too.

    `username` is a point-in-time snapshot (not just a FK join) so a log
    entry still reads correctly even if the user's account is later renamed
    — same "snapshot at the moment of the action" convention as
    SalesOrderItem.unit_price. `entity_label` is the same idea for the
    record itself (e.g. an order's order_no, an item's name at the time),
    so the log stays readable without a join even if the underlying row is
    later deleted (items can be, per get_item_delete_blockers) or renamed.

    Values are always stored as plain strings (str() of whatever the field
    held) — this is a human-readable log for staff to review, not a typed
    replay/undo mechanism.
    """
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    username = Column(String(80), nullable=True)
    entity_type = Column(String(50), nullable=False, index=True)
    entity_id = Column(Integer, nullable=False, index=True)
    entity_label = Column(String(200), nullable=True)
    action = Column(String(30), nullable=False)
    field_name = Column(String(80), nullable=True)
    old_value = Column(Text, nullable=True)
    new_value = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)

    user = relationship("User")
