from flask_sqlalchemy import SQLAlchemy
from datetime import datetime
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()


def money_fmt(value):
    return f"{(value or 0):,.0f} MAD"


class BaseModel(db.Model):
    __abstract__ = True

    def created_on_label(self):
        created_at = getattr(self, 'created_at', None)
        return created_at.strftime('%B %d, %Y') if created_at else 'N/A'

    def total_value(self):
        if hasattr(self, 'total'):
            return getattr(self, 'total', 0.0) or 0.0
        return getattr(self, 'total_amount', 0.0) or 0.0

    def status_label(self):
        return getattr(self, 'status', '') or ''

    def is_status(self, *statuses):
        return self.status_label() in statuses


class Partner(BaseModel):
    __abstract__ = True

    def display_name(self):
        return getattr(self, 'name', '') or getattr(self, 'company', '') or 'Partner'

    def is_archived(self):
        return bool(getattr(self, 'archived', False))

    def document_contact_lines(self):
        values = [
            getattr(self, 'company', ''),
            getattr(self, 'email', ''),
            getattr(self, 'phone', ''),
        ]
        return [value for value in values if value]


class Document(BaseModel):
    __abstract__ = True

    pdf_issued_label = 'Issued'

    def pdf_reference(self):
        return getattr(self, 'reference', '')

    def pdf_status(self):
        return getattr(self, 'status', '')

    def pdf_issued_value(self):
        created_at = getattr(self, 'created_at', None)
        return created_at.strftime('%B %d, %Y') if created_at else 'N/A'

    def pdf_due_value(self):
        return None

    def pdf_left_block(self):
        return {'title': 'From', 'name': 'HMMS', 'lines': []}

    def pdf_right_block(self):
        return {'title': 'To', 'name': '', 'lines': []}

    def pdf_table_headers(self):
        return ['Item', 'Qty', 'Unit Price', 'Subtotal']

    def pdf_table_rows(self):
        return []

    def pdf_summary_rows(self):
        return [{'label': 'Total', 'value': money_fmt(self.total_value()), 'is_total': True}]

    def pdf_fallback_title(self):
        return f"Document {self.pdf_reference()}"

    def pdf_fallback_lines(self):
        lines = [
            f"Reference: {self.pdf_reference()}",
            f"Status: {self.pdf_status()}",
            f"{self.pdf_issued_label}: {self.pdf_issued_value()}",
        ]
        due_value = self.pdf_due_value()
        if due_value:
            lines.append(f"Due: {due_value}")
        lines.append('')
        lines.append('Lines:')
        for row in self.pdf_table_rows():
            lines.append('- ' + ' | '.join(str(cell) for cell in row))
        lines.append('')
        for summary in self.pdf_summary_rows():
            lines.append(f"{summary['label']}: {summary['value']}")
        return lines

    def is_cancelled(self):
        return self.is_status('Cancelled')

    def can_cancel(self):
        return not self.is_cancelled() and not self.is_status('Paid', 'Refunded', 'Credited')


class Return(Document):
    __abstract__ = True

    def can_confirm(self):
        return self.is_status('Draft')

    def can_cancel(self):
        return self.is_status('Draft', 'Confirmed', 'StockUpdated')


class User(BaseModel):
    __tablename__ = 'users'
    user_id  = db.Column(db.Integer, primary_key=True)
    name     = db.Column(db.String(100), nullable=False)
    email    = db.Column(db.String(100), unique=True, nullable=False)
    password = db.Column(db.String(100), nullable=False)
    role     = db.Column(db.String(50), nullable=False)
    avatar   = db.Column(db.String(200), default='')
    failed_attempts = db.Column(db.Integer, default=0)
    is_blocked = db.Column(db.Boolean, default=False)
    is_active = db.Column(db.Boolean, default=True)
    last_login_at = db.Column(db.DateTime, nullable=True)
    notifications = db.relationship('Notification', backref='user', lazy=True, cascade='all, delete-orphan')

    def set_password(self, raw_password):
        self.password = generate_password_hash(raw_password)

    def check_password(self, raw_password):
        if self.password.startswith('pbkdf2:') or self.password.startswith('scrypt:'):
            return check_password_hash(self.password, raw_password)
        return self.password == raw_password

    def has_permission(self, *roles):
        return self.is_active and not self.is_blocked and self.role in roles

    def role_label(self):
        return self.role or 'User'

    def can_login(self):
        return self.is_active and not self.is_blocked

    def block(self):
        self.is_blocked = True

    def unblock(self):
        self.is_blocked = False
        self.failed_attempts = 0


class Client(Partner):
    __tablename__ = 'clients'
    client_id   = db.Column(db.Integer, primary_key=True)
    name        = db.Column(db.String(150), nullable=False)
    email       = db.Column(db.String(150), unique=True, nullable=False)
    phone       = db.Column(db.String(30), default='')
    company     = db.Column(db.String(150), default='')
    address     = db.Column(db.String(250), default='')
    photo       = db.Column(db.String(200), default='')
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    archived    = db.Column(db.Boolean, default=False)
    quotations  = db.relationship('Quotation', backref='client', lazy=True)
    payments    = db.relationship('Payment', backref='client', lazy=True, foreign_keys='Payment.client_id')
    client_returns = db.relationship('ClientReturn', backref='client', lazy=True)


class Supplier(Partner):
    __tablename__ = 'suppliers'
    supplier_id  = db.Column(db.Integer, primary_key=True)
    name         = db.Column(db.String(150), nullable=False)
    email        = db.Column(db.String(150), unique=True, nullable=False)
    phone        = db.Column(db.String(30), default='')
    company      = db.Column(db.String(150), default='')
    address      = db.Column(db.String(250), default='')
    contact_name = db.Column(db.String(150), default='')
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    archived     = db.Column(db.Boolean, default=False)
    products     = db.relationship('Product', backref='supplier', lazy=True)
    purchase_orders = db.relationship('PurchaseOrder', backref='supplier', lazy=True)
    payments     = db.relationship('Payment', backref='supplier', lazy=True, foreign_keys='Payment.supplier_id')
    supplier_returns = db.relationship('SupplierReturn', backref='supplier', lazy=True)


class Product(BaseModel):
    __tablename__ = 'products'
    product_id  = db.Column(db.Integer, primary_key=True)
    name        = db.Column(db.String(150), nullable=False)
    description = db.Column(db.Text, default='')
    price       = db.Column(db.Float, nullable=False, default=0.0)
    stock       = db.Column(db.Integer, default=0)
    cost        = db.Column(db.Float, default=0.0)
    stock_minimum = db.Column(db.Integer, default=0)
    stock_maximum = db.Column(db.Integer, default=0)
    category    = db.Column(db.String(100), default='General')
    tax_rate    = db.Column(db.Float, default=20.0)
    photo       = db.Column(db.String(200), default='')
    supplier_id = db.Column(db.Integer, db.ForeignKey('suppliers.supplier_id'), nullable=True)
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    archived    = db.Column(db.Boolean, default=False)
    stock_movements = db.relationship('StockMovement', backref='product', lazy=True, cascade='all, delete-orphan')

    def is_low_stock(self):
        return self.stock <= (self.stock_minimum or 0)

    def is_over_stock(self):
        return self.stock_maximum > 0 and self.stock >= self.stock_maximum

    def calculate_tax(self, amount=None):
        base = self.price if amount is None else amount
        return base * (self.tax_rate or 0) / 100

    def update_stock(self, quantity_delta):
        self.stock = max(0, (self.stock or 0) + quantity_delta)

    def stock_state(self):
        if self.is_low_stock():
            return 'low'
        if self.is_over_stock():
            return 'over'
        return 'normal'


class Quotation(Document):
    __tablename__ = 'quotations'
    quotation_id = db.Column(db.Integer, primary_key=True)
    reference    = db.Column(db.String(50), unique=True, nullable=False)
    client_id    = db.Column(db.Integer, db.ForeignKey('clients.client_id'), nullable=False)
    created_by_user_id = db.Column(db.Integer, db.ForeignKey('users.user_id'), nullable=True)
    status       = db.Column(db.String(30), default='Draft')
    total        = db.Column(db.Float, default=0.0)
    promo_code   = db.Column(db.String(50), default='')
    discount_amount = db.Column(db.Float, default=0.0)
    tax_amount   = db.Column(db.Float, default=0.0)
    notes        = db.Column(db.Text, default='')
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    sent_at      = db.Column(db.DateTime, nullable=True)
    expiry_date  = db.Column(db.DateTime, nullable=True)
    lines        = db.relationship('QuotationLine', backref='quotation', lazy=True, cascade='all, delete-orphan')
    order        = db.relationship('Order', backref='quotation', uselist=False, lazy=True)
    created_by   = db.relationship('User', foreign_keys=[created_by_user_id])

    def calc_total(self):
        line_total = sum(l.subtotal for l in self.lines)
        taxed = sum((l.subtotal or 0) * (getattr(l, 'tax_rate', 0) or 0) / 100 for l in self.lines)
        self.tax_amount = taxed
        self.total = max(0, line_total + taxed - (self.discount_amount or 0))

    def pdf_due_value(self):
        return self.expiry_date.strftime('%B %d, %Y') if self.expiry_date else None

    def pdf_left_block(self):
        return {'title': 'From', 'name': 'HMMS Sales', 'lines': ['sales@hmms.ma']}

    def pdf_right_block(self):
        return {'title': 'Bill To', 'name': self.client.name, 'lines': self.client.document_contact_lines()}

    def pdf_table_rows(self):
        return [line.document_cells() for line in self.lines]

    def pdf_summary_rows(self):
        return [
            {'label': 'Tax Amount', 'value': money_fmt(self.tax_amount), 'is_total': False},
            {'label': 'Discount', 'value': money_fmt(self.discount_amount), 'is_total': False},
            {'label': 'Total', 'value': money_fmt(self.total), 'is_total': True},
        ]

    def conversion_state(self):
        if self.order:
            return 'Converted'
        return self.status

    def can_send(self):
        return self.is_status('Draft')

    def can_confirm(self):
        return self.is_status('Draft', 'Sent')

    def can_cancel(self):
        return self.is_status('Draft', 'Sent')

    def can_convert_to_order(self):
        return self.can_confirm() and not self.order

    def mark_sent(self):
        self.status = 'Sent'
        self.sent_at = datetime.utcnow()


class QuotationLine(db.Model):
    __tablename__ = 'quotation_lines'
    line_id      = db.Column(db.Integer, primary_key=True)
    quotation_id = db.Column(db.Integer, db.ForeignKey('quotations.quotation_id'), nullable=False)
    product_id   = db.Column(db.Integer, db.ForeignKey('products.product_id'), nullable=False)
    quantity     = db.Column(db.Integer, default=1)
    unit_price   = db.Column(db.Float, default=0.0)
    discount     = db.Column(db.Float, default=0.0)
    tax_rate     = db.Column(db.Float, default=0.0)
    subtotal     = db.Column(db.Float, default=0.0)
    product      = db.relationship('Product')

    def calc_subtotal(self):
        gross = self.quantity * self.unit_price
        self.subtotal = max(0, gross - (self.discount or 0))

    def document_cells(self):
        return [self.product.name, str(self.quantity), money_fmt(self.unit_price), money_fmt(self.subtotal)]


class Order(Document):
    __tablename__ = 'orders'
    order_id     = db.Column(db.Integer, primary_key=True)
    reference    = db.Column(db.String(50), unique=True, nullable=False)
    quotation_id = db.Column(db.Integer, db.ForeignKey('quotations.quotation_id'), nullable=False)
    status       = db.Column(db.String(30), default='In Progress')
    total        = db.Column(db.Float, default=0.0)
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    approved_at  = db.Column(db.DateTime, nullable=True)
    invoice      = db.relationship('Invoice', backref='order', uselist=False, lazy=True)

    pdf_issued_label = 'Created'

    def pdf_left_block(self):
        return {'title': 'From', 'name': 'HMMS Sales', 'lines': ['sales@hmms.ma']}

    def pdf_right_block(self):
        return {'title': 'Client', 'name': self.quotation.client.name, 'lines': self.quotation.client.document_contact_lines()}

    def pdf_table_rows(self):
        return [line.document_cells() for line in self.quotation.lines]

    def pdf_summary_rows(self):
        return [
            {'label': 'From Quotation', 'value': self.quotation.reference, 'is_total': False},
            {'label': 'Total', 'value': money_fmt(self.total), 'is_total': True},
        ]

    def requires_approval(self):
        return (self.total or 0) > 10000

    def can_approve(self):
        return self.is_status('Pending Approval')

    def can_reject(self):
        return self.is_status('Pending Approval')

    def can_generate_invoice(self):
        return not self.invoice and self.is_status('In Progress', 'Approved', 'Done')

    def mark_approved(self):
        self.status = 'Approved'
        self.approved_at = datetime.utcnow()

    def can_cancel(self):
        return self.is_status('In Progress', 'Pending Approval', 'Approved')


class Invoice(Document):
    __tablename__ = 'invoices'
    invoice_id   = db.Column(db.Integer, primary_key=True)
    reference    = db.Column(db.String(50), unique=True, nullable=False)
    order_id     = db.Column(db.Integer, db.ForeignKey('orders.order_id'), nullable=False)
    status       = db.Column(db.String(30), default='Unpaid')
    total        = db.Column(db.Float, default=0.0)
    due_date     = db.Column(db.DateTime, nullable=True)
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    validated_at = db.Column(db.DateTime, nullable=True)
    paid_at      = db.Column(db.DateTime, nullable=True)
    payments     = db.relationship('Payment', backref='invoice', lazy=True, foreign_keys='Payment.invoice_id')

    def pdf_due_value(self):
        return self.due_date.strftime('%B %d, %Y') if self.due_date else None

    def pdf_left_block(self):
        return {'title': 'From', 'name': 'HMMS Sales', 'lines': ['sales@hmms.ma']}

    def pdf_right_block(self):
        return {'title': 'Bill To', 'name': self.order.quotation.client.name, 'lines': self.order.quotation.client.document_contact_lines()}

    def pdf_table_rows(self):
        return [line.document_cells() for line in self.order.quotation.lines]

    def can_validate(self):
        return self.is_status('Draft')

    def can_pay(self):
        return self.is_status('Draft', 'Unpaid', 'Validated', 'Overdue')

    def can_cancel(self):
        return self.is_status('Draft', 'Unpaid', 'Validated', 'Overdue')

    def mark_validated(self):
        self.status = 'Validated'
        self.validated_at = datetime.utcnow()

    def mark_paid(self):
        self.status = 'Paid'
        self.paid_at = datetime.utcnow()


class PurchaseOrder(Document):
    __tablename__ = 'purchase_orders'
    po_id        = db.Column(db.Integer, primary_key=True)
    reference    = db.Column(db.String(50), unique=True, nullable=False)
    supplier_id  = db.Column(db.Integer, db.ForeignKey('suppliers.supplier_id'), nullable=False)
    created_by_user_id = db.Column(db.Integer, db.ForeignKey('users.user_id'), nullable=True)
    status       = db.Column(db.String(30), default='Draft')
    total        = db.Column(db.Float, default=0.0)
    notes        = db.Column(db.Text, default='')
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    sent_at      = db.Column(db.DateTime, nullable=True)
    received_at  = db.Column(db.DateTime, nullable=True)
    lines        = db.relationship('PurchaseOrderLine', backref='purchase_order', lazy=True, cascade='all, delete-orphan')
    supplier_invoice = db.relationship('SupplierInvoice', backref='purchase_order', uselist=False, lazy=True)
    created_by   = db.relationship('User', foreign_keys=[created_by_user_id])

    def calc_total(self):
        self.total = sum(l.subtotal for l in self.lines)

    pdf_issued_label = 'Created'

    def pdf_left_block(self):
        return {'title': 'Supplier', 'name': self.supplier.name, 'lines': self.supplier.document_contact_lines()}

    def pdf_right_block(self):
        return {'title': 'Bill To', 'name': 'HMMS Purchases', 'lines': ['purchases@hmms.ma']}

    def pdf_table_rows(self):
        return [line.document_cells() for line in self.lines]

    def can_send(self):
        return self.is_status('Draft')

    def can_receive(self):
        return self.is_status('Confirmed')

    def can_supplier_confirm(self):
        return self.is_status('Sent')

    def can_supplier_reject(self):
        return self.is_status('Sent')

    def can_generate_supplier_invoice(self):
        return self.is_status('Received') and not self.supplier_invoice

    def can_cancel(self):
        return self.is_status('Draft', 'Sent', 'Confirmed')

    def mark_sent(self):
        self.status = 'Sent'
        self.sent_at = datetime.utcnow()

    def mark_received(self):
        self.status = 'Received'
        self.received_at = datetime.utcnow()


class PurchaseOrderLine(db.Model):
    __tablename__ = 'purchase_order_lines'
    line_id      = db.Column(db.Integer, primary_key=True)
    po_id        = db.Column(db.Integer, db.ForeignKey('purchase_orders.po_id'), nullable=False)
    product_id   = db.Column(db.Integer, db.ForeignKey('products.product_id'), nullable=False)
    quantity     = db.Column(db.Integer, default=1)
    unit_price   = db.Column(db.Float, default=0.0)
    discount     = db.Column(db.Float, default=0.0)
    tax_rate     = db.Column(db.Float, default=0.0)
    subtotal     = db.Column(db.Float, default=0.0)
    product      = db.relationship('Product')

    def calc_subtotal(self):
        gross = self.quantity * self.unit_price
        self.subtotal = max(0, gross - (self.discount or 0))

    def document_cells(self):
        return [self.product.name, str(self.quantity), money_fmt(self.unit_price), money_fmt(self.subtotal)]


class SupplierInvoice(Document):
    __tablename__ = 'supplier_invoices'
    sinv_id    = db.Column(db.Integer, primary_key=True)
    reference  = db.Column(db.String(50), unique=True, nullable=False)
    po_id      = db.Column(db.Integer, db.ForeignKey('purchase_orders.po_id'), nullable=False)
    status     = db.Column(db.String(30), default='Unpaid')
    total      = db.Column(db.Float, default=0.0)
    due_date   = db.Column(db.DateTime, nullable=True)
    supplier_reference = db.Column(db.String(100), default='')
    validated_at = db.Column(db.DateTime, nullable=True)
    paid_at   = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    payments   = db.relationship('Payment', backref='supplier_invoice', lazy=True, foreign_keys='Payment.supplier_invoice_id')

    def pdf_due_value(self):
        return self.due_date.strftime('%B %d, %Y') if self.due_date else None

    def pdf_left_block(self):
        return {'title': 'Supplier', 'name': self.purchase_order.supplier.name, 'lines': self.purchase_order.supplier.document_contact_lines()}

    def pdf_right_block(self):
        return {'title': 'Bill To', 'name': 'HMMS Purchases', 'lines': ['purchases@hmms.ma']}

    def pdf_table_rows(self):
        return [line.document_cells() for line in self.purchase_order.lines]

    def can_validate(self):
        return self.is_status('Unpaid')

    def can_pay(self):
        return self.is_status('Unpaid', 'Validated', 'Overdue')

    def can_cancel(self):
        return self.is_status('Unpaid', 'Validated', 'Overdue')

    def mark_validated(self):
        self.status = 'Validated'
        self.validated_at = datetime.utcnow()

    def mark_paid(self):
        self.status = 'Paid'
        self.paid_at = datetime.utcnow()


class PromoCode(BaseModel):
    __tablename__ = 'promo_codes'
    promo_id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(50), unique=True, nullable=False)
    discount_percent = db.Column(db.Float, default=0.0)
    expiry_date = db.Column(db.DateTime, nullable=True)
    status = db.Column(db.String(20), default='Active')
    usage_limit = db.Column(db.Integer, default=1)
    usage_count = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def is_valid(self):
        if self.status != 'Active':
            return False
        if self.expiry_date and datetime.utcnow() > self.expiry_date:
            return False
        return self.usage_count < (self.usage_limit or 0)

    def apply(self, amount):
        if not self.is_valid():
            return 0.0
        return amount * (self.discount_percent or 0) / 100

    def deactivate(self):
        self.status = 'Inactive'

    def activate(self):
        self.status = 'Active'


class Payment(BaseModel):
    __tablename__ = 'payments'
    payment_id = db.Column(db.Integer, primary_key=True)
    reference = db.Column(db.String(50), unique=True, nullable=False)
    amount = db.Column(db.Float, nullable=False, default=0.0)
    date = db.Column(db.DateTime, default=datetime.utcnow)
    method = db.Column(db.String(30), default='cash')
    status = db.Column(db.String(20), default='Pending')
    client_id = db.Column(db.Integer, db.ForeignKey('clients.client_id'), nullable=True)
    supplier_id = db.Column(db.Integer, db.ForeignKey('suppliers.supplier_id'), nullable=True)
    invoice_id = db.Column(db.Integer, db.ForeignKey('invoices.invoice_id'), nullable=True)
    supplier_invoice_id = db.Column(db.Integer, db.ForeignKey('supplier_invoices.sinv_id'), nullable=True)
    client_return_id = db.Column(db.Integer, db.ForeignKey('client_returns.return_id'), nullable=True)
    notes = db.Column(db.Text, default='')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def mark_completed(self):
        self.status = 'Completed'

    def mark_refunded(self):
        self.status = 'Refunded'


class StockMovement(BaseModel):
    __tablename__ = 'stock_movements'
    movement_id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.product_id'), nullable=False)
    movement_type = db.Column(db.String(20), nullable=False)
    quantity = db.Column(db.Integer, nullable=False, default=0)
    reference = db.Column(db.String(50), default='')
    notes = db.Column(db.Text, default='')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def movement_label(self):
        return self.movement_type.replace('_', ' ').title()


class Notification(BaseModel):
    __tablename__ = 'notifications'
    notification_id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.user_id'), nullable=False)
    message = db.Column(db.String(255), nullable=False)
    notification_type = db.Column(db.String(30), default='system')
    status = db.Column(db.String(20), default='Unread')
    link = db.Column(db.String(255), default='')
    read_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def mark_read(self):
        self.status = 'Read'
        self.read_at = datetime.utcnow()


class MonthlyTarget(BaseModel):
    __tablename__ = 'monthly_targets'
    target_id = db.Column(db.Integer, primary_key=True)
    year = db.Column(db.Integer, nullable=False)
    month = db.Column(db.Integer, nullable=False)
    amount = db.Column(db.Float, nullable=False, default=0.0)
    notes = db.Column(db.String(255), default='')
    created_by_user_id = db.Column(db.Integer, db.ForeignKey('users.user_id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    created_by = db.relationship('User')


class ActivityLog(db.Model):
    __tablename__ = 'activity_logs'
    log_id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.user_id'), nullable=True)
    action = db.Column(db.String(100), nullable=False)
    entity_type = db.Column(db.String(50), default='system')
    entity_reference = db.Column(db.String(100), default='')
    details = db.Column(db.Text, default='')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User')


class ClientReturn(Return):
    __tablename__ = 'client_returns'
    return_id = db.Column(db.Integer, primary_key=True)
    reference = db.Column(db.String(50), unique=True, nullable=False)
    client_id = db.Column(db.Integer, db.ForeignKey('clients.client_id'), nullable=False)
    order_id = db.Column(db.Integer, db.ForeignKey('orders.order_id'), nullable=False)
    status = db.Column(db.String(30), default='Draft')
    total_amount = db.Column(db.Float, default=0.0)
    reason = db.Column(db.Text, default='')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    order = db.relationship('Order')
    lines = db.relationship('ReturnLine', backref='client_return', lazy=True, cascade='all, delete-orphan', foreign_keys='ReturnLine.client_return_id')
    payments = db.relationship('Payment', backref='client_return', lazy=True, foreign_keys='Payment.client_return_id')

    pdf_issued_label = 'Created'

    def pdf_left_block(self):
        return {'title': 'Client', 'name': self.client.name, 'lines': self.client.document_contact_lines()}

    def pdf_right_block(self):
        return {'title': 'Original Order', 'name': self.order.reference, 'lines': [self.reason or 'No general reason provided']}

    def pdf_table_headers(self):
        return ['Product', 'Qty', 'Reason', 'Subtotal']

    def pdf_table_rows(self):
        return [line.return_document_cells() for line in self.lines]

    def can_refund(self):
        return self.is_status('StockUpdated')


class SupplierReturn(Return):
    __tablename__ = 'supplier_returns'
    return_id = db.Column(db.Integer, primary_key=True)
    reference = db.Column(db.String(50), unique=True, nullable=False)
    supplier_id = db.Column(db.Integer, db.ForeignKey('suppliers.supplier_id'), nullable=False)
    purchase_order_id = db.Column(db.Integer, db.ForeignKey('purchase_orders.po_id'), nullable=False)
    status = db.Column(db.String(30), default='Draft')
    total_amount = db.Column(db.Float, default=0.0)
    reason = db.Column(db.Text, default='')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    purchase_order = db.relationship('PurchaseOrder')
    lines = db.relationship('ReturnLine', backref='supplier_return', lazy=True, cascade='all, delete-orphan', foreign_keys='ReturnLine.supplier_return_id')

    pdf_issued_label = 'Created'

    def pdf_left_block(self):
        return {'title': 'Supplier', 'name': self.supplier.name, 'lines': self.supplier.document_contact_lines()}

    def pdf_right_block(self):
        return {'title': 'Purchase Order', 'name': self.purchase_order.reference, 'lines': [self.reason or 'No general reason provided']}

    def pdf_table_headers(self):
        return ['Product', 'Qty', 'Reason', 'Subtotal']

    def pdf_table_rows(self):
        return [line.return_document_cells() for line in self.lines]

    def can_credit(self):
        return self.is_status('StockUpdated')


class ReturnLine(db.Model):
    __tablename__ = 'return_lines'
    line_id = db.Column(db.Integer, primary_key=True)
    client_return_id = db.Column(db.Integer, db.ForeignKey('client_returns.return_id'), nullable=True)
    supplier_return_id = db.Column(db.Integer, db.ForeignKey('supplier_returns.return_id'), nullable=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.product_id'), nullable=False)
    quantity = db.Column(db.Integer, default=1)
    reason = db.Column(db.String(255), default='')
    unit_price = db.Column(db.Float, default=0.0)
    subtotal = db.Column(db.Float, default=0.0)
    product = db.relationship('Product')

    def calculate_subtotal(self):
        self.subtotal = self.quantity * self.unit_price

    def return_document_cells(self):
        return [self.product.name, str(self.quantity), self.reason or 'N/A', money_fmt(self.subtotal)]
