# Architectural and Implementation Decisions

This document records technical decisions, assumptions, and design rationale for the Alkhair Order and Reservation System.

---

## 1. Relational Database Schema & Primary Keys

- **Coursework Scope**: A formal normalization walkthrough is outside this project's report scope, following the lecturer's guidance that it is not required when the company does not provide raw data. The database design is documented through the system requirements, ERD, relationships, join tables, and business rules. This documentation change does not alter the database tables or constraints.
- **Explicit Primary Keys**: Every table explicitly defines its primary key (`account_id`, `category_id`, `item_id`, `table_id`, `order_id`, `reservation_id`) using `models.AutoField(primary_key=True)` matching the project specification and ERD.
- **Order Item Join Table**:
  - The ERD presents `order_item` as a join table between `orders` and `menu_item` with a composite primary key `(order_id, item_id)`.
  - In Django ORM, native composite primary keys complicate admin integration, inline forms, and standard ModelForm conventions.
  - Therefore, `order_item` is implemented with an explicit surrogate auto-increment primary key `order_item_id = models.AutoField(primary_key=True)`, combined with a `UniqueConstraint(fields=['order', 'item'], name='unique_order_item')` and foreign key indexes. This strictly guarantees the "one row per dish per order" business constraint at the database engine level without breaking Django admin or ORM tooling.
- **Monetary Values**: All prices and totals use `DecimalField(max_digits=10, decimal_places=2)`. Floats are strictly prohibited to prevent IEEE-754 rounding inaccuracies in currency calculations.
- **Stripe Session Reference (schema deviation)**: `orders.stripe_checkout_session_id` is a nullable, unique `varchar(255)` (`CharField(max_length=255, null=True, blank=True, unique=True)`). Migration `orders/0002_stripe_test_checkout.py` adds it and the `stripe` payment-method choice. It links an order to its server-created Checkout Session so another order's session cannot be accepted or reused. Existing cash and historical orders can retain `NULL`; no payment table or card-data columns are added. `docs/schema.sql` includes this addition; apply migrations to an existing database rather than importing the schema snapshot.

---

## 2. Database Driver: PyMySQL

- Django defaults to `mysqlclient`, which requires OS-level C++ compilers and MySQL client developer libraries (`libmysqlclient-dev` / Visual Studio C++ Build Tools).
- To ensure students and lecturers on Windows, macOS, and Linux can run `pip install -r requirements.txt` without compiler errors, `PyMySQL` is used in conjunction with `pymysql.install_as_MySQLdb()` in `main/__init__.py`.
- `cryptography` is included in `requirements.txt` to support MySQL 8's default authentication method (`caching_sha2_password`).

---

## 3. Environment Variables & Fallback

- The application uses `python-dotenv` to load `.env`.
- To support both local MySQL (running in Docker or native host on port 3307/3306) and deployment targets without MySQL (such as PythonAnywhere free tier), `DB_ENGINE` can be toggled between `mysql` and `sqlite`.

---

## 4. Partially Obscured Menu Captions and Add-ons

- The supplied shawarma poster identifies the RM15 and RM12 plates as beef shawarma and chicken shawarma; both are included in `seed_restaurant_demo`.
- Captions in the bottom row of shawarma and fresh-juice posters are covered by video controls. Their unclear products are excluded from the active menu pending restaurant confirmation; the two readable bottom-row drinks (Milo ice and Sirap bandung) are included.
- The poster-reading `Lemon ment` is retained. Legacy menu rows were removed from the deployment database and are intentionally not managed by the restaurant seed command.
- Demo cleanup uses durable ownership records rather than image paths, table numbers, or email alone. Existing deployments must opt in to adopt confirmed legacy demo tables and the canonical demo admin before cleanup; this avoids deleting unrelated records that happen to look similar.
- "Extra cheese" (+ RM1) is shown in shawarma descriptions as an add-on note, not a separately orderable item, because the current schema has no menu modifiers.
- Menu descriptions are blank unless the poster contains an add-on note; the public cards do not invent descriptive copy. Menu item images are AI-enhanced restorations and illustrations created from cropped original menu artwork. The Yemeni Specialties prompts use a conservative restoration approach to reduce blur while retaining the source dish's serving style. The page discloses that distinction and `docs/MENU_PHOTO_SOURCES.md` records the provenance. Replace them with verified restaurant photography when available.

---

## 5. Operating Hours and Contact Information

- Confirmed restaurant hours are 11:00 AM – 11:00 PM (`OPENING_TIME = '11:00'`, `CLOSING_TIME = '23:00'`). Public pages render this shared configuration so displayed hours and reservation validation stay aligned.
- Confirmed address: 10, jalan universiti 3, taman universiti, 86400 Parit Raja, Johor. Confirmed phone and WhatsApp: +60 11-3779 7509.

---

## 6. Session-based Shopping Cart

- The shopping cart lives exclusively in the HTTP session (`request.session['cart']`).
- Uncompleted carts are not stored in the MySQL database. This prevents database bloat from abandoned customer carts, avoids redundant database writes on every quantity increment, and complies strictly with the project requirement.

---

## 7. Stripe TEST-ONLY Hosted Checkout (replaces payment simulation)

- **Approved scope change**: New checkout offers `cash`, `stripe` (card), and `stripe_fpx` (online banking). Stripe's hosted test Checkout replaces the local success/failure buttons; the old `payment_simulation` route, view, and template are removed. Legacy model values `sim_banking`, `sim_card`, and `sim_ewallet` remain solely to display old order history and support historical demo seeds. They are rejected for new customer checkout. Live payments and refunds are out of scope; no real money is transferred.
- **Official SDK**: `stripe==17.1.0` uses `StripeClient.v1.checkout.sessions` with `mode='payment'`, `ui_mode='hosted_page'`, and `allowed_payment_method_types=['card']` or `['fpx']` according to the saved order choice. No Stripe.js or publishable key is needed for a server-created hosted redirect.
- **FPX online banking**: Migration `orders/0003_stripe_fpx_payment.py` adds the separate `stripe_fpx` choice, not another table or credential field. FPX uses MYR and Stripe's test bank authorization page. The shared `is_stripe_payment` property applies identical verification, admin restrictions, and cancellation rules to card and FPX orders. Existing card sessions are not changed into bank sessions. Enable FPX in the matching Malaysian Stripe test environment if it is not offered; never collect real bank credentials or accept account terms on the user's behalf.
- **Server-owned amount**: Order creation freezes `Order.total_amount` and each line's `unit_price`. Checkout sends that saved Decimal total as integer MYR sen in one consolidated line item with quantity one, not prices supplied by the browser or refreshed menu prices. Promotions, automatic tax, and adaptive pricing are disabled so the requested total stays unchanged.
- **Direct checkout and retry**: The CSRF-protected Place Order POST saves the order, clears the cart, and creates or reuses hosted Checkout immediately for card or FPX. There is no intermediate payment-summary page. The shared `_start_stripe_checkout` helper also serves the order detail's POST retry button. GET `/orders/payment/<order_id>/` verifies a Stripe return or redirects to order details, never starting payment on GET. Session creation remains idempotent, and expired sessions can be retried. Success returns with `?session_id={CHECKOUT_SESSION_ID}`; leaving Checkout returns with `?cancelled=1`, which is not proof of payment failure or order cancellation. Provider errors retain one unpaid order for retry rather than asking the customer to place it again.
- **Verify before recording payment**: The server retrieves the stored session, matches its ID, amount, `myr` currency, order reference and order/account metadata, requires `livemode=False`, and only marks paid when the session is complete and paid. Browser query parameters alone never prove payment. Processing repeat returns or events must not duplicate payment or change fulfillment status. A verified return can reconcile an existing session after fulfillment is Completed, but a completed order cannot start a new Checkout Session.
- **Signed webhook**: `/orders/stripe/webhook/` handles `checkout.session.completed` and `checkout.session.expired` using the official SDK to verify `Stripe-Signature` against `STRIPE_WEBHOOK_SECRET` and the raw request body. Completion can record verified payment even if the customer closes the browser before returning. Only this machine-to-machine endpoint is CSRF-exempt; every customer form remains protected.
- **Test credentials only**: `STRIPE_SECRET_KEY` and `STRIPE_WEBHOOK_SECRET` default to blank. Accept only `sk_test_` or suitably permitted `rk_test_` API keys, reject live keys and live sessions, and keep secret values in local environment configuration, never in templates, commits, or logs. The user configures their own local `.env` and restarts Django; `.env.example` contains blank settings only. Missing/invalid configuration or a Stripe error must leave the order unpaid.
- **Safe cancellation**: An active Checkout Session must be expired before an unpaid order is cancelled, preventing a later payment through its old link. If payment is already verified, the customer's cancel action is blocked. Cancellation is terminal for Stripe orders: both admin update paths reject any different fulfillment status and retain Cancelled/Not Required; place a new order instead. Cash and legacy order behavior is unchanged. Payment and fulfillment statuses stay independent; refund handling is not implemented.
- **Verification boundary**: Automated SDK-mocked tests do not prove a remote transaction. Local test credentials, Stripe CLI forwarding/signing secret, and a hosted test-card run are separate developer setup checks described in the README. No live transaction is claimed.

---

## 8. QR Dine-in Routing

- The QR routing pattern is exposed at the root level `/t/<qr_token>/` as well as `/orders/t/<qr_token>/`.
- This ensures short, clean URLs that encode easily into compact QR code matrices, improving camera readability across mobile devices.

---

## 9. Interactive Table QR Management Section

- The original specification provided only a backend CLI command (`generate_table_qr.py`) to generate static PNG files.
- To provide a complete, standalone administrative system, a dedicated web interface (`orders:manage_tables`) was added.
- The interface renders real-time in-memory Base64 QR code previews, allows administrators to assign custom table numbers, toggle active/inactive dining tables, test dine-in sessions directly, download PNG files, and print physical tent cards using `@media print`.

---

## 10. Universal In-App Confirmation Modal

- Native browser `window.confirm()` dialogs (`127.0.0.1:8000 says...`) were replaced with a centralized Bootstrap confirmation modal (`#universalConfirmModal` in `base.html`).
- An unobtrusive event interceptor in `main.js` listens for `data-confirm` across all forms, buttons, and links.
- Contextual modal dialogs dynamically adapt colors, icons, titles, and confirmation labels for destructive actions (deletions, cancellations, cart clears, reservation rejections).

---

## 11. Category Filtering in Admin Menu Management

- Added a category filter dropdown in `manage_menu.html` (`?category=<id>`) to allow admins to quickly focus on specific dish categories (e.g. Grills, Shawarmas).
- Linked category item count badges in the summary table to instant filtered views.

---

## 12. Specialized Admin Navigation

- Logged-in administrators have public customer links (*Home*, *Menu & Order*, *About & Contact*) hidden from their sidebar navigation.
- The admin workspace starts immediately at **Dashboard**, followed by management sections: **Manage Menu**, **Manage Orders**, **Manage Reservations**, and **Table QR Codes**.

---

## 13. Today-First Dashboard Metrics

- By default, the admin dashboard displays strictly **Today's** figures: "Today's Sales" (paid orders today) and "Today's Orders" (orders placed today), keeping all cards coherent and eliminating confusion between daily, weekly, and monthly numbers.
- When an administrator uses the Date Range filter, the cards dynamically switch to "Period Sales" and "Period Orders" for the selected date span.

---

## 14. Dashboard Date Range Filtering and CSV Report Download

- Added a date range filter (`start_date` and `end_date`) at the top of the admin dashboard.
- Filtering dynamically updates the summary cards, Chart.js sales trend line, best-selling dishes, order distribution by channel, and recent orders table.
- Added a dedicated "Download Report (CSV)" button (`/dashboard/report/download/`) that outputs a detailed CSV file containing executive revenue summaries and itemized order records with customer details, item quantities, and payment statuses.
- Formatted with UTF-8 BOM encoding for direct, artifact-free viewing in Microsoft Excel.



