# Privacy Policy

**Last Updated:** 2026-12-19

---

This Privacy Policy explains how **[[BRAND_TITLE]]** collects, uses, and protects your information when you browse the public storefront, create an account, book 1-on-1 lessons, purchase Lesson Packages, or submit payment deposits. If you have any privacy questions or requests, please reach out via [[CONTACT_INFO]].

## 1. Information We Collect

- **Account & Profile Details:** When you register as a Student or configure a Teacher profile, we store your name, username, email address, timezone, and optional contact links in our **PostgreSQL** database.
- **Google Sign-In (Optional Student Authentication):** When you choose **Continue with Google** or link a Google account in Account Settings, we request only the `openid`, `email`, and `profile` OAuth 2.0 / OpenID Connect scopes. We receive your verified email address, name claims, and immutable Google subject identifier (`sub`), and store the `sub` identifier (along with the email address at link time, link timestamp, and last Google sign-in timestamp) to authenticate returning sessions and manage your linked sign-in method. We do not request access to your contacts, calendar, Drive, or Gmail messages, and we do not import or store your Google profile picture.
- **Bookings, Lessons & Messaging:** We store scheduled lesson times, package credit allocations, ledger balances, dispute notes, and 1-on-1 messages sent through the built-in Teacher-Student **Conversation** workspace.
- **Payment & Deposit Verification Records:** When you submit a **USDT (BEP-20)** transaction ID (`TxID`) or receive a teacher-verified manual top-up, we record the submitted transaction hash, credit amount, deposit expiry metadata, and your **Terms Acceptance** audit record (version, timestamp, and request IP address). We never collect or custody wallet private keys or recovery phrases.

## 2. Cookies & First-Party Funnel Analytics

- **Essential Security & Session Cookies:** We set Django `session` cookies to keep you signed in and `csrftoken` (**CSRF**) cookies to protect forms and account actions from unauthorized cross-site requests.
- **First-Party Anonymous Funnel Cookie:** When storefront funnel analytics are active on public pages, we use a lightweight first-party `visitor_id` cookie to understand aggregate conversion (such as landing page visits, Visual Guide views, and sign-up completions) without third-party ad networks or cross-site tracking pixels.

## 3. Third-Party Infrastructure & Subprocessors

- **Brevo (Transactional Email):** Account verification codes, password reset links, and essential booking or payment status notifications are delivered through Brevo.
- **Sentry (Error & Performance Monitoring):** Diagnostic error events and latency telemetry are reported to Sentry so outages or bugs affecting bookings or wallet top-ups can be resolved promptly.
- **YouTube (Click-to-Load Intro Video Embeds):** The landing page displays a static thumbnail facade first and only loads the interactive YouTube player embed after you explicitly click play.
- **Google (OAuth 2.0 / OpenID Connect Sign-In):** Optional student authentication, account linking, and account deactivation re-verification communicate directly with Google OAuth 2.0 endpoints when you initiate a Google sign-in action.

## 4. Data Retention

- **Anonymous Funnel Analytics (180 Days):** First-party `FunnelEvent` analytics records linked to the anonymous `visitor_id` cookie are retained for **180 days**, after which older records are pruned.
- **Account, Booking & Financial Ledger Records:** Account details, lesson bookings, and wallet ledger entries are preserved while your account remains active and as required for financial audit integrity and dispute resolution.

## 5. Your Rights & Contact

- **Access, Correction & Deletion:** You may review and update profile and timezone preferences from Account Settings at any time. To request export or deletion of personal data where not required for financial ledger audit retention, contact [[BRAND_TITLE]] via [[CONTACT_INFO]].
