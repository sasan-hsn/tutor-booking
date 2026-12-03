# Tutor Booking & Messaging

Core domain language for the 1-to-1 English tutoring platform, spanning lesson scheduling and in-platform student-teacher communication.

## Language

**Tenant**:
An isolated tutor storefront and operational workspace owned by a Teacher, under which Students register and attend lessons.
_Avoid_: Marketplace, store, organization, vendor

**Conversation**:
The persistent, private one-to-one messaging channel between one Student and one Teacher within a Tenant.
_Avoid_: Chat room, channel, direct message, ticket

**Participant**:
A registered User (either a Student or Teacher) associated with a Conversation.
_Avoid_: Chatter, subscriber, peer

**Read Watermark**:
A monotonically increasing message identifier recording the latest message viewed by a specific Participant in a Conversation.
_Avoid_: Read receipt, seen flag, unread boolean

**Booking Anchor**:
A system-generated event message posted automatically inside a Conversation when a booking lifecycle event occurs.
_Avoid_: Booking notification, system alert, status pill

**Prospective Student**:
A registered student who has zero lifetime bookings within a Tenant and communicates via pre-booking inquiries.
_Avoid_: Lead, visitor, guest, prospect

**Enrolled Student**:
A registered student who has one or more confirmed or completed bookings within a Tenant.
_Avoid_: Active student, customer, client, pupil

### Wallet & Crypto Deposits

**Available Balance**:
The spendable portion of a Student's wallet (`Total Balance` minus `Reserved Funds`) that can be used to book fee-bearing lessons or submit a Refund Request.
_Avoid_: Free cash, withdrawable credit

**Reserved Funds**:
Wallet funds temporarily held (`reserved_balance`) for pending or confirmed bookings, open lesson disputes, and confirmed Refund Requests awaiting settlement.
_Avoid_: Locked cash, escrow fee, frozen balance

**Total Balance**:
The total settled USD balance credited to a Student's wallet (`settled_balance`), combining both Available Balance and Reserved Funds.
_Avoid_: Net worth, settled account total, lifetime deposits

**Deposit Address**:
A Tenant's receiving wallet address (such as a BNB Smart Chain BEP-20 USDT address) configured by the Teacher to receive student top-up transfers, distinct from a Student's refund destination address on a Refund Request.
_Avoid_: Payout destination, withdrawal address, student refund address

**Top-Up Order**:
A time-bounded student deposit intent specifying an expected USD amount and snapshotting the Tenant's active Deposit Address (receiving address).
_Avoid_: Invoice, deposit ticket, purchase order

**Manual Top-Up**:
A Teacher-initiated direct wallet credit recorded for a Student against an off-platform receipt or transfer reference, distinct from a student-initiated Top-Up Order.
_Avoid_: Self-serve deposit, automated top-up, bonus credit

**Verified Amount**:
The actual net USD-equivalent value confirmed on-chain (truncated downward to cents) or verified off-platform by the Teacher, which strictly governs wallet crediting regardless of the Top-Up Order's expected amount.
_Avoid_: Expected amount, order amount, claimed amount

**TXID Submission**:
A student-submitted on-chain transaction hash (`0x...`) attached to a Top-Up Order for automated verification.
_Avoid_: Manual claim, receipt upload, payment proof

**Payment Claim**:
A student-reported payment notice submitted on a Top-Up Order when no on-chain transaction hash exists (such as off-chain internal exchange transfers or manual transfer flows), queued for Teacher verification; also referred to as a **Manual Deposit Claim**.
_Avoid_: TXID submission, crypto verification, auto-credit

**Unclaimed Deposit**:
The UI label for an **Unasserted Deposit** — an on-chain transfer detected at a Tenant's Deposit Address that has not yet been linked to a Student's TXID Submission, held in review without guessing ownership by amount.
_Avoid_: Anonymous payment, orphan transfer, auto-matched deposit

**Unasserted Deposit**:
The canonical backend and domain term (surfaced in the UI as **Unclaimed Deposit**) for an on-chain transfer detected at a Tenant's Deposit Address (receiving address) prior to being linked to a Student's TXID Submission.
_Avoid_: Anonymous payment, orphan transfer, auto-matched deposit

**Dust Deposit**:
An incoming on-chain transfer below the platform dust threshold that is ignored without crediting or entering the review queue.
_Avoid_: Micro-topup, small deposit, underpayment

**Refund Request**:
The UI term for a student-initiated withdrawal of Available Balance (modeled in backend services and records as a **Payout**), requiring email confirmation before reserving funds and manual Teacher transfer to the Student's specified destination.
_Avoid_: Cashout, chargeback, automatic withdrawal, deposit reversal
