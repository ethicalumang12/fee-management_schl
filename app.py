from flask import (
    Flask, render_template, request, redirect, url_for,
    flash, session as flask_session
)
from flask_sqlalchemy import SQLAlchemy
from flask_login import (
    LoginManager, UserMixin, login_user, login_required,
    logout_user, current_user
)
from datetime import datetime
import razorpay
import os
from functools import wraps

# App & Config
app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'dev_secret_key')

# Use existing DB URI (pymysql). Update user/password/db as needed.
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get(
    'DATABASE_URL',
    'mysql+pymysql://root:umangsql12@localhost/school_fee_db'
)
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db = SQLAlchemy(app)

# Login manager
login_manager = LoginManager(app)
login_manager.login_view = 'login'

# Razorpay keys (test keys by default)
RAZORPAY_KEY_ID = os.environ.get('RAZORPAY_KEY_ID', 'rzp_test_XXXXXXXXXXXXXXXX')
RAZORPAY_KEY_SECRET = os.environ.get('RAZORPAY_KEY_SECRET', 'XXXXXXXXXXXXXXXXXXXXXXXX')

razorpay_client = razorpay.Client(auth=(RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET))

# Models
class Student(UserMixin, db.Model):
    __tablename__ = 'students'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120))
    class_name = db.Column(db.String(50))
    roll_no = db.Column(db.String(50), unique=True)
    parent_phone = db.Column(db.String(20))
    email = db.Column(db.String(120), unique=True)
    password = db.Column(db.String(200))  # note: hashing recommended

class Admin(db.Model):
    __tablename__ = 'admin'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), unique=True)
    password = db.Column(db.String(200))

class FeeTransaction(db.Model):
    __tablename__ = 'transactions'
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer)
    amount = db.Column(db.Float)
    razorpay_order_id = db.Column(db.String(200))
    razorpay_payment_id = db.Column(db.String(200))
    razorpay_signature = db.Column(db.String(300))
    status = db.Column(db.String(30), default='pending')  # pending / paid / failed
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)

# Login loader
@login_manager.user_loader
def load_user(user_id):
    return Student.query.get(int(user_id))

# Helpers
def admin_required(f):
    @wraps(f)
    def inner(*args, **kwargs):
        if not flask_session.get('admin'):
            return redirect(url_for('admin_login'))
        return f(*args, **kwargs)
    return inner


# Routes - public / auth
@app.route('/')
def home():
    return render_template('home.html')


@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if request.method == 'POST':
        name = request.form.get('name')
        class_name = request.form.get('class_name')
        roll_no = request.form.get('roll_no')
        phone = request.form.get('phone')
        email = request.form.get('email')
        password = request.form.get('password')

        # Basic validation
        if not (name and roll_no and email and password):
            flash('Please fill required fields', 'danger')
            return redirect(url_for('signup'))

        user = Student(
            name=name,
            class_name=class_name,
            roll_no=roll_no,
            parent_phone=phone,
            email=email,
            password=password  # hashing recommended
        )
        db.session.add(user)
        db.session.commit()
        flash('Account created. Please login.', 'success')
        return redirect(url_for('login'))

    return render_template('signup.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        # Use roll_no or email depending on your design. Here we accept roll_no.
        roll = request.form.get('roll_no') or request.form.get('identifier')
        pwd = request.form.get('password')

        user = None
        if roll:
            user = Student.query.filter_by(roll_no=roll).first()
        if user and user.password == pwd:  # plain compare; use hash in prod
            login_user(user)
            return redirect(url_for('dashboard'))
        else:
            flash('Invalid credentials', 'danger')
    return render_template('login.html')


@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))

# Dashboard & profile
@app.route('/dashboard')
@login_required
def dashboard():
    student = Student.query.get(current_user.id)
    # Optionally fetch transactions for the student
    txns = FeeTransaction.query.filter_by(student_id=current_user.id).order_by(FeeTransaction.timestamp.desc()).all()
    return render_template('dashboard.html', student=student, txns=txns)


@app.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    student = Student.query.get(current_user.id)
    if request.method == 'POST':
        student.name = request.form.get('name')
        student.class_name = request.form.get('class_name')
        student.roll_no = request.form.get('roll_no')
        student.parent_phone = request.form.get('parent_phone')
        db.session.commit()
        flash('Profile updated', 'success')
        return redirect(url_for('profile'))
    return render_template('profile.html', student=student)

# Payment (Razorpay) - create order + show checkout
@app.route('/pay', methods=['GET', 'POST'])
@login_required
def pay():
    if request.method == 'POST':
        # Get amount from form (INR)
        amount_input = request.form.get('amount')
        try:
            amount = float(amount_input)
            if amount <= 0:
                raise ValueError()
        except Exception:
            flash('Enter a valid amount', 'danger')
            return redirect(url_for('pay'))

        # Create local transaction record (pending)
        txn = FeeTransaction(student_id=current_user.id, amount=amount, status='pending')
        db.session.add(txn)
        db.session.commit()

        # Create Razorpay order (amount in paise)
        razorpay_order = razorpay_client.order.create({
            'amount': int(amount * 100),
            'currency': 'INR',
            'receipt': f'txn_{txn.id}',
            'payment_capture': 1
        })

        # Save order id locally
        txn.razorpay_order_id = razorpay_order.get('id')
        db.session.commit()

        # Pass required details to template
        return render_template('pay_checkout.html',
                               razorpay_key_id=RAZORPAY_KEY_ID,
                               order_id=razorpay_order.get('id'),
                               amount=int(amount * 100),
                               amount_rupees=amount,
                               txn_id=txn.id,
                               student=current_user)

    # GET
    return render_template('pay.html')

# Payment verification callback (after checkout)
# Razorpay will return payment_id, order_id, signature to frontend.
# Frontend must POST them here to verify and record.
@app.route('/payment-verify', methods=['POST'])
@login_required
def payment_verify():
    # These fields come from razorpay checkout form submission (client-side)
    payment_id = request.form.get('razorpay_payment_id')
    order_id = request.form.get('razorpay_order_id')
    signature = request.form.get('razorpay_signature')
    txn_id = request.form.get('txn_id')  # our local transaction id

    if not (payment_id and order_id and signature and txn_id):
        return "Missing payment data", 400

    # Verify signature using razorpay utility
    try:
        params_dict = {
            'razorpay_order_id': order_id,
            'razorpay_payment_id': payment_id,
            'razorpay_signature': signature
        }
        razorpay_client.utility.verify_payment_signature(params_dict)
    except Exception as e:
        # Signature mismatch or verification failed
        # Mark transaction failed
        txn = FeeTransaction.query.get(int(txn_id))
        if txn:
            txn.status = 'failed'
            txn.razorpay_payment_id = payment_id
            txn.razorpay_signature = signature
            db.session.commit()
        return f"Payment verification failed: {e}", 400

    # Signature valid — update local transaction as paid
    txn = FeeTransaction.query.get(int(txn_id))
    if not txn:
        return "Transaction not found", 404

    txn.razorpay_payment_id = payment_id
    txn.razorpay_signature = signature
    txn.status = 'paid'
    txn.timestamp = datetime.utcnow()
    db.session.commit()

    # Redirect or render success page
    flash('Payment successful', 'success')
    return redirect(url_for('payment_success', txn_id=txn.id))

@app.route('/payment-success')
@login_required
def payment_success():
    txn_id = request.args.get('txn_id')
    if not txn_id:
        return "Transaction id missing", 400
    txn = FeeTransaction.query.get(int(txn_id))
    if not txn:
        return "Transaction not found", 404
    return render_template('payment_success.html', txn=txn)

# Admin routes
@app.route('/admin-login', methods=['GET', 'POST'])
def admin_login():
    if request.method == 'POST':
        user = request.form.get('username')
        pwd = request.form.get('password')
        admin = Admin.query.filter_by(username=user, password=pwd).first()
        if admin:
            flask_session['admin'] = True
            return redirect(url_for('admin_dashboard'))
        else:
            flash('Invalid admin credentials', 'danger')
    return render_template('admin_login.html')

@app.route('/admin-dashboard')
@admin_required
def admin_dashboard():
    students = Student.query.all()
    payments = FeeTransaction.query.order_by(FeeTransaction.timestamp.desc()).all()
    total_collected = sum(p.amount for p in payments if p.status == 'paid')
    return render_template('admin_dashboard.html', students=students, payments=payments, total_collected=total_collected)

# CLI: init-db
@app.cli.command('init-db')
def init_db():
    db.create_all()
    print('DB initialized')

# Run
if __name__ == '__main__':
    app.run(debug=True)