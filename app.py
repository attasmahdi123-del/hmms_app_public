from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify, make_response
from sqlalchemy import text
from models import db, User, Client, Product, Quotation, QuotationLine, Order, Invoice, Supplier, PurchaseOrder, PurchaseOrderLine, SupplierInvoice, PromoCode, Payment, StockMovement, Notification, MonthlyTarget, ActivityLog, ClientReturn, SupplierReturn, ReturnLine
from datetime import datetime, timedelta
from functools import wraps
from collections import defaultdict
import os
import tempfile
import subprocess

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///hmms.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.secret_key = 'hmms_super_secret_2024'

db.init_app(app)

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_id' not in session:
            flash('Please log in first.', 'warning')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated


def role_required(*roles):
    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            if 'user_id' not in session:
                flash('Please log in first.', 'warning')
                return redirect(url_for('login'))
            if session.get('user_role') not in roles:
                flash('You do not have permission to access this page.', 'danger')
                return redirect(url_for('dashboard'))
            return f(*args, **kwargs)
        return decorated
    return decorator


def generate_reference(prefix):
    return f'{prefix}-{datetime.utcnow().strftime("%Y%m%d%H%M%S%f")}'


def create_notification_for_roles(roles, message, notification_type='system', link='', dedupe=False):
    recipients = User.query.filter(User.role.in_(roles), User.is_active == True).all()
    for recipient in recipients:
        if dedupe and Notification.query.filter_by(
            user_id=recipient.user_id,
            message=message,
            link=link,
            status='Unread',
        ).first():
            continue
        db.session.add(Notification(
            user_id=recipient.user_id,
            message=message,
            notification_type=notification_type,
            status='Unread',
            link=link,
        ))


def create_notification_for_user(user_id, message, notification_type='system', link='', dedupe=False):
    recipient = User.query.get(user_id) if user_id else None
    if not recipient or not recipient.is_active:
        return
    if dedupe and Notification.query.filter_by(
        user_id=recipient.user_id,
        message=message,
        link=link,
        status='Unread',
    ).first():
        return
    db.session.add(Notification(
        user_id=recipient.user_id,
        message=message,
        notification_type=notification_type,
        status='Unread',
        link=link,
    ))


def record_stock_movement(product, movement_type, quantity, reference, notes=''):
    if not product or not quantity:
        return
    db.session.add(StockMovement(
        product_id=product.product_id,
        movement_type=movement_type,
        quantity=quantity,
        reference=reference,
        notes=notes,
    ))
    if product.is_low_stock():
        create_notification_for_roles(
            ['Admin', 'SalesAgent'],
            f'Low stock alert for {product.name} ({product.stock} left).',
            'stock',
            url_for('products'),
        )
    elif product.is_over_stock():
        create_notification_for_roles(
            ['Admin'],
            f'Overstock alert for {product.name} ({product.stock} units).',
            'stock',
            url_for('products'),
        )


def create_payment(amount, method, status='Completed', client=None, supplier=None, invoice=None, supplier_invoice=None, client_return=None, notes='', reference=None):
    payment = Payment(
        reference=reference or generate_reference('PAY'),
        amount=amount,
        method=method,
        status=status,
        client_id=client.client_id if client else None,
        supplier_id=supplier.supplier_id if supplier else None,
        invoice_id=invoice.invoice_id if invoice else None,
        supplier_invoice_id=supplier_invoice.sinv_id if supplier_invoice else None,
        client_return_id=client_return.return_id if client_return else None,
        notes=notes,
    )
    db.session.add(payment)
    return payment


def refresh_promo_status(promo):
    if not promo:
        return
    if promo.status == 'Inactive':
        return
    if promo.expiry_date and datetime.utcnow() > promo.expiry_date:
        promo.status = 'Expired'
    elif promo.usage_limit and promo.usage_count >= promo.usage_limit:
        promo.status = 'Used'
    else:
        promo.status = 'Active'


def log_activity(action, entity_type='system', entity_reference='', details=''):
    db.session.add(ActivityLog(
        user_id=session.get('user_id'),
        action=action,
        entity_type=entity_type,
        entity_reference=entity_reference,
        details=details,
    ))


def get_current_month_target():
    now = datetime.utcnow()
    return MonthlyTarget.query.filter_by(year=now.year, month=now.month).order_by(MonthlyTarget.created_at.desc()).first()


def pdf_escape(value):
    text_value = str(value or '')
    return text_value.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')


def build_simple_pdf(title, lines):
    pages = []
    current_page = [f"BT /F1 18 Tf 50 800 Td ({pdf_escape(title)}) Tj ET"]
    y = 774
    for raw_line in lines:
        line = str(raw_line or '')
        chunks = [line[i:i + 95] for i in range(0, len(line), 95)] or ['']
        for chunk in chunks:
            if y < 60:
                pages.append('\n'.join(current_page))
                current_page = []
                y = 800
            current_page.append(f"BT /F1 11 Tf 50 {y} Td ({pdf_escape(chunk)}) Tj ET")
            y -= 16
    if current_page:
        pages.append('\n'.join(current_page))

    total_pages = max(1, len(pages))
    font_obj_num = 3 + total_pages * 2
    kids = [f"{3 + index * 2} 0 R" for index in range(total_pages)]

    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {total_pages} >>",
    ]

    for index in range(total_pages):
        page_stream = pages[index] if index < len(pages) else ''
        page_obj_num = 3 + index * 2
        content_obj_num = page_obj_num + 1
        content_bytes = page_stream.encode('latin-1', errors='replace')
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 {font_obj_num} 0 R >> >> /Contents {content_obj_num} 0 R >>")
        objects.append(f"<< /Length {len(content_bytes)} >>\nstream\n{page_stream}\nendstream")

    objects.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    pdf_parts = ["%PDF-1.4\n"]
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(sum(len(part.encode('latin-1', errors='replace')) for part in pdf_parts))
        pdf_parts.append(f"{index} 0 obj\n{obj}\nendobj\n")
    xref_offset = sum(len(part.encode('latin-1', errors='replace')) for part in pdf_parts)
    pdf_parts.append(f"xref\n0 {len(objects) + 1}\n")
    pdf_parts.append("0000000000 65535 f \n")
    for offset in offsets[1:]:
        pdf_parts.append(f"{offset:010d} 00000 n \n")
    pdf_parts.append(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF")
    return ''.join(pdf_parts).encode('latin-1', errors='replace')


def pdf_response(filename, title, lines):
    response = make_response(build_simple_pdf(title, lines))
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'attachment; filename="{filename}.pdf"'
    return response


def find_browser_binary():
    candidates = [
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
    ]
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return None


def html_pdf_response(filename, template_name, fallback_title, fallback_lines=None, **context):
    browser = find_browser_binary()
    if not browser:
        return pdf_response(filename, fallback_title, fallback_lines or [fallback_title])

    html = render_template(template_name, **context)
    with tempfile.TemporaryDirectory() as tmpdir:
        html_path = os.path.join(tmpdir, f'{filename}.html')
        pdf_path = os.path.join(tmpdir, f'{filename}.pdf')
        with open(html_path, 'w', encoding='utf-8') as html_file:
            html_file.write(html)
        result = subprocess.run(
            [
                browser,
                '--headless=new',
                '--disable-gpu',
                '--print-to-pdf-no-header',
                f'--print-to-pdf={pdf_path}',
                html_path,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode != 0 or not os.path.exists(pdf_path):
            return pdf_response(filename, fallback_title, fallback_lines or [fallback_title])
        with open(pdf_path, 'rb') as pdf_file:
            pdf_bytes = pdf_file.read()
    response = make_response(pdf_bytes)
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'attachment; filename="{filename}.pdf"'
    return response


def document_pdf_response(document):
    left_block = document.pdf_left_block()
    right_block = document.pdf_right_block()
    return html_pdf_response(
        document.pdf_reference(),
        'pdf_document.html',
        document.pdf_fallback_title(),
        fallback_lines=document.pdf_fallback_lines(),
        reference=document.pdf_reference(),
        status=document.pdf_status(),
        issued_label=getattr(document, 'pdf_issued_label', 'Issued'),
        issued_value=document.pdf_issued_value(),
        due_value=document.pdf_due_value(),
        left_title=left_block.get('title', 'From'),
        left_name=left_block.get('name', ''),
        left_lines=left_block.get('lines', []),
        right_title=right_block.get('title', 'To'),
        right_name=right_block.get('name', ''),
        right_lines=right_block.get('lines', []),
        table_headers=document.pdf_table_headers(),
        table_rows=document.pdf_table_rows(),
        summary_rows=document.pdf_summary_rows(),
    )


def sync_system_states():
    now = datetime.utcnow()
    changed = False

    for quotation in Quotation.query.filter(
        Quotation.status == 'Sent',
        Quotation.expiry_date.isnot(None)
    ).all():
        if quotation.expiry_date and quotation.expiry_date < now:
            quotation.status = 'Expired'
            changed = True
            create_notification_for_user(
                quotation.created_by_user_id,
                f'Quotation {quotation.reference} expired without response.',
                'quotation',
                url_for('quotation_detail', qid=quotation.quotation_id),
                dedupe=True,
            )

    for invoice in Invoice.query.filter(Invoice.due_date.isnot(None)).all():
        if invoice.status not in ['Paid', 'Cancelled', 'Overdue'] and invoice.due_date and invoice.due_date < now:
            invoice.status = 'Overdue'
            changed = True
            create_notification_for_roles(
                ['Accountant'],
                f'Client invoice {invoice.reference} is overdue.',
                'invoice',
                url_for('invoice_detail', iid=invoice.invoice_id),
                dedupe=True,
            )

    for supplier_invoice in SupplierInvoice.query.filter(SupplierInvoice.due_date.isnot(None)).all():
        if supplier_invoice.status not in ['Paid', 'Cancelled', 'Overdue'] and supplier_invoice.due_date and supplier_invoice.due_date < now:
            supplier_invoice.status = 'Overdue'
            changed = True
            create_notification_for_roles(
                ['Accountant'],
                f'Supplier invoice {supplier_invoice.reference} is overdue.',
                'invoice',
                url_for('supplier_invoice_detail', siid=supplier_invoice.sinv_id),
                dedupe=True,
            )

    if changed:
        db.session.commit()


def get_order_product_qty(order, product_id):
    if not order or not order.quotation:
        return 0
    return sum(line.quantity for line in order.quotation.lines if line.product_id == product_id)


def get_purchase_product_qty(purchase_order, product_id):
    if not purchase_order:
        return 0
    return sum(line.quantity for line in purchase_order.lines if line.product_id == product_id)


@app.context_processor
def inject_layout_context():
    unread_notifications = 0
    recent_notifications = []
    if 'user_id' in session:
        unread_notifications = Notification.query.filter_by(user_id=session['user_id'], status='Unread').count()
        recent_notifications = Notification.query.filter_by(user_id=session['user_id']).order_by(Notification.created_at.desc()).limit(5).all()
    return {
        'unread_notifications': unread_notifications,
        'recent_notifications': recent_notifications,
    }


def ensure_schema():
    columns_to_add = {
        'users': [
            ('failed_attempts', 'INTEGER DEFAULT 0'),
            ('is_blocked', 'BOOLEAN DEFAULT 0'),
            ('is_active', 'BOOLEAN DEFAULT 1'),
            ('last_login_at', 'DATETIME'),
        ],
        'clients': [('archived', 'BOOLEAN DEFAULT 0')],
        'suppliers': [('archived', 'BOOLEAN DEFAULT 0')],
        'products': [
            ('cost', 'FLOAT DEFAULT 0'),
            ('stock_minimum', 'INTEGER DEFAULT 0'),
            ('stock_maximum', 'INTEGER DEFAULT 0'),
            ('tax_rate', 'FLOAT DEFAULT 20'),
            ('archived', 'BOOLEAN DEFAULT 0'),
        ],
        'quotations': [
            ('created_by_user_id', 'INTEGER'),
            ('promo_code', 'VARCHAR(50) DEFAULT ""'),
            ('discount_amount', 'FLOAT DEFAULT 0'),
            ('tax_amount', 'FLOAT DEFAULT 0'),
            ('sent_at', 'DATETIME'),
            ('expiry_date', 'DATETIME'),
        ],
        'quotation_lines': [
            ('discount', 'FLOAT DEFAULT 0'),
            ('tax_rate', 'FLOAT DEFAULT 0'),
        ],
        'orders': [('approved_at', 'DATETIME')],
        'invoices': [('validated_at', 'DATETIME'), ('paid_at', 'DATETIME')],
        'purchase_orders': [('created_by_user_id', 'INTEGER'), ('sent_at', 'DATETIME'), ('received_at', 'DATETIME')],
        'purchase_order_lines': [('discount', 'FLOAT DEFAULT 0'), ('tax_rate', 'FLOAT DEFAULT 0')],
        'supplier_invoices': [
            ('supplier_reference', 'VARCHAR(100) DEFAULT ""'),
            ('validated_at', 'DATETIME'),
            ('paid_at', 'DATETIME'),
        ],
    }

    for table_name, columns in columns_to_add.items():
        existing = {row[1] for row in db.session.execute(text(f'PRAGMA table_info({table_name})')).fetchall()}
        for column_name, column_sql in columns:
            if column_name not in existing:
                db.session.execute(text(f'ALTER TABLE {table_name} ADD COLUMN {column_name} {column_sql}'))
    db.session.commit()

@app.route('/', methods=['GET', 'POST'])
def login():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    if request.method == 'POST':
        email    = request.form.get('email', '').strip()
        password = request.form.get('password', '').strip()
        user = User.query.filter_by(email=email).first()
        if user and not user.can_login():
            flash('Your account is blocked after 3 failed attempts.', 'danger')
            return render_template('login.html')
        if user and user.check_password(password):
            user.failed_attempts = 0
            user.last_login_at = datetime.utcnow()
            session['user_id']   = user.user_id
            session['user_name'] = user.name
            session['user_role'] = user.role
            db.session.commit()
            flash(f'Welcome back, {user.name}!', 'success')
            return redirect(url_for('dashboard'))
        if user:
            user.failed_attempts = (user.failed_attempts or 0) + 1
            if user.failed_attempts >= 3:
                user.block()
            db.session.commit()
        flash('Invalid email or password.', 'danger')
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


@app.route('/monthly_targets', methods=['GET', 'POST'])
@login_required
@role_required('Manager', 'Admin')
def monthly_targets():
    now = datetime.utcnow()
    current_target = MonthlyTarget.query.filter_by(year=now.year, month=now.month).order_by(MonthlyTarget.created_at.desc()).first()
    targets = MonthlyTarget.query.order_by(MonthlyTarget.year.desc(), MonthlyTarget.month.desc()).all()
    if request.method == 'POST':
        amount = float(request.form.get('amount', 0) or 0)
        notes = request.form.get('notes', '').strip()
        if current_target:
            current_target.amount = amount
            current_target.notes = notes
            current_target.created_by_user_id = session.get('user_id')
        else:
            current_target = MonthlyTarget(
                year=now.year,
                month=now.month,
                amount=amount,
                notes=notes,
                created_by_user_id=session.get('user_id'),
            )
            db.session.add(current_target)
        log_activity('Set monthly target', 'target', f'{now.year}-{now.month:02d}', f'Target amount set to {amount}')
        db.session.commit()
        flash('Monthly target updated.', 'success')
        return redirect(url_for('monthly_targets'))
    return render_template('monthly_targets.html', targets=targets, current_target=current_target, today=now)


@app.route('/vat_report')
@login_required
@role_required('Accountant', 'Admin', 'Manager')
def vat_report():
    month_value = request.args.get('month', datetime.utcnow().strftime('%Y-%m'))
    client_output = 0
    supplier_input = 0
    invoice_rows = []
    supplier_invoice_rows = []
    for invoice in Invoice.query.order_by(Invoice.created_at.desc()).all():
        if invoice.created_at.strftime('%Y-%m') != month_value:
            continue
        quotation = invoice.order.quotation if invoice.order else None
        tax_amount = quotation.tax_amount if quotation else 0
        client_output += tax_amount or 0
        invoice_rows.append({
            'reference': invoice.reference,
            'date': invoice.created_at,
            'partner': quotation.client.name if quotation else 'Client',
            'tax_amount': tax_amount or 0,
            'total': invoice.total or 0,
        })
    for supplier_invoice in SupplierInvoice.query.order_by(SupplierInvoice.created_at.desc()).all():
        if supplier_invoice.created_at.strftime('%Y-%m') != month_value:
            continue
        purchase_order = supplier_invoice.purchase_order
        tax_amount = 0
        if purchase_order:
            for line in purchase_order.lines:
                tax_amount += (line.subtotal or 0) * ((line.tax_rate or 0) / 100)
        supplier_input += tax_amount
        supplier_invoice_rows.append({
            'reference': supplier_invoice.reference,
            'date': supplier_invoice.created_at,
            'partner': purchase_order.supplier.name if purchase_order else 'Supplier',
            'tax_amount': tax_amount,
            'total': supplier_invoice.total or 0,
        })
    summary = {
        'month': month_value,
        'output_vat': client_output,
        'input_vat': supplier_input,
        'net_vat': client_output - supplier_input,
    }
    return render_template('vat_report.html', summary=summary, invoice_rows=invoice_rows, supplier_invoice_rows=supplier_invoice_rows)


@app.route('/stock_movements/adjust', methods=['GET', 'POST'])
@login_required
@role_required('Admin')
def stock_adjustment():
    products = Product.query.order_by(Product.name).all()
    if request.method == 'POST':
        product = Product.query.get_or_404(int(request.form['product_id']))
        quantity = int(request.form.get('quantity', 0) or 0)
        reason = request.form.get('reason', '').strip()
        product.update_stock(quantity)
        record_stock_movement(product, 'ADJUSTMENT', abs(quantity), generate_reference('ADJ'), reason or 'Manual stock adjustment')
        log_activity('Manual stock adjustment', 'stock', product.name, f'Quantity delta {quantity}. Reason: {reason}')
        db.session.commit()
        flash('Manual stock adjustment saved.', 'success')
        return redirect(url_for('stock_movements'))
    return render_template('stock_adjustment.html', products=products)


@app.route('/activity_logs')
@login_required
@role_required('Admin')
def activity_logs():
    selected_entity = request.args.get('entity', '').strip()
    logs_query = ActivityLog.query.outerjoin(User)
    if selected_entity:
        logs_query = logs_query.filter(ActivityLog.entity_type == selected_entity)
    logs = logs_query.order_by(ActivityLog.created_at.desc()).limit(200).all()
    return render_template('activity_logs.html', logs=logs, selected_entity=selected_entity)


@app.route('/users')
@login_required
@role_required('Admin')
def users():
    search = request.args.get('q', '').strip()
    role = request.args.get('role', '').strip()
    query = User.query
    if search:
        like = f'%{search}%'
        query = query.filter(
            User.name.ilike(like) |
            User.email.ilike(like)
        )
    if role:
        query = query.filter_by(role=role)
    all_users = query.order_by(User.name).all()
    return render_template('users.html', users=all_users, search=search, selected_role=role)


@app.route('/users/new', methods=['GET', 'POST'])
@login_required
@role_required('Admin')
def user_new():
    if request.method == 'POST':
        email = request.form['email'].strip()
        if User.query.filter_by(email=email).first():
            flash('A user with this email already exists.', 'danger')
            return render_template('user_form.html', user=None)
        user = User(
            name=request.form['name'].strip(),
            email=email,
            role=request.form['role'],
            is_active=bool(request.form.get('is_active')),
            avatar='',
        )
        user.set_password(request.form.get('password', '').strip() or '1234')
        db.session.add(user)
        log_activity('Created user', 'user', user.email, f'Role {user.role}')
        db.session.commit()
        flash(f'User "{user.name}" created.', 'success')
        return redirect(url_for('users'))
    return render_template('user_form.html', user=None)


@app.route('/users/<int:uid>/edit', methods=['GET', 'POST'])
@login_required
@role_required('Admin')
def user_edit(uid):
    user = User.query.get_or_404(uid)
    if request.method == 'POST':
        email = request.form['email'].strip()
        existing = User.query.filter(User.email == email, User.user_id != user.user_id).first()
        if existing:
            flash('Another user already uses this email.', 'danger')
            return render_template('user_form.html', user=user)
        user.name = request.form['name'].strip()
        user.email = email
        user.role = request.form['role']
        user.is_active = bool(request.form.get('is_active'))
        if request.form.get('password', '').strip():
            user.set_password(request.form['password'].strip())
        log_activity('Updated user', 'user', user.email, f'Role {user.role}')
        db.session.commit()
        flash(f'User "{user.name}" updated.', 'success')
        return redirect(url_for('users'))
    return render_template('user_form.html', user=user)


@app.route('/users/<int:uid>/toggle-block', methods=['POST'])
@login_required
@role_required('Admin')
def user_toggle_block(uid):
    user = User.query.get_or_404(uid)
    user.is_blocked = not user.is_blocked
    if not user.is_blocked:
        user.failed_attempts = 0
    log_activity('Changed user block status', 'user', user.email, f'Blocked={user.is_blocked}')
    db.session.commit()
    flash(f'User "{user.name}" {"blocked" if user.is_blocked else "unblocked"}.', 'success')
    return redirect(url_for('users'))


@app.route('/users/<int:uid>/toggle-active', methods=['POST'])
@login_required
@role_required('Admin')
def user_toggle_active(uid):
    user = User.query.get_or_404(uid)
    user.is_active = not user.is_active
    log_activity('Changed user active status', 'user', user.email, f'Active={user.is_active}')
    db.session.commit()
    flash(f'User "{user.name}" {"activated" if user.is_active else "deactivated"}.', 'success')
    return redirect(url_for('users'))


@app.route('/promo_codes')
@login_required
@role_required('Admin')
def promo_codes():
    selected_status = request.args.get('status', '').strip()
    promos = PromoCode.query.order_by(PromoCode.created_at.desc()).all()
    for promo in promos:
        refresh_promo_status(promo)
    if selected_status:
        promos = [promo for promo in promos if promo.status == selected_status]
    db.session.commit()
    return render_template('promo_codes.html', promo_codes=promos, selected_status=selected_status)


@app.route('/promo_codes/new', methods=['GET', 'POST'])
@login_required
@role_required('Admin')
def promo_code_new():
    if request.method == 'POST':
        code = request.form['code'].strip().upper()
        if PromoCode.query.filter_by(code=code).first():
            flash('Promo code must be unique.', 'danger')
            return render_template('promo_code_form.html', promo_code=None)
        expiry_raw = request.form.get('expiry_date', '').strip()
        promo = PromoCode(
            code=code,
            discount_percent=float(request.form.get('discount_percent', 0) or 0),
            expiry_date=datetime.strptime(expiry_raw, '%Y-%m-%d') if expiry_raw else None,
            usage_limit=int(request.form.get('usage_limit', 1) or 1),
            status='Active' if request.form.get('status', 'Active') != 'Inactive' else 'Inactive',
        )
        refresh_promo_status(promo)
        db.session.add(promo)
        log_activity('Created promo code', 'promo', promo.code, f'{promo.discount_percent}% off')
        db.session.commit()
        flash(f'Promo code "{promo.code}" created.', 'success')
        return redirect(url_for('promo_codes'))
    return render_template('promo_code_form.html', promo_code=None)


@app.route('/promo_codes/<int:pid>/edit', methods=['GET', 'POST'])
@login_required
@role_required('Admin')
def promo_code_edit(pid):
    promo = PromoCode.query.get_or_404(pid)
    if request.method == 'POST':
        code = request.form['code'].strip().upper()
        existing = PromoCode.query.filter(PromoCode.code == code, PromoCode.promo_id != promo.promo_id).first()
        if existing:
            flash('Another promo code already uses this code.', 'danger')
            return render_template('promo_code_form.html', promo_code=promo)
        expiry_raw = request.form.get('expiry_date', '').strip()
        promo.code = code
        promo.discount_percent = float(request.form.get('discount_percent', 0) or 0)
        promo.expiry_date = datetime.strptime(expiry_raw, '%Y-%m-%d') if expiry_raw else None
        promo.usage_limit = int(request.form.get('usage_limit', 1) or 1)
        promo.status = request.form.get('status', 'Active')
        refresh_promo_status(promo)
        log_activity('Updated promo code', 'promo', promo.code, f'Status {promo.status}')
        db.session.commit()
        flash(f'Promo code "{promo.code}" updated.', 'success')
        return redirect(url_for('promo_codes'))
    return render_template('promo_code_form.html', promo_code=promo)


@app.route('/promo_codes/<int:pid>/toggle', methods=['POST'])
@login_required
@role_required('Admin')
def promo_code_toggle(pid):
    promo = PromoCode.query.get_or_404(pid)
    promo.status = 'Inactive' if promo.status == 'Active' else 'Active'
    refresh_promo_status(promo)
    log_activity('Toggled promo code', 'promo', promo.code, f'Status {promo.status}')
    db.session.commit()
    flash(f'Promo code "{promo.code}" status updated to {promo.status}.', 'success')
    return redirect(url_for('promo_codes'))

@app.route('/dashboard')
@login_required
def dashboard():
    sync_system_states()
    current_user_role = session.get('user_role')
    current_user_id = session.get('user_id')
    paid_revenue = db.session.query(db.func.sum(Invoice.total)).filter_by(status='Paid').scalar() or 0
    paid_expenses = db.session.query(db.func.sum(SupplierInvoice.total)).filter_by(status='Paid').scalar() or 0
    stock_alerts = Product.query.filter(
        (Product.stock <= Product.stock_minimum) |
        ((Product.stock_maximum > 0) & (Product.stock >= Product.stock_maximum))
    ).count()
    stats = {
        'clients':      Client.query.count(),
        'products':     Product.query.count(),
        'quotations':   Quotation.query.count(),
        'orders':       Order.query.count(),
        'invoices':     Invoice.query.count(),
        'suppliers':    Supplier.query.count(),
        'purchase_orders': PurchaseOrder.query.count(),
        'revenue':      paid_revenue,
        'expenses':     paid_expenses,
        'profit':       paid_revenue - paid_expenses,
        'unpaid':       Invoice.query.filter_by(status='Unpaid').count(),
        'stock_alerts': stock_alerts,
        'active_clients': Client.query.filter_by(archived=False).count(),
        'draft_quotes': Quotation.query.filter_by(status='Draft').count(),
        'confirmed_quotes': Quotation.query.filter_by(status='Confirmed').count(),
    }
    recent_quotations = Quotation.query.order_by(Quotation.created_at.desc()).limit(5).all()
    recent_invoices   = Invoice.query.order_by(Invoice.created_at.desc()).limit(5).all()
    monthly_labels = []
    sales_map = defaultdict(float)
    expenses_map = defaultdict(float)
    my_sales_map = defaultdict(float)
    month_cursor = datetime.utcnow().replace(day=1)
    months = []
    for offset in range(5, -1, -1):
        cursor = month_cursor
        for _ in range(offset):
            cursor = (cursor.replace(day=1) - timedelta(days=1)).replace(day=1)
        key = cursor.strftime('%Y-%m')
        months.append((key, cursor.strftime('%b')))
    for invoice in Invoice.query.filter_by(status='Paid').all():
        key = invoice.created_at.strftime('%Y-%m')
        sales_map[key] += invoice.total or 0
        if invoice.order and invoice.order.quotation and invoice.order.quotation.created_by_user_id == current_user_id:
            my_sales_map[key] += invoice.total or 0
    for supplier_invoice in SupplierInvoice.query.filter_by(status='Paid').all():
        key = supplier_invoice.created_at.strftime('%Y-%m')
        expenses_map[key] += supplier_invoice.total or 0
    monthly_series = []
    my_monthly_series = []
    max_chart_value = 1
    my_max_chart_value = 1
    for key, label in months:
        sales = sales_map.get(key, 0)
        expenses = expenses_map.get(key, 0)
        my_sales = my_sales_map.get(key, 0)
        monthly_labels.append(label)
        monthly_series.append({'label': label, 'sales': sales, 'expenses': expenses})
        my_monthly_series.append({'label': label, 'sales': my_sales, 'expenses': 0})
        max_chart_value = max(max_chart_value, sales, expenses)
        my_max_chart_value = max(my_max_chart_value, my_sales)

    product_sales = defaultdict(lambda: {'name': '', 'amount': 0, 'qty': 0})
    for invoice in Invoice.query.filter_by(status='Paid').all():
        if not invoice.order or not invoice.order.quotation:
            continue
        for line in invoice.order.quotation.lines:
            bucket = product_sales[line.product_id]
            bucket['name'] = line.product.name
            bucket['amount'] += line.subtotal or 0
            bucket['qty'] += line.quantity or 0
    top_products = sorted(product_sales.values(), key=lambda item: item['amount'], reverse=True)[:5]
    max_product_amount = max([item['amount'] for item in top_products], default=1)
    for item in top_products:
        item['percent'] = round((item['amount'] / max_product_amount) * 100) if max_product_amount else 0

    client_sales = defaultdict(lambda: {'name': '', 'amount': 0})
    for invoice in Invoice.query.filter_by(status='Paid').all():
        if not invoice.order or not invoice.order.quotation or not invoice.order.quotation.client:
            continue
        bucket = client_sales[invoice.order.quotation.client_id]
        bucket['name'] = invoice.order.quotation.client.name
        bucket['amount'] += invoice.total or 0
    top_clients = sorted(client_sales.values(), key=lambda item: item['amount'], reverse=True)[:5]
    max_client_amount = max([item['amount'] for item in top_clients], default=1)
    for item in top_clients:
        item['percent'] = round((item['amount'] / max_client_amount) * 100) if max_client_amount else 0

    agent_sales = defaultdict(lambda: {'name': '', 'amount': 0})
    for invoice in Invoice.query.filter_by(status='Paid').all():
        quotation = invoice.order.quotation if invoice.order else None
        if not quotation or not quotation.created_by:
            continue
        bucket = agent_sales[quotation.created_by_user_id]
        bucket['name'] = quotation.created_by.name
        bucket['amount'] += invoice.total or 0
    top_agents = sorted(agent_sales.values(), key=lambda item: item['amount'], reverse=True)[:5]
    max_agent_amount = max([item['amount'] for item in top_agents], default=1)
    for item in top_agents:
        item['percent'] = round((item['amount'] / max_agent_amount) * 100) if max_agent_amount else 0

    supplier_spend = defaultdict(lambda: {'name': '', 'amount': 0})
    for supplier_invoice in SupplierInvoice.query.filter_by(status='Paid').all():
        purchase_order = supplier_invoice.purchase_order
        if not purchase_order or not purchase_order.supplier:
            continue
        bucket = supplier_spend[purchase_order.supplier_id]
        bucket['name'] = purchase_order.supplier.name
        bucket['amount'] += supplier_invoice.total or 0
    top_suppliers = sorted(supplier_spend.values(), key=lambda item: item['amount'], reverse=True)[:5]
    max_supplier_amount = max([item['amount'] for item in top_suppliers], default=1)
    for item in top_suppliers:
        item['percent'] = round((item['amount'] / max_supplier_amount) * 100) if max_supplier_amount else 0

    chart_summary = {
        'max_value': max_chart_value,
        'notifications': Notification.query.filter_by(user_id=current_user_id, status='Unread').count(),
        'returns_open': ClientReturn.query.filter(ClientReturn.status.in_(['Draft', 'StockUpdated'])).count() +
                        SupplierReturn.query.filter(SupplierReturn.status.in_(['Draft', 'StockUpdated'])).count(),
        'approvals_open': Order.query.filter_by(status='Pending Approval').count(),
    }
    quotation_count = Quotation.query.count()
    order_count = Order.query.count()
    conversion_rate = round((order_count / quotation_count) * 100, 1) if quotation_count else 0
    stock_overview = {
        'low': Product.query.filter(Product.stock <= Product.stock_minimum).count(),
        'over': Product.query.filter((Product.stock_maximum > 0) & (Product.stock >= Product.stock_maximum)).count(),
    }
    stock_overview['healthy'] = max(0, Product.query.count() - stock_overview['low'] - stock_overview['over'])
    agent_quote_volume = defaultdict(lambda: {'name': '', 'quotes': 0, 'revenue': 0})
    for quotation in Quotation.query.filter(Quotation.created_by_user_id.isnot(None)).all():
        bucket = agent_quote_volume[quotation.created_by_user_id]
        bucket['name'] = quotation.created_by.name if quotation.created_by else 'Unknown'
        bucket['quotes'] += 1
        bucket['revenue'] += quotation.total or 0
    agent_quote_volume = sorted(agent_quote_volume.values(), key=lambda item: (item['quotes'], item['revenue']), reverse=True)[:5]
    max_agent_quotes = max([item['quotes'] for item in agent_quote_volume], default=1)
    for item in agent_quote_volume:
        item['percent'] = round((item['quotes'] / max_agent_quotes) * 100) if max_agent_quotes else 0
    current_target = get_current_month_target()
    current_month_key = datetime.utcnow().strftime('%Y-%m')
    current_month_revenue = 0
    current_month_expenses = 0
    my_month_revenue = 0
    for invoice in Invoice.query.filter_by(status='Paid').all():
        if invoice.created_at.strftime('%Y-%m') == current_month_key:
            current_month_revenue += invoice.total or 0
            if invoice.order and invoice.order.quotation and invoice.order.quotation.created_by_user_id == current_user_id:
                my_month_revenue += invoice.total or 0
    for supplier_invoice in SupplierInvoice.query.filter_by(status='Paid').all():
        if supplier_invoice.created_at.strftime('%Y-%m') == current_month_key:
            current_month_expenses += supplier_invoice.total or 0
    my_active_quotations = Quotation.query.filter(
        Quotation.created_by_user_id == current_user_id,
        Quotation.status.in_(['Draft', 'Sent'])
    ).count()
    my_total_quotations = Quotation.query.filter(Quotation.created_by_user_id == current_user_id).count()
    my_total_orders = Order.query.join(Quotation).filter(Quotation.created_by_user_id == current_user_id).count()
    my_total_invoices = Invoice.query.join(Order).join(Quotation).filter(Quotation.created_by_user_id == current_user_id).count()
    my_conversion_rate = round((my_total_orders / my_total_quotations) * 100, 1) if my_total_quotations else 0
    my_clients = len({
        quotation.client_id for quotation in Quotation.query.filter_by(created_by_user_id=current_user_id).all()
    })
    if current_user_role == 'SalesAgent':
        my_notifications = Notification.query.filter_by(user_id=current_user_id).order_by(Notification.created_at.desc()).limit(5).all()
        recent_quotations = Quotation.query.filter_by(created_by_user_id=current_user_id).order_by(Quotation.created_at.desc()).limit(5).all()
        recent_invoices = Invoice.query.join(Order).join(Quotation).filter(
            Quotation.created_by_user_id == current_user_id
        ).order_by(Invoice.created_at.desc()).limit(5).all()
        role_dashboard = {
            'mode': 'sales_agent',
            'title': 'My Dashboard',
            'subtitle': 'Track your monthly revenue, active quotations, and latest notifications.',
            'target_amount': current_target.amount if current_target else 0,
            'target_progress': round((my_month_revenue / current_target.amount) * 100, 1) if current_target and current_target.amount else 0,
            'my_month_revenue': my_month_revenue,
            'my_active_quotations': my_active_quotations,
            'my_total_quotations': my_total_quotations,
            'my_total_orders': my_total_orders,
            'my_total_invoices': my_total_invoices,
            'my_clients': my_clients,
            'my_conversion_rate': my_conversion_rate,
            'my_notifications': my_notifications,
            'monthly_series': my_monthly_series,
            'chart_max_value': my_max_chart_value,
        }
    else:
        role_dashboard = {
            'mode': 'manager',
            'title': 'Manager Dashboard' if current_user_role == 'Manager' else 'Dashboard',
            'subtitle': 'A live overview of sales, purchases, approvals, and stock activity.',
            'target_amount': current_target.amount if current_target else 0,
            'target_progress': round((current_month_revenue / current_target.amount) * 100, 1) if current_target and current_target.amount else 0,
            'current_month_revenue': current_month_revenue,
            'current_month_expenses': current_month_expenses,
            'pending_approvals': chart_summary['approvals_open'],
            'conversion_rate': conversion_rate,
            'monthly_series': monthly_series,
            'chart_max_value': max_chart_value,
        }
    return render_template('dashboard.html', stats=stats,
                           recent_quotations=recent_quotations,
                           recent_invoices=recent_invoices,
                           monthly_series=monthly_series,
                           top_products=top_products,
                           top_clients=top_clients,
                           top_agents=top_agents,
                           top_suppliers=top_suppliers,
                           agent_quote_volume=agent_quote_volume,
                           chart_summary=chart_summary,
                           conversion_rate=conversion_rate,
                           stock_overview=stock_overview,
                           role_dashboard=role_dashboard,
                           current_target=current_target,
                           now=datetime.utcnow())


@app.route('/my_dashboard')
@login_required
@role_required('SalesAgent')
def my_dashboard():
    return redirect(url_for('dashboard'))


@app.route('/search')
@login_required
def global_search():
    query = request.args.get('q', '').strip()
    results = {
        'clients': [],
        'suppliers': [],
        'products': [],
        'quotations': [],
        'orders': [],
        'invoices': [],
    }
    if query:
        like = f'%{query}%'
        results['clients'] = Client.query.filter(
            Client.name.ilike(like) | Client.email.ilike(like) | Client.company.ilike(like)
        ).limit(8).all()
        results['suppliers'] = Supplier.query.filter(
            Supplier.name.ilike(like) | Supplier.email.ilike(like) | Supplier.company.ilike(like)
        ).limit(8).all()
        results['products'] = Product.query.filter(
            Product.name.ilike(like) | Product.description.ilike(like) | Product.category.ilike(like)
        ).limit(8).all()
        results['quotations'] = Quotation.query.filter(Quotation.reference.ilike(like)).limit(8).all()
        results['orders'] = Order.query.filter(Order.reference.ilike(like)).limit(8).all()
        results['invoices'] = Invoice.query.filter(Invoice.reference.ilike(like)).limit(8).all()
    return render_template('search_results.html', search=query, results=results)

# ── CLIENTS ──────────────────────────────────────────────────────
@app.route('/clients')
@login_required
def clients():
    search = request.args.get('q', '').strip()
    query  = Client.query
    if search:
        query = query.filter(
            Client.name.ilike(f'%{search}%') |
            Client.email.ilike(f'%{search}%') |
            Client.company.ilike(f'%{search}%')
        )
    all_clients = query.order_by(Client.name).all()
    return render_template('clients.html', clients=all_clients, search=search)

@app.route('/clients/new', methods=['GET', 'POST'])
@login_required
def client_new():
    if request.method == 'POST':
        c = Client(
            name    = request.form['name'].strip(),
            email   = request.form['email'].strip(),
            phone   = request.form.get('phone', '').strip(),
            company = request.form.get('company', '').strip(),
            address = request.form.get('address', '').strip(),
        )
        db.session.add(c)
        db.session.commit()
        flash(f'Client "{c.name}" created.', 'success')
        return redirect(url_for('clients'))
    return render_template('client_form.html', client=None)

@app.route('/clients/<int:cid>/edit', methods=['GET', 'POST'])
@login_required
def client_edit(cid):
    c = Client.query.get_or_404(cid)
    if request.method == 'POST':
        c.name    = request.form['name'].strip()
        c.email   = request.form['email'].strip()
        c.phone   = request.form.get('phone', '').strip()
        c.company = request.form.get('company', '').strip()
        c.address = request.form.get('address', '').strip()
        db.session.commit()
        flash(f'Client "{c.name}" updated.', 'success')
        return redirect(url_for('clients'))
    return render_template('client_form.html', client=c)

@app.route('/clients/<int:cid>/delete', methods=['POST'])
@login_required
def client_delete(cid):
    c = Client.query.get_or_404(cid)
    db.session.delete(c)
    db.session.commit()
    flash(f'Client "{c.name}" deleted.', 'info')
    return redirect(url_for('clients'))

@app.route('/clients/<int:cid>')
@login_required
def client_detail(cid):
    c = Client.query.get_or_404(cid)
    return render_template('client_detail.html', client=c)

# ── PRODUCTS ─────────────────────────────────────────────────────
@app.route('/products')
@login_required
def products():
    search   = request.args.get('q', '').strip()
    category = request.args.get('cat', '').strip()
    query    = Product.query
    if search:
        query = query.filter(
            Product.name.ilike(f'%{search}%') |
            Product.description.ilike(f'%{search}%')
        )
    if category:
        query = query.filter_by(category=category)
    all_products = query.order_by(Product.name).all()
    categories   = db.session.query(Product.category).distinct().all()
    categories   = [c[0] for c in categories if c[0]]
    return render_template('products.html', products=all_products,
                           search=search, categories=categories, selected_cat=category)

@app.route('/products/new', methods=['GET', 'POST'])
@login_required
def product_new():
    suppliers = Supplier.query.order_by(Supplier.name).all()
    if request.method == 'POST':
        p = Product(
            name        = request.form['name'].strip(),
            description = request.form.get('description', '').strip(),
            price       = float(request.form.get('price', 0)),
            cost        = float(request.form.get('cost', 0) or 0),
            stock       = int(request.form.get('stock', 0)),
            stock_minimum = int(request.form.get('stock_minimum', 0) or 0),
            stock_maximum = int(request.form.get('stock_maximum', 0) or 0),
            category    = request.form.get('category', 'General').strip(),
            tax_rate    = float(request.form.get('tax_rate', 20) or 20),
            supplier_id = request.form.get('supplier_id') or None,
        )
        db.session.add(p)
        db.session.commit()
        flash(f'Product "{p.name}" created.', 'success')
        return redirect(url_for('products'))
    return render_template('product_form.html', product=None, suppliers=suppliers)

@app.route('/products/<int:pid>/edit', methods=['GET', 'POST'])
@login_required
def product_edit(pid):
    p = Product.query.get_or_404(pid)
    suppliers = Supplier.query.order_by(Supplier.name).all()
    if request.method == 'POST':
        p.name        = request.form['name'].strip()
        p.description = request.form.get('description', '').strip()
        p.price       = float(request.form.get('price', 0))
        p.cost        = float(request.form.get('cost', 0) or 0)
        p.stock       = int(request.form.get('stock', 0))
        p.stock_minimum = int(request.form.get('stock_minimum', 0) or 0)
        p.stock_maximum = int(request.form.get('stock_maximum', 0) or 0)
        p.category    = request.form.get('category', 'General').strip()
        p.tax_rate    = float(request.form.get('tax_rate', 20) or 20)
        p.supplier_id = request.form.get('supplier_id') or None
        db.session.commit()
        flash(f'Product "{p.name}" updated.', 'success')
        return redirect(url_for('products'))
    return render_template('product_form.html', product=p, suppliers=suppliers)

@app.route('/products/<int:pid>/delete', methods=['POST'])
@login_required
def product_delete(pid):
    p = Product.query.get_or_404(pid)
    db.session.delete(p)
    db.session.commit()
    flash(f'Product "{p.name}" deleted.', 'info')
    return redirect(url_for('products'))

# ── SUPPLIERS ─────────────────────────────────────────────────────
@app.route('/suppliers')
@login_required
def suppliers():
    search = request.args.get('q', '').strip()
    query  = Supplier.query
    if search:
        query = query.filter(
            Supplier.name.ilike(f'%{search}%') |
            Supplier.email.ilike(f'%{search}%') |
            Supplier.company.ilike(f'%{search}%')
        )
    all_suppliers = query.order_by(Supplier.name).all()
    return render_template('suppliers.html', suppliers=all_suppliers, search=search)

@app.route('/suppliers/new', methods=['GET', 'POST'])
@login_required
def supplier_new():
    if request.method == 'POST':
        s = Supplier(
            name         = request.form['name'].strip(),
            email        = request.form['email'].strip(),
            phone        = request.form.get('phone', '').strip(),
            company      = request.form.get('company', '').strip(),
            address      = request.form.get('address', '').strip(),
            contact_name = request.form.get('contact_name', '').strip(),
        )
        db.session.add(s)
        db.session.commit()
        flash(f'Supplier "{s.name}" created.', 'success')
        return redirect(url_for('suppliers'))
    return render_template('supplier_form.html', supplier=None)

@app.route('/suppliers/<int:sid>/edit', methods=['GET', 'POST'])
@login_required
def supplier_edit(sid):
    s = Supplier.query.get_or_404(sid)
    if request.method == 'POST':
        s.name         = request.form['name'].strip()
        s.email        = request.form['email'].strip()
        s.phone        = request.form.get('phone', '').strip()
        s.company      = request.form.get('company', '').strip()
        s.address      = request.form.get('address', '').strip()
        s.contact_name = request.form.get('contact_name', '').strip()
        db.session.commit()
        flash(f'Supplier "{s.name}" updated.', 'success')
        return redirect(url_for('suppliers'))
    return render_template('supplier_form.html', supplier=s)

@app.route('/suppliers/<int:sid>/delete', methods=['POST'])
@login_required
def supplier_delete(sid):
    s = Supplier.query.get_or_404(sid)
    db.session.delete(s)
    db.session.commit()
    flash(f'Supplier "{s.name}" deleted.', 'info')
    return redirect(url_for('suppliers'))

@app.route('/suppliers/<int:sid>')
@login_required
def supplier_detail(sid):
    s = Supplier.query.get_or_404(sid)
    return render_template('supplier_detail.html', supplier=s)

# ── PURCHASE ORDERS ───────────────────────────────────────────────
@app.route('/purchase_orders')
@login_required
def purchase_orders():
    search = request.args.get('q', '').strip()
    status = request.args.get('status', '').strip()
    query  = PurchaseOrder.query
    if search:
        query = query.filter(PurchaseOrder.reference.ilike(f'%{search}%'))
    if status:
        query = query.filter_by(status=status)
    all_pos = query.order_by(PurchaseOrder.created_at.desc()).all()
    return render_template('purchase_orders.html', purchase_orders=all_pos,
                           search=search, selected_status=status)

@app.route('/purchase_orders/new', methods=['GET', 'POST'])
@login_required
def purchase_order_new():
    suppliers = Supplier.query.order_by(Supplier.name).all()
    products  = Product.query.order_by(Product.name).all()
    if request.method == 'POST':
        ref = f'PO-{datetime.utcnow().strftime("%Y%m%d%H%M%S")}'
        po  = PurchaseOrder(
            reference   = ref,
            supplier_id = int(request.form['supplier_id']),
            created_by_user_id = session.get('user_id'),
            notes       = request.form.get('notes', '').strip(),
            status      = 'Draft'
        )
        db.session.add(po)
        db.session.flush()
        product_ids = request.form.getlist('product_id[]')
        quantities  = request.form.getlist('quantity[]')
        prices      = request.form.getlist('unit_price[]')
        for pid, qty, price in zip(product_ids, quantities, prices):
            if pid:
                line = PurchaseOrderLine(
                    po_id      = po.po_id,
                    product_id = int(pid),
                    quantity   = int(qty),
                    unit_price = float(price),
                    subtotal   = int(qty) * float(price)
                )
                db.session.add(line)
        db.session.flush()
        po.calc_total()
        log_activity('Created purchase order', 'purchase_order', ref, f'Total {po.total}')
        db.session.commit()
        flash(f'Purchase Order {ref} created.', 'success')
        return redirect(url_for('purchase_order_detail', poid=po.po_id))
    return render_template('purchase_order_form.html', suppliers=suppliers, products=products)

@app.route('/purchase_orders/<int:poid>')
@login_required
def purchase_order_detail(poid):
    po = PurchaseOrder.query.get_or_404(poid)
    return render_template('purchase_order_detail.html', po=po)


@app.route('/purchase_orders/<int:poid>/pdf')
@login_required
def purchase_order_pdf(poid):
    po = PurchaseOrder.query.get_or_404(poid)
    return document_pdf_response(po)

@app.route('/purchase_orders/<int:poid>/confirm', methods=['POST'])
@login_required
def purchase_order_confirm(poid):
    po = PurchaseOrder.query.get_or_404(poid)
    if po.can_send():
        po.mark_sent()
        log_activity('Sent purchase order', 'purchase_order', po.reference, 'Sent to supplier')
        db.session.commit()
        flash(f'Purchase Order {po.reference} sent to supplier.', 'success')
    return redirect(url_for('purchase_order_detail', poid=poid))

@app.route('/purchase_orders/<int:poid>/receive', methods=['POST'])
@login_required
def purchase_order_receive(poid):
    po = PurchaseOrder.query.get_or_404(poid)
    if po.can_receive():
        po.mark_received()
        for line in po.lines:
            line.product.update_stock(line.quantity)
            record_stock_movement(line.product, 'IN', line.quantity, po.reference, 'Purchase order received')
        log_activity('Received purchase order', 'purchase_order', po.reference, 'Stock updated')
        db.session.commit()
        flash(f'Products received. Stock updated.', 'success')
    return redirect(url_for('purchase_order_detail', poid=poid))


@app.route('/purchase_orders/<int:poid>/supplier_confirm', methods=['POST'])
@login_required
def purchase_order_supplier_confirm(poid):
    po = PurchaseOrder.query.get_or_404(poid)
    if po.can_supplier_confirm():
        po.status = 'Confirmed'
        create_notification_for_user(
            po.created_by_user_id,
            f'Purchase order {po.reference} was confirmed by the supplier.',
            'order',
            url_for('purchase_order_detail', poid=po.po_id),
            dedupe=True,
        )
        log_activity('Supplier confirmed purchase order', 'purchase_order', po.reference, 'Supplier confirmation received')
        db.session.commit()
        flash(f'Purchase Order {po.reference} confirmed by supplier.', 'success')
    return redirect(url_for('purchase_order_detail', poid=poid))


@app.route('/purchase_orders/<int:poid>/supplier_reject', methods=['POST'])
@login_required
def purchase_order_supplier_reject(poid):
    po = PurchaseOrder.query.get_or_404(poid)
    if po.can_supplier_reject():
        po.status = 'Cancelled'
        create_notification_for_user(
            po.created_by_user_id,
            f'Purchase order {po.reference} was refused by the supplier.',
            'order',
            url_for('purchase_order_detail', poid=po.po_id),
            dedupe=True,
        )
        log_activity('Supplier rejected purchase order', 'purchase_order', po.reference, 'Supplier refusal recorded')
        db.session.commit()
        flash(f'Purchase Order {po.reference} refused by supplier.', 'info')
    return redirect(url_for('purchase_order_detail', poid=poid))

@app.route('/purchase_orders/<int:poid>/invoice', methods=['POST'])
@login_required
def purchase_order_to_invoice(poid):
    po = PurchaseOrder.query.get_or_404(poid)
    if po.can_generate_supplier_invoice():
        ref  = f'SINV-{datetime.utcnow().strftime("%Y%m%d%H%M%S")}'
        sinv = SupplierInvoice(
            reference = ref,
            po_id     = po.po_id,
            total     = po.total,
            status    = 'Unpaid',
            due_date  = datetime.utcnow() + timedelta(days=30)
        )
        db.session.add(sinv)
        db.session.flush()
        create_notification_for_roles(
            ['Accountant'],
            f'New supplier invoice {ref} is ready to process.',
            'invoice',
            url_for('supplier_invoice_detail', siid=sinv.sinv_id),
        )
        log_activity('Generated supplier invoice', 'supplier_invoice', ref, f'From purchase order {po.reference}')
        db.session.commit()
        flash(f'Supplier Invoice {ref} generated.', 'success')
        return redirect(url_for('supplier_invoice_detail', siid=sinv.sinv_id))
    flash('Cannot generate invoice.', 'warning')
    return redirect(url_for('purchase_order_detail', poid=poid))

@app.route('/purchase_orders/<int:poid>/cancel', methods=['POST'])
@login_required
def purchase_order_cancel(poid):
    po = PurchaseOrder.query.get_or_404(poid)
    if po.can_cancel():
        po.status = 'Cancelled'
        db.session.commit()
        flash('Purchase Order cancelled.', 'info')
    else:
        flash('Purchase Order can no longer be cancelled.', 'warning')
    return redirect(url_for('purchase_order_detail', poid=poid))

# ── SUPPLIER INVOICES ─────────────────────────────────────────────
@app.route('/supplier_invoices')
@login_required
def supplier_invoices():
    sync_system_states()
    search = request.args.get('q', '').strip()
    status = request.args.get('status', '').strip()
    query  = SupplierInvoice.query
    if search:
        query = query.filter(SupplierInvoice.reference.ilike(f'%{search}%'))
    if status:
        query = query.filter_by(status=status)
    all_sinvs = query.order_by(SupplierInvoice.created_at.desc()).all()
    return render_template('supplier_invoices.html', invoices=all_sinvs,
                           search=search, selected_status=status)

@app.route('/supplier_invoices/<int:siid>')
@login_required
def supplier_invoice_detail(siid):
    sync_system_states()
    sinv = SupplierInvoice.query.get_or_404(siid)
    return render_template('supplier_invoice_detail.html', invoice=sinv)


@app.route('/supplier_invoices/<int:siid>/pdf')
@login_required
def supplier_invoice_pdf(siid):
    invoice = SupplierInvoice.query.get_or_404(siid)
    return document_pdf_response(invoice)

@app.route('/supplier_invoices/<int:siid>/pay', methods=['POST'])
@login_required
def supplier_invoice_pay(siid):
    sinv = SupplierInvoice.query.get_or_404(siid)
    if sinv.can_pay():
        sinv.mark_paid()
        create_payment(
            amount=sinv.total,
            method=request.form.get('method', 'bank_transfer'),
            supplier=sinv.purchase_order.supplier,
            supplier_invoice=sinv,
            notes=f'Payment for supplier invoice {sinv.reference}',
        )
        log_activity('Recorded supplier payment', 'supplier_invoice', sinv.reference, f'Amount {sinv.total}')
        db.session.commit()
        flash(f'Supplier Invoice {sinv.reference} marked as Paid.', 'success')
    return redirect(url_for('supplier_invoice_detail', siid=siid))


@app.route('/supplier_invoices/<int:siid>/validate', methods=['POST'])
@login_required
@role_required('Accountant', 'Admin')
def supplier_invoice_validate(siid):
    sinv = SupplierInvoice.query.get_or_404(siid)
    if sinv.can_validate():
        sinv.mark_validated()
        log_activity('Validated supplier invoice', 'supplier_invoice', sinv.reference, f'Supplier invoice {sinv.reference} validated')
        db.session.commit()
        flash(f'Supplier invoice {sinv.reference} validated.', 'success')
    return redirect(url_for('supplier_invoice_detail', siid=siid))

@app.route('/supplier_invoices/<int:siid>/cancel', methods=['POST'])
@login_required
def supplier_invoice_cancel(siid):
    sinv = SupplierInvoice.query.get_or_404(siid)
    if sinv.can_cancel():
        sinv.status = 'Cancelled'
        db.session.commit()
        flash(f'Supplier Invoice {sinv.reference} cancelled.', 'info')
    else:
        flash('Supplier invoice can no longer be cancelled.', 'warning')
    return redirect(url_for('supplier_invoice_detail', siid=siid))

# ── QUOTATIONS ────────────────────────────────────────────────────
@app.route('/quotations')
@login_required
def quotations():
    search = request.args.get('q', '').strip()
    status = request.args.get('status', '').strip()
    query  = Quotation.query
    if search:
        query = query.join(Client).filter(
            Quotation.reference.ilike(f'%{search}%') |
            Client.name.ilike(f'%{search}%')
        )
    if status:
        query = query.filter_by(status=status)
    all_quotations = query.order_by(Quotation.created_at.desc()).all()
    return render_template('quotations.html', quotations=all_quotations,
                           search=search, selected_status=status)

@app.route('/quotations/new', methods=['GET', 'POST'])
@login_required
def quotation_new():
    clients  = Client.query.order_by(Client.name).all()
    products = Product.query.order_by(Product.name).all()
    promo_codes = PromoCode.query.order_by(PromoCode.code).all()
    for promo in promo_codes:
        refresh_promo_status(promo)
    db.session.commit()
    if request.method == 'POST':
        selected_promo_code = request.form.get('promo_code', '').strip().upper()
        ref = f'QT-{datetime.utcnow().strftime("%Y%m%d%H%M%S")}'
        q   = Quotation(
            reference = ref,
            client_id = int(request.form['client_id']),
            created_by_user_id = session.get('user_id'),
            notes     = request.form.get('notes', '').strip(),
            status    = 'Draft',
            promo_code = selected_promo_code,
            expiry_date = datetime.utcnow() + timedelta(days=15)
        )
        db.session.add(q)
        db.session.flush()
        product_ids = request.form.getlist('product_id[]')
        quantities  = request.form.getlist('quantity[]')
        prices      = request.form.getlist('unit_price[]')
        for pid, qty, price in zip(product_ids, quantities, prices):
            if pid:
                product = Product.query.get(int(pid))
                line = QuotationLine(
                    quotation_id = q.quotation_id,
                    product_id   = int(pid),
                    quantity     = int(qty),
                    unit_price   = float(price),
                    tax_rate     = product.tax_rate if product else 0,
                    subtotal     = int(qty) * float(price)
                )
                db.session.add(line)
        db.session.flush()
        pre_discount_total = sum((line.subtotal or 0) + ((line.subtotal or 0) * (line.tax_rate or 0) / 100) for line in q.lines)
        promo = PromoCode.query.filter_by(code=selected_promo_code).first() if selected_promo_code else None
        if promo:
            refresh_promo_status(promo)
            if promo.is_valid():
                q.discount_amount = promo.apply(pre_discount_total)
                promo.usage_count += 1
                refresh_promo_status(promo)
            else:
                q.promo_code = ''
                flash(f'Promo code "{selected_promo_code}" is no longer valid.', 'warning')
        q.calc_total()
        log_activity('Created quotation', 'quotation', ref, f'Total {q.total}')
        db.session.commit()
        flash(f'Quotation {ref} created.', 'success')
        return redirect(url_for('quotation_detail', qid=q.quotation_id))
    return render_template('quotation_form.html', clients=clients, products=products, quotation=None, promo_codes=promo_codes)

@app.route('/quotations/<int:qid>')
@login_required
def quotation_detail(qid):
    q = Quotation.query.get_or_404(qid)
    return render_template('quotation_detail.html', quotation=q)


@app.route('/quotations/<int:qid>/pdf')
@login_required
def quotation_pdf(qid):
    quotation = Quotation.query.get_or_404(qid)
    return document_pdf_response(quotation)

@app.route('/quotations/<int:qid>/confirm', methods=['POST'])
@login_required
def quotation_confirm(qid):
    q = Quotation.query.get_or_404(qid)
    if q.can_confirm():
        q.status = 'Confirmed'
        create_notification_for_roles(
            ['Manager'],
            f'New quotation {q.reference} has been confirmed.',
            'quotation',
            url_for('quotation_detail', qid=q.quotation_id),
            dedupe=True,
        )
        ref = f'ORD-{datetime.utcnow().strftime("%Y%m%d%H%M%S")}'
        order_status = 'Pending Approval' if q.total > 10000 else 'In Progress'
        o = Order(reference=ref, quotation_id=q.quotation_id, total=q.total, status=order_status)
        db.session.add(o)
        db.session.flush()
        if q.total > 10000:
            create_notification_for_roles(
                ['Manager'],
                f'Approval needed for order {ref}.',
                'order',
                url_for('order_detail', oid=o.order_id),
                dedupe=True,
            )
        else:
            for line in q.lines:
                line.product.update_stock(-line.quantity)
                record_stock_movement(line.product, 'OUT', line.quantity, ref, 'Order created from quotation')
        log_activity('Confirmed quotation', 'quotation', q.reference, f'Created order {ref}')
        db.session.commit()
        flash(f'Quotation confirmed → Order {ref} created.', 'success')
        return redirect(url_for('order_detail', oid=o.order_id))
    flash('Quotation already processed.', 'warning')
    return redirect(url_for('quotation_detail', qid=qid))

@app.route('/quotations/<int:qid>/cancel', methods=['POST'])
@login_required
def quotation_cancel(qid):
    q = Quotation.query.get_or_404(qid)
    if q.can_cancel():
        q.status = 'Cancelled'
        db.session.commit()
        flash('Quotation cancelled.', 'info')
    else:
        flash('Quotation can no longer be cancelled.', 'warning')
    return redirect(url_for('quotation_detail', qid=qid))


@app.route('/quotations/<int:qid>/send', methods=['POST'])
@login_required
def quotation_send(qid):
    q = Quotation.query.get_or_404(qid)
    if q.can_send():
        q.mark_sent()
        log_activity('Sent quotation', 'quotation', q.reference, 'Quotation sent to client')
        db.session.commit()
        flash(f'Quotation {q.reference} marked as Sent.', 'success')
    else:
        flash('Only draft quotations can be sent.', 'warning')
    return redirect(url_for('quotation_detail', qid=qid))

# ── ORDERS ────────────────────────────────────────────────────────
@app.route('/orders')
@login_required
def orders():
    search = request.args.get('q', '').strip()
    status = request.args.get('status', '').strip()
    query  = Order.query
    if search:
        query = query.filter(Order.reference.ilike(f'%{search}%'))
    if status:
        query = query.filter_by(status=status)
    all_orders = query.order_by(Order.created_at.desc()).all()
    return render_template('orders.html', orders=all_orders,
                           search=search, selected_status=status)

@app.route('/orders/<int:oid>')
@login_required
def order_detail(oid):
    o = Order.query.get_or_404(oid)
    return render_template('order_detail.html', order=o)


@app.route('/orders/<int:oid>/pdf')
@login_required
def order_pdf(oid):
    order = Order.query.get_or_404(oid)
    return document_pdf_response(order)


@app.route('/orders/<int:oid>/approve', methods=['POST'])
@login_required
@role_required('Manager')
def order_approve(oid):
    o = Order.query.get_or_404(oid)
    if o.can_approve():
        o.mark_approved()
        for line in o.quotation.lines:
            line.product.update_stock(-line.quantity)
            record_stock_movement(line.product, 'OUT', line.quantity, o.reference, 'Approved order stock out')
        create_notification_for_user(
            o.quotation.created_by_user_id,
            f'Order {o.reference} was approved by the manager.',
            'order',
            url_for('order_detail', oid=o.order_id),
            dedupe=True,
        )
        log_activity('Approved order', 'order', o.reference, f'Total {o.total}')
        db.session.commit()
        flash(f'Order {o.reference} approved.', 'success')
    return redirect(url_for('order_detail', oid=oid))


@app.route('/orders/<int:oid>/reject', methods=['POST'])
@login_required
@role_required('Manager')
def order_reject(oid):
    o = Order.query.get_or_404(oid)
    if o.can_reject():
        o.status = 'Cancelled'
        create_notification_for_user(
            o.quotation.created_by_user_id,
            f'Order {o.reference} was rejected by the manager.',
            'order',
            url_for('order_detail', oid=o.order_id),
            dedupe=True,
        )
        log_activity('Rejected order', 'order', o.reference, f'Total {o.total}')
        db.session.commit()
        flash(f'Order {o.reference} rejected.', 'info')
    return redirect(url_for('order_detail', oid=oid))

@app.route('/orders/<int:oid>/invoice', methods=['POST'])
@login_required
def order_to_invoice(oid):
    o = Order.query.get_or_404(oid)
    if o.can_generate_invoice():
        ref = f'INV-{datetime.utcnow().strftime("%Y%m%d%H%M%S")}'
        inv = Invoice(
            reference = ref,
            order_id  = o.order_id,
            total     = o.total,
            status    = 'Draft',
            due_date  = datetime.utcnow() + timedelta(days=30)
        )
        o.status = 'Done'
        db.session.add(inv)
        log_activity('Generated invoice', 'invoice', ref, f'From order {o.reference}')
        db.session.commit()
        flash(f'Invoice {ref} generated.', 'success')
        return redirect(url_for('invoice_detail', iid=inv.invoice_id))
    flash('Invoice already exists.', 'warning')
    return redirect(url_for('order_detail', oid=oid))

# ── INVOICES ──────────────────────────────────────────────────────
@app.route('/invoices')
@login_required
def invoices():
    sync_system_states()
    search = request.args.get('q', '').strip()
    status = request.args.get('status', '').strip()
    query  = Invoice.query
    if search:
        query = query.filter(Invoice.reference.ilike(f'%{search}%'))
    if status:
        query = query.filter_by(status=status)
    all_invoices = query.order_by(Invoice.created_at.desc()).all()
    return render_template('invoices.html', invoices=all_invoices,
                           search=search, selected_status=status)

@app.route('/invoices/<int:iid>')
@login_required
def invoice_detail(iid):
    sync_system_states()
    inv = Invoice.query.get_or_404(iid)
    return render_template('invoice_detail.html', invoice=inv)


@app.route('/invoices/<int:iid>/pdf')
@login_required
def invoice_pdf(iid):
    invoice = Invoice.query.get_or_404(iid)
    return document_pdf_response(invoice)

@app.route('/invoices/<int:iid>/pay', methods=['POST'])
@login_required
def invoice_pay(iid):
    inv = Invoice.query.get_or_404(iid)
    if inv.can_pay():
        inv.mark_paid()
        create_payment(
            amount=inv.total,
            method=request.form.get('method', 'cash'),
            client=inv.order.quotation.client,
            invoice=inv,
            notes=f'Payment for invoice {inv.reference}',
        )
        log_activity('Recorded client payment', 'invoice', inv.reference, f'Amount {inv.total}')
        db.session.commit()
        flash(f'Invoice {inv.reference} marked as Paid.', 'success')
    return redirect(url_for('invoice_detail', iid=iid))


@app.route('/invoices/<int:iid>/validate', methods=['POST'])
@login_required
@role_required('Accountant', 'Admin')
def invoice_validate(iid):
    inv = Invoice.query.get_or_404(iid)
    if inv.can_validate():
        inv.mark_validated()
        log_activity('Validated invoice', 'invoice', inv.reference, f'Invoice {inv.reference} validated')
        db.session.commit()
        flash(f'Invoice {inv.reference} validated.', 'success')
    return redirect(url_for('invoice_detail', iid=iid))

@app.route('/invoices/<int:iid>/cancel', methods=['POST'])
@login_required
def invoice_cancel(iid):
    inv = Invoice.query.get_or_404(iid)
    if inv.can_cancel():
        inv.status = 'Cancelled'
        db.session.commit()
        flash(f'Invoice {inv.reference} cancelled.', 'info')
    else:
        flash('Invoice can no longer be cancelled.', 'warning')
    return redirect(url_for('invoice_detail', iid=iid))


@app.route('/notifications')
@login_required
def notifications():
    sync_system_states()
    selected_status = request.args.get('status', '').strip()
    selected_type = request.args.get('type', '').strip()
    date_from = request.args.get('date_from', '').strip()
    date_to = request.args.get('date_to', '').strip()
    query = Notification.query.filter_by(user_id=session['user_id'])
    if selected_status:
        query = query.filter_by(status=selected_status)
    if selected_type:
        query = query.filter_by(notification_type=selected_type)
    if date_from:
        query = query.filter(Notification.created_at >= datetime.strptime(date_from, '%Y-%m-%d'))
    if date_to:
        query = query.filter(Notification.created_at < datetime.strptime(date_to, '%Y-%m-%d') + timedelta(days=1))
    items = query.order_by(Notification.created_at.desc()).all()
    return render_template(
        'notifications.html',
        notifications=items,
        selected_status=selected_status,
        selected_type=selected_type,
        date_from=date_from,
        date_to=date_to,
    )


@app.route('/notifications/<int:nid>/read', methods=['POST'])
@login_required
def notification_mark_read(nid):
    item = Notification.query.filter_by(notification_id=nid, user_id=session['user_id']).first_or_404()
    item.mark_read()
    db.session.commit()
    flash('Notification marked as read.', 'success')
    if item.link:
        return redirect(item.link)
    return redirect(url_for('notifications'))


@app.route('/notifications/read_all', methods=['POST'])
@login_required
def notifications_mark_all_read():
    for item in Notification.query.filter_by(user_id=session['user_id'], status='Unread').all():
        item.mark_read()
    db.session.commit()
    flash('All notifications marked as read.', 'success')
    return redirect(url_for('notifications'))


@app.route('/stock_movements')
@login_required
def stock_movements():
    product_id = request.args.get('product_id', '').strip()
    movement_type = request.args.get('type', '').strip()
    date_from = request.args.get('date_from', '').strip()
    date_to = request.args.get('date_to', '').strip()
    query = StockMovement.query.join(Product)
    if product_id:
        query = query.filter(StockMovement.product_id == int(product_id))
    if movement_type:
        query = query.filter(StockMovement.movement_type == movement_type)
    if date_from:
        query = query.filter(StockMovement.created_at >= datetime.strptime(date_from, '%Y-%m-%d'))
    if date_to:
        query = query.filter(StockMovement.created_at < datetime.strptime(date_to, '%Y-%m-%d') + timedelta(days=1))
    movements = query.order_by(StockMovement.created_at.desc()).all()
    products = Product.query.order_by(Product.name).all()
    movement_summary = {
        'IN': sum(1 for movement in movements if movement.movement_type == 'IN'),
        'OUT': sum(1 for movement in movements if movement.movement_type == 'OUT'),
        'RETURN_IN': sum(1 for movement in movements if movement.movement_type == 'RETURN_IN'),
        'RETURN_OUT': sum(1 for movement in movements if movement.movement_type == 'RETURN_OUT'),
        'ADJUSTMENT': sum(1 for movement in movements if movement.movement_type == 'ADJUSTMENT'),
    }
    return render_template(
        'stock_movements.html',
        movements=movements,
        products=products,
        selected_product=product_id,
        selected_type=movement_type,
        date_from=date_from,
        date_to=date_to,
        movement_summary=movement_summary,
    )


@app.route('/client_returns')
@login_required
def client_returns():
    returns = ClientReturn.query.order_by(ClientReturn.created_at.desc()).all()
    return render_template('client_returns.html', returns=returns)


@app.route('/client_returns/new', methods=['GET', 'POST'])
@login_required
def client_return_new():
    orders_list = Order.query.order_by(Order.created_at.desc()).all()
    selected_order = None
    selected_order_id = request.args.get('order_id', '').strip()
    if selected_order_id:
        selected_order = Order.query.get(int(selected_order_id))
    if request.method == 'POST':
        order = Order.query.get_or_404(int(request.form['order_id']))
        ref = generate_reference('CR')
        client_return = ClientReturn(
            reference=ref,
            client_id=order.quotation.client_id,
            order_id=order.order_id,
            status='Draft',
            reason=request.form.get('general_reason', '').strip(),
        )
        db.session.add(client_return)
        db.session.flush()

        product_ids = request.form.getlist('product_id[]')
        quantities = request.form.getlist('quantity[]')
        reasons = request.form.getlist('reason[]')
        total = 0
        valid_lines = 0
        for pid, qty, reason in zip(product_ids, quantities, reasons):
            if not pid or not qty:
                continue
            product = Product.query.get(int(pid))
            qty_int = int(qty)
            sold_qty = get_order_product_qty(order, int(pid))
            if qty_int <= 0 or qty_int > sold_qty:
                continue
            line = ReturnLine(
                client_return_id=client_return.return_id,
                product_id=int(pid),
                quantity=qty_int,
                reason=(reason or '').strip(),
                unit_price=product.price if product else 0,
            )
            line.calculate_subtotal()
            total += line.subtotal
            valid_lines += 1
            db.session.add(line)

        if not valid_lines:
            db.session.rollback()
            flash('Add at least one valid return line.', 'danger')
            return render_template('client_return_form.html', orders=orders_list, selected_order=order)

        client_return.total_amount = total
        create_notification_for_roles(
            ['Accountant'],
            f'Client return {client_return.reference} was created.',
            'return',
            url_for('client_return_detail', rid=client_return.return_id),
            dedupe=True,
        )
        db.session.commit()
        flash(f'Client return {ref} created.', 'success')
        return redirect(url_for('client_return_detail', rid=client_return.return_id))

    return render_template('client_return_form.html', orders=orders_list, selected_order=selected_order)


@app.route('/client_returns/<int:rid>')
@login_required
def client_return_detail(rid):
    item = ClientReturn.query.get_or_404(rid)
    return render_template('client_return_detail.html', client_return=item)


@app.route('/client_returns/<int:rid>/pdf')
@login_required
def client_return_pdf(rid):
    client_return = ClientReturn.query.get_or_404(rid)
    return document_pdf_response(client_return)


@app.route('/client_returns/<int:rid>/confirm', methods=['POST'])
@login_required
def client_return_confirm(rid):
    item = ClientReturn.query.get_or_404(rid)
    if item.can_confirm():
        item.status = 'StockUpdated'
        for line in item.lines:
            line.product.update_stock(line.quantity)
            record_stock_movement(line.product, 'RETURN_IN', line.quantity, item.reference, 'Client return confirmed')
        create_notification_for_roles(
            ['Accountant'],
            f'Client return {item.reference} is ready for refund.',
            'return',
            url_for('client_return_detail', rid=item.return_id),
        )
        db.session.commit()
        flash('Client return confirmed and stock updated.', 'success')
    return redirect(url_for('client_return_detail', rid=rid))


@app.route('/client_returns/<int:rid>/refund', methods=['POST'])
@login_required
@role_required('Accountant', 'Admin')
def client_return_refund(rid):
    item = ClientReturn.query.get_or_404(rid)
    if item.can_refund():
        create_payment(
            amount=-item.total_amount,
            method=request.form.get('method', 'cash'),
            client=item.client,
            client_return=item,
            status='Refunded',
            notes=f'Refund for client return {item.reference}',
        )
        item.status = 'Refunded'
        db.session.commit()
        flash('Refund recorded for client return.', 'success')
    return redirect(url_for('client_return_detail', rid=rid))


@app.route('/client_returns/<int:rid>/cancel', methods=['POST'])
@login_required
def client_return_cancel(rid):
    item = ClientReturn.query.get_or_404(rid)
    if item.can_cancel():
        item.status = 'Cancelled'
        db.session.commit()
        flash('Client return cancelled.', 'info')
    else:
        flash('Client return can no longer be cancelled.', 'warning')
    return redirect(url_for('client_return_detail', rid=rid))


@app.route('/supplier_returns')
@login_required
def supplier_returns():
    returns = SupplierReturn.query.order_by(SupplierReturn.created_at.desc()).all()
    return render_template('supplier_returns.html', returns=returns)


@app.route('/supplier_returns/new', methods=['GET', 'POST'])
@login_required
def supplier_return_new():
    purchase_orders_list = PurchaseOrder.query.order_by(PurchaseOrder.created_at.desc()).all()
    selected_po = None
    selected_po_id = request.args.get('purchase_order_id', '').strip()
    if selected_po_id:
        selected_po = PurchaseOrder.query.get(int(selected_po_id))
    if request.method == 'POST':
        purchase_order = PurchaseOrder.query.get_or_404(int(request.form['purchase_order_id']))
        ref = generate_reference('SR')
        supplier_return = SupplierReturn(
            reference=ref,
            supplier_id=purchase_order.supplier_id,
            purchase_order_id=purchase_order.po_id,
            status='Draft',
            reason=request.form.get('general_reason', '').strip(),
        )
        db.session.add(supplier_return)
        db.session.flush()

        product_ids = request.form.getlist('product_id[]')
        quantities = request.form.getlist('quantity[]')
        reasons = request.form.getlist('reason[]')
        total = 0
        valid_lines = 0
        for pid, qty, reason in zip(product_ids, quantities, reasons):
            if not pid or not qty:
                continue
            product = Product.query.get(int(pid))
            qty_int = int(qty)
            purchased_qty = get_purchase_product_qty(purchase_order, int(pid))
            if qty_int <= 0 or qty_int > purchased_qty:
                continue
            line = ReturnLine(
                supplier_return_id=supplier_return.return_id,
                product_id=int(pid),
                quantity=qty_int,
                reason=(reason or '').strip(),
                unit_price=product.cost if product and product.cost else (product.price if product else 0),
            )
            line.calculate_subtotal()
            total += line.subtotal
            valid_lines += 1
            db.session.add(line)

        if not valid_lines:
            db.session.rollback()
            flash('Add at least one valid supplier return line.', 'danger')
            return render_template('supplier_return_form.html', purchase_orders=purchase_orders_list, selected_po=purchase_order)

        supplier_return.total_amount = total
        create_notification_for_roles(
            ['Accountant'],
            f'Supplier return {supplier_return.reference} was created.',
            'return',
            url_for('supplier_return_detail', rid=supplier_return.return_id),
            dedupe=True,
        )
        db.session.commit()
        flash(f'Supplier return {ref} created.', 'success')
        return redirect(url_for('supplier_return_detail', rid=supplier_return.return_id))

    return render_template('supplier_return_form.html', purchase_orders=purchase_orders_list, selected_po=selected_po)


@app.route('/supplier_returns/<int:rid>')
@login_required
def supplier_return_detail(rid):
    item = SupplierReturn.query.get_or_404(rid)
    return render_template('supplier_return_detail.html', supplier_return=item)


@app.route('/supplier_returns/<int:rid>/pdf')
@login_required
def supplier_return_pdf(rid):
    supplier_return = SupplierReturn.query.get_or_404(rid)
    return document_pdf_response(supplier_return)


@app.route('/supplier_returns/<int:rid>/confirm', methods=['POST'])
@login_required
def supplier_return_confirm(rid):
    item = SupplierReturn.query.get_or_404(rid)
    if item.can_confirm():
        item.status = 'StockUpdated'
        for line in item.lines:
            line.product.update_stock(-line.quantity)
            record_stock_movement(line.product, 'RETURN_OUT', line.quantity, item.reference, 'Supplier return confirmed')
        create_notification_for_roles(
            ['Accountant'],
            f'Supplier return {item.reference} is ready for credit note processing.',
            'return',
            url_for('supplier_return_detail', rid=item.return_id),
        )
        db.session.commit()
        flash('Supplier return confirmed and stock updated.', 'success')
    return redirect(url_for('supplier_return_detail', rid=rid))


@app.route('/supplier_returns/<int:rid>/credit', methods=['POST'])
@login_required
@role_required('Accountant', 'Admin')
def supplier_return_credit(rid):
    item = SupplierReturn.query.get_or_404(rid)
    if item.can_credit():
        item.status = 'Credited'
        db.session.commit()
        flash('Supplier credit recorded.', 'success')
    return redirect(url_for('supplier_return_detail', rid=rid))


@app.route('/supplier_returns/<int:rid>/cancel', methods=['POST'])
@login_required
def supplier_return_cancel(rid):
    item = SupplierReturn.query.get_or_404(rid)
    if item.can_cancel():
        item.status = 'Cancelled'
        db.session.commit()
        flash('Supplier return cancelled.', 'info')
    else:
        flash('Supplier return can no longer be cancelled.', 'warning')
    return redirect(url_for('supplier_return_detail', rid=rid))

@app.route('/api/product/<int:pid>')
@login_required
def api_product(pid):
    p = Product.query.get_or_404(pid)
    return jsonify({
        'price': p.price,
        'name': p.name,
        'stock': p.stock,
        'tax_rate': p.tax_rate,
        'minimum': p.stock_minimum,
        'maximum': p.stock_maximum,
    })

# ── SEED & RUN ────────────────────────────────────────────────────
def seed():
    if User.query.first() is None:
        users = [
            User(name='Mahdi', email='mahdi@example.com', password='1234', role='Admin'),
            User(name='Salma', email='salma@example.com', password='1234', role='SalesAgent'),
            User(name='Hajar', email='hajar@example.com', password='1234', role='Accountant'),
            User(name='Malak', email='malak@example.com', password='1234', role='Manager'),
        ]
        for user in users:
            user.set_password('1234')
        db.session.add_all(users)

    if Client.query.first() is None:
        clients = [
            Client(name='Youssef Benali', email='youssef@techma.ma',  phone='+212 6 11 22 33 44', company='TechMa Solutions', address='Casablanca, Morocco'),
            Client(name='Fatima Zahra',   email='fatima@atlas.ma',    phone='+212 6 55 66 77 88', company='Atlas Group',      address='Rabat, Morocco'),
            Client(name='Karim Tazi',     email='karim@innovate.ma',  phone='+212 6 99 00 11 22', company='Innovate MA',      address='Marrakech, Morocco'),
            Client(name='Nadia Chraibi',  email='nadia@digital.ma',   phone='+212 6 33 44 55 66', company='Digital Wave',     address='Fès, Morocco'),
        ]
        db.session.add_all(clients)

    if Supplier.query.first() is None:
        suppliers = [
            Supplier(name='Ahmed Fassi',    email='ahmed@supplypro.ma',  phone='+212 5 22 11 00 11', company='SupplyPro MA',    address='Casablanca, Morocco', contact_name='Ahmed Fassi'),
            Supplier(name='Sara Mernissi',  email='sara@techparts.ma',   phone='+212 5 37 22 33 44', company='TechParts MA',    address='Rabat, Morocco',      contact_name='Sara Mernissi'),
            Supplier(name='Omar Kettani',   email='omar@globalstock.ma', phone='+212 5 24 55 66 77', company='GlobalStock MA',  address='Marrakech, Morocco',  contact_name='Omar Kettani'),
        ]
        db.session.add_all(suppliers)
        db.session.flush()

    if Product.query.first() is None:
        s1 = Supplier.query.filter_by(company='TechParts MA').first()
        s2 = Supplier.query.filter_by(company='GlobalStock MA').first()
        products = [
            Product(name='Laptop Pro X1',  description='High performance business laptop', price=12999, stock=15, cost=10200, stock_minimum=5, stock_maximum=25, tax_rate=20, category='Electronics', supplier_id=s1.supplier_id if s1 else None),
            Product(name='Wireless Mouse', description='Ergonomic wireless mouse',          price=299,   stock=80, cost=180, stock_minimum=15, stock_maximum=120, tax_rate=20, category='Accessories', supplier_id=s1.supplier_id if s1 else None),
            Product(name='Office Chair',   description='Ergonomic office chair',            price=2499,  stock=20, cost=1700, stock_minimum=4, stock_maximum=35, tax_rate=20, category='Furniture',   supplier_id=s2.supplier_id if s2 else None),
            Product(name='Monitor 27"',    description='4K IPS display monitor',            price=4999,  stock=12, cost=3900, stock_minimum=3, stock_maximum=24, tax_rate=20, category='Electronics', supplier_id=s1.supplier_id if s1 else None),
            Product(name='Standing Desk',  description='Electric height-adjustable desk',   price=6499,  stock=8,  cost=5100, stock_minimum=2, stock_maximum=15, tax_rate=20, category='Furniture',   supplier_id=s2.supplier_id if s2 else None),
            Product(name='USB-C Hub',      description='7-in-1 USB-C hub',                  price=449,   stock=50, cost=290, stock_minimum=10, stock_maximum=90, tax_rate=20, category='Accessories', supplier_id=s1.supplier_id if s1 else None),
        ]
        db.session.add_all(products)

    if PromoCode.query.first() is None:
        promo_codes = [
            PromoCode(code='WELCOME10', discount_percent=10, usage_limit=25, expiry_date=datetime.utcnow() + timedelta(days=90), status='Active'),
            PromoCode(code='SPRING15', discount_percent=15, usage_limit=10, expiry_date=datetime.utcnow() + timedelta(days=45), status='Active'),
            PromoCode(code='VIP20', discount_percent=20, usage_limit=5, expiry_date=datetime.utcnow() + timedelta(days=120), status='Active'),
        ]
        db.session.add_all(promo_codes)

    if MonthlyTarget.query.first() is None:
        now = datetime.utcnow()
        admin = User.query.filter_by(role='Admin').first()
        db.session.add(MonthlyTarget(
            year=now.year,
            month=now.month,
            amount=150000,
            notes='Initial monthly target',
            created_by_user_id=admin.user_id if admin else None,
        ))

    db.session.commit()
    seed_sales_agent_demo_data()


def seed_sales_agent_demo_data():
    sales_agent = User.query.filter_by(email='salma@example.com').first()
    if not sales_agent:
        return
    if Quotation.query.filter_by(created_by_user_id=sales_agent.user_id).first():
        return

    clients = Client.query.order_by(Client.client_id.asc()).limit(4).all()
    products = {product.name: product for product in Product.query.all()}
    if len(clients) < 3 or not products:
        return

    def add_quote_line(quotation, product_name, quantity, unit_price=None):
        product = products.get(product_name)
        if not product:
            return None
        line = QuotationLine(
            quotation_id=quotation.quotation_id,
            product_id=product.product_id,
            quantity=quantity,
            unit_price=unit_price if unit_price is not None else product.price,
            tax_rate=product.tax_rate or 0,
        )
        line.calc_subtotal()
        db.session.add(line)
        return line

    now = datetime.utcnow()

    def demo_reference(prefix, index):
        return f"{prefix}-{(now - timedelta(days=index)).strftime('%Y%m%d%H%M%S')}-{index}"

    quotation_specs = [
        {
            'reference': demo_reference('QT', 1),
            'client': clients[0],
            'status': 'Draft',
            'created_at': now - timedelta(days=2),
            'expiry_date': now + timedelta(days=12),
            'lines': [('Wireless Mouse', 6, 299), ('USB-C Hub', 3, 449)],
            'notes': 'Demo draft quotation for presentation.',
            'create_order': False,
        },
        {
            'reference': demo_reference('QT', 2),
            'client': clients[1],
            'status': 'Sent',
            'created_at': now - timedelta(days=6),
            'sent_at': now - timedelta(days=5),
            'expiry_date': now + timedelta(days=9),
            'lines': [('Office Chair', 2, 2499)],
            'notes': 'Demo sent quotation awaiting response.',
            'create_order': False,
        },
        {
            'reference': demo_reference('QT', 3),
            'client': clients[2],
            'status': 'Confirmed',
            'created_at': now - timedelta(days=11),
            'sent_at': now - timedelta(days=10),
            'expiry_date': now + timedelta(days=5),
            'lines': [('Monitor 27"', 2, 4999)],
            'notes': 'Demo quotation converted to paid invoice.',
            'create_order': True,
            'order_status': 'Done',
            'invoice_status': 'Paid',
            'invoice_created_at': now - timedelta(days=8),
            'invoice_due_date': now + timedelta(days=22),
            'invoice_paid_at': now - timedelta(days=4),
            'payment_method': 'bank_transfer',
        },
        {
            'reference': demo_reference('QT', 4),
            'client': clients[0],
            'status': 'Confirmed',
            'created_at': now - timedelta(days=34),
            'sent_at': now - timedelta(days=33),
            'expiry_date': now - timedelta(days=14),
            'lines': [('Laptop Pro X1', 1, 12999)],
            'notes': 'Last month converted quotation.',
            'create_order': True,
            'order_status': 'Done',
            'invoice_status': 'Paid',
            'invoice_created_at': now - timedelta(days=30),
            'invoice_due_date': now - timedelta(days=1),
            'invoice_paid_at': now - timedelta(days=21),
            'payment_method': 'cash',
        },
        {
            'reference': demo_reference('QT', 5),
            'client': clients[3] if len(clients) > 3 else clients[1],
            'status': 'Confirmed',
            'created_at': now - timedelta(days=15),
            'sent_at': now - timedelta(days=14),
            'expiry_date': now + timedelta(days=1),
            'lines': [('Standing Desk', 1, 6499), ('Office Chair', 1, 2499)],
            'notes': 'Demo approved order waiting for invoice action.',
            'create_order': True,
            'order_status': 'Approved',
        },
    ]

    for index, spec in enumerate(quotation_specs, start=1):
        quotation = Quotation(
            reference=spec['reference'],
            client_id=spec['client'].client_id,
            created_by_user_id=sales_agent.user_id,
            status=spec['status'],
            notes=spec.get('notes', ''),
            created_at=spec['created_at'],
            sent_at=spec.get('sent_at'),
            expiry_date=spec.get('expiry_date'),
        )
        db.session.add(quotation)
        db.session.flush()

        for product_name, quantity, unit_price in spec['lines']:
            add_quote_line(quotation, product_name, quantity, unit_price)

        db.session.flush()
        quotation.calc_total()

        if spec.get('create_order'):
            order = Order(
                reference=demo_reference('ORD', index),
                quotation_id=quotation.quotation_id,
                status=spec.get('order_status', 'In Progress'),
                total=quotation.total,
                created_at=spec['created_at'] + timedelta(days=1),
                approved_at=(spec['created_at'] + timedelta(days=2)) if spec.get('order_status') in ['Approved', 'Done'] else None,
            )
            db.session.add(order)
            db.session.flush()

            if spec.get('invoice_status'):
                invoice = Invoice(
                    reference=demo_reference('INV', index),
                    order_id=order.order_id,
                    status=spec['invoice_status'],
                    total=quotation.total,
                    created_at=spec.get('invoice_created_at', now),
                    due_date=spec.get('invoice_due_date', now + timedelta(days=30)),
                    validated_at=spec.get('invoice_created_at', now),
                    paid_at=spec.get('invoice_paid_at'),
                )
                db.session.add(invoice)
                db.session.flush()
                if spec['invoice_status'] == 'Paid':
                    create_payment(
                        amount=invoice.total,
                        method=spec.get('payment_method', 'cash'),
                        client=quotation.client,
                        invoice=invoice,
                        status='Completed',
                        reference=demo_reference('PAY', index),
                        notes=f'Demo payment for {invoice.reference}',
                    )

    db.session.commit()

if __name__ == '__main__':
    with app.app_context():
        db.create_all()
        ensure_schema()
        seed()
    app.run(debug=True)
