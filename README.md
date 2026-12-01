# Alkhair Order and Reservation System

A full-stack Django web application for Restoran Alkhair (Parit Raja, Batu Pahat, Johor), supporting online food ordering (delivery, takeaway, QR dine-in) and table reservations.

Built for university coursework:
- **BIK11003 Database**: Relational schema design, join tables, transaction-safe queries, ORM aggregation.
- **BIK20404 Web Development**: Dynamic web application (13 core pages, full CRUD, role-based access control, responsive Bootstrap 5 UI, session management, secure checkout, and Stripe test-only hosted card payment).

---

## 1. Prerequisites

- Python 3.10+ (tested on Python 3.14)
- MySQL 8.0+ (running locally or in Docker)
- `pip` and virtual environment support (`venv`)

> **Note on Database Driver**: This project uses `PyMySQL` with `pymysql.install_as_MySQLdb()` configured in `main/main/__init__.py` instead of `mysqlclient`. This eliminates the need for OS-level C++ build tools and MySQL development headers, ensuring trouble-free installation across Windows, Linux, and macOS. `cryptography` is included to support MySQL 8's `caching_sha2_password`.

---

## 2. Local Setup and Installation

### Step 1: Clone the repository and navigate into it
```bash
git clone <repository_url>
cd prototype
```

### Step 2: Create and activate virtual environment
```bash
python3 -m venv venv

# On Linux / macOS:
source venv/bin/activate

# On Windows:
venv\Scripts\activate
```

### Step 3: Install dependencies
```bash
pip install -r requirements.txt
```

### Step 4: Configure environment variables (`.env`)
Copy `.env.example` to `.env`:
```bash
cp .env.example .env
```
Ensure `.env` contains your local database credentials:
```env
SECRET_KEY=django-insecure-dev-key-alkhair-system
DEBUG=True
ALLOWED_HOSTS=127.0.0.1,localhost
SITE_BASE_URL=http://127.0.0.1:8000

# Database Settings
DB_ENGINE=mysql
DB_NAME=project_alkhair
DB_USER=[db_user]
DB_PASSWORD=[db_password]
DB_HOST=127.0.0.1
DB_PORT=[db_port]

# Optional Stripe TEST-ONLY payment setup; see below. Never commit keys.
STRIPE_SECRET_KEY=
STRIPE_WEBHOOK_SECRET=
```

### Step 5: Start MySQL
If using the provided Docker container on port 3307:
```bash
docker start bik11003-mysql
```

### Step 6: Apply database migrations
```bash
python main/manage.py migrate
```

### Step 7: Seed demo data
Seed the restaurant setup: menu categories, 78 readable menu items transcribed from the restaurant menu photos, 10 restaurant tables with QR tokens, and the demo admin account. The menu uses locally stored AI-enhanced restorations and illustrations based on cropped original menu artwork. See `docs/MENU_PHOTO_SOURCES.md` for provenance and the accuracy disclaimer. Rerun this command to refresh the current catalog's names, prices, and item photo paths; unrelated legacy menu rows are not changed.
```bash
python main/manage.py seed_restaurant_demo
```
Use `python main/manage.py seed_restaurant_demo --delete` only when cleaning tracked demo data: it deletes unused catalog items, empty categories, unused tables, and demo admin accounts. Records connected to order or reservation history are retained safely and deactivated where appropriate; committed catalog image files are never deleted. For a database seeded before ownership tracking was introduced, run the normal seed command first, then run `python main/manage.py seed_restaurant_demo --adopt-existing` once only after confirming that tables 1–10 and `admin@gmail.com` are legacy demo fixtures; `--delete` can then clean those records safely.

Seed five numbered demo customers and their orders and reservations. Dates are anchored to the current local date whenever the command runs:
```bash
python main/manage.py seed_customer_demo
```
*(Safe to rerun to refresh dates. Use `python main/manage.py seed_customer_demo --clear` to rebuild activity for the five demo customers, or `--delete` to remove those customers and all of their orders and reservations.)*

### Step 8: Generate table QR codes
Generate QR code PNG images for all active restaurant tables:
```bash
python main/manage.py generate_table_qr
```
QR images are saved in `main/media/qr/`.

### Step 9: Run the development server
```bash
python main/manage.py runserver
```
Visit `http://127.0.0.1:8000/` in your web browser.

### Stripe TEST-ONLY hosted Checkout setup

New orders offer **Cash**, **Credit / Debit Card (Stripe Test Mode)**, or **Online Banking / FPX (Stripe Test Mode)**. Cash works without Stripe keys. Stripe Checkout is an external, hosted test page: no real money is transferred. Never enter real cards or banking credentials into this application. Historical simulated banking/card/e-wallet labels remain in old orders and demo seeds only; the old simulation screen is removed.

1. Install the pinned dependencies above (`stripe==17.1.0` is included). In your **local, uncommitted repository-root `.env`**, set `STRIPE_SECRET_KEY` to your own Stripe test secret (`sk_test_...`), or a test restricted key (`rk_test_...`) with the required Checkout permissions. Live keys are rejected. Do not paste secrets into chat or source files. A publishable key is **not needed** for the hosted redirect. Both Stripe settings default to blank; without a valid test key, the order is saved unpaid and its detail page offers a payment retry.
2. Install the [Stripe CLI](https://docs.stripe.com/stripe-cli), then run these commands in a separate terminal using the same Stripe test account/environment as the secret key:
   ```bash
   stripe login
   stripe listen --events checkout.session.completed,checkout.session.expired --forward-to localhost:8000/orders/stripe/webhook/
   ```
   Keep the listener running. Copy its `whsec_...` signing secret into `STRIPE_WEBHOOK_SECRET` in your local `.env`; use the listener's secret, not a different Dashboard endpoint's secret.
3. Apply the new migration and **restart Django after changing either key**. From the repository root, with the virtual environment active:
   ```bash
   cd main
   python manage.py migrate
   python manage.py runserver
   ```
   Migration `orders/0002_stripe_test_checkout.py` adds the nullable, unique Checkout Session ID to existing orders. `orders/0003_stripe_fpx_payment.py` adds the separate `stripe_fpx` payment choice without changing existing orders. Keep the browser on `http://127.0.0.1:8000/` for this local demo; Stripe's return URL is built from the request host.
4. Sign in as a customer, select the Stripe test card option, and click **Place Order**. The server saves the order and redirects directly to Stripe Checkout; there is no intermediate payment page. **Only on Stripe's hosted test page**, use `4242 4242 4242 4242`, a future expiry date, and any three-digit CVC. For a decline, use `4000 0000 0000 0002`. Never use real card details. If Checkout is cancelled or cannot start, the saved order detail page offers a CSRF-protected retry without placing another order. See [Stripe's official testing guide](https://docs.stripe.com/testing).
5. A successful return includes `?session_id={CHECKOUT_SESSION_ID}`. The server retrieves the saved session and verifies its test mode, order/account identity, frozen MYR total, and complete/paid state before recording payment. The signed webhook also records success if the browser never returns. A return with `?cancelled=1` means the customer left Checkout, **not** that payment failed; the order remains unpaid and may be retried. An existing open session is reused; an expired session can be replaced.
6. For online banking, choose **Online Banking / FPX (Stripe Test Mode)** on a new order. Stripe Checkout offers FPX instead of cards; choose a test bank and use the test authorization page to simulate success or failure. Never enter real bank credentials. If FPX is not offered for your Malaysian Stripe account, enable it under **Settings → Payment methods → Bank redirects → FPX** in the matching test environment; accept any terms yourself. Card and FPX orders use the same verified return, webhook, and safe-cancellation rules.

Payment and fulfillment remain separate: successful test payment does not prepare or complete the order. Cancelling an unpaid Stripe order requires its active session to expire first. Customer cancellation of an already paid Stripe order is blocked; refunds and live payments are out of scope. See `docs/TEST_CHECKLIST.md` for return, webhook, retry, and cancellation checks. Local credentials and an end-to-end Stripe test transaction must be verified by the developer; documentation alone is not evidence that a payment was exercised.

---

## 3. Demonstration Accounts & Logins

Run `seed_restaurant_demo` for restaurant data and the admin account. Run `seed_customer_demo` for the five demo customer accounts and their activity:

| Role | Email | Password | Purpose |
|---|---|---|---|
| **Demo Admin** | `admin@gmail.com` | `Admin1234!`* | Dashboard, menu CRUD, manage orders, confirm reservations, table QR management |
| **Demo Customer 1** | `customer1@demo.com` | `Customer1234!` | Ordering, QR dine-in, reservations, profile editing |
| **Demo Customer 2** | `customer2@demo.com` | `Customer1234!` | Pre-seeded with delivery orders & bookings |
| **Demo Customer 3–5** | `customer3@demo.com` – `customer5@demo.com` | `Customer1234!` | Additional customers with order & reservation history |

\* `seed_restaurant_demo` creates the dedicated demo account if it does not exist, with initial password `Admin1234!`. It has the app's admin role but is neither Django staff nor a superuser, so it can use the restaurant admin portal but not `/admin/`. It does not change other superuser accounts. If `admin@gmail.com` already exists, its password is preserved. Change the initial password after setup.

---

## 4. Running Automated Tests

Run the suite from `main/`, the directory containing `manage.py`. From the repository root with the virtual environment active:
```bash
cd main
python manage.py test core accounts menu orders reservations dashboard

# Focused order and Stripe payment tests:
python manage.py test orders
```

The tests use an isolated test database. Stripe payment tests mock the SDK; they do not require keys or make real Stripe transactions. Coverage includes:
- Registration, password hashing, and generic login error handling
- Role-based access control (`admin_required` blocking customers with 403)
- Ownership security (customers receiving 404 on other customers' orders and bookings)
- Atomic server-side order total computation and unit price freezing
- QR token validation, session persistence, and dine-in table assignment
- Date, operating hours, and party size constraints on reservations
- Deleting ordered menu items being blocked by database protection
- Hosted Stripe session creation from the saved order total, repeat-start reuse, and verified payment returns
- Signed webhook payment confirmation without a browser return and repeat event deliveries

Also review the ownership, CSRF, invalid-session, expiry/retry, and safe cancellation checks in `docs/TEST_CHECKLIST.md` before the demo. Do not treat mocked tests as proof of a working external Checkout. Complete the test-only manual flow above with your own local credentials as a separate check.

---

## 5. Mobile Phone Demo (QR Dine-in over Local Wi-Fi)

To test scanning QR codes with a physical smartphone on the same local network:
1. Find your computer's local IP address (e.g. `192.168.1.50` via `ip a` on Linux or `ipconfig` on Windows).
2. Edit `.env`:
   ```env
   ALLOWED_HOSTS=127.0.0.1,localhost,192.168.1.50
   SITE_BASE_URL=http://192.168.1.50:8000
   ```
3. Regenerate the QR images with the new URL:
   ```bash
   python main/manage.py generate_table_qr
   ```
4. Start the Django server binding to `0.0.0.0`:
   ```bash
   python main/manage.py runserver 0.0.0.0:8000
   ```
5. Scan any generated QR code image in `main/media/qr/` using your phone camera.

---

## 6. PythonAnywhere Deployment Guide (with SQLite Fallback)

On platforms such as PythonAnywhere free tier where external MySQL ports cannot be connected:

### Step 1: Upload and extract code
Open a Bash console on PythonAnywhere and clone your repository into `/home/<username>/prototype`.

### Step 2: Create virtual environment & install requirements
```bash
cd /home/<username>/prototype
python3.10 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### Step 3: Configure `.env` with SQLite fallback
Create `/home/<username>/prototype/.env`:
```env
SECRET_KEY=generate-a-strong-secret-key-for-production
DEBUG=False
ALLOWED_HOSTS=<username>.pythonanywhere.com
SITE_BASE_URL=https://<username>.pythonanywhere.com
DB_ENGINE=sqlite
```
*(When `DB_ENGINE=sqlite` is set, `settings.py` automatically uses `db.sqlite3`.)*

### Step 4: Run migrations, seed demo, and collect static files
```bash
python main/manage.py migrate
python main/manage.py seed_restaurant_demo
python main/manage.py seed_customer_demo
python main/manage.py generate_table_qr
python main/manage.py collectstatic --noinput
```

### Step 5: Configure PythonAnywhere Web Tab
1. In the **Web** tab, select **Add a new web app** -> **Manual configuration** -> **Python 3.10**.
2. Set **Source code**: `/home/<username>/prototype/main`
3. Set **Working directory**: `/home/<username>/prototype/main`
4. Set **Virtualenv**: `/home/<username>/prototype/venv`
5. Under **Static files**, configure two mappings:
   - URL: `/static/` -> Directory: `/home/<username>/prototype/main/staticfiles`
   - URL: `/media/` -> Directory: `/home/<username>/prototype/main/media`
6. Edit the **WSGI configuration file**:
   ```python
   import os
   import sys

   path = '/home/<username>/prototype/main'
   if path not in sys.path:
       sys.path.insert(0, path)

   os.environ['DJANGO_SETTINGS_MODULE'] = 'main.settings'

   from django.core.wsgi import get_wsgi_application
   application = get_wsgi_application()
   ```
7. Click the green **Reload <username>.pythonanywhere.com** button.

---

## 7. Restaurant Information and Remaining Checks

Confirmed restaurant information:
- **Operating Hours**: Daily, `11:00` to `23:00` in `settings.py` (`OPENING_TIME` and `CLOSING_TIME`).
- **Contact Details & Address**: 10, jalan universiti 3, taman universiti, 86400 Parit Raja, Johor. Phone/WhatsApp: +60 11-3779 7509.

The following items should still be reviewed before launch:
- **Menu Photos**: Add genuine food photographs to menu items through Manage Menu. A wide hero is generated from the supplied Yemeni building image for the home and About/Contact sections.
- **Menu Prices**: Seeded from the supplied menu photos; verify with restaurant staff before launch.
- **Partially Obscured Captions**: Some labels near the bottoms of the supplied screenshots are covered by video controls; verify them before adding those items.
