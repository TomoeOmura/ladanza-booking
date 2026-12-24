# Glänz LINE booking

Separate Flask blueprint at `/glanz`, hosted on the existing Render service. No new paid service is required by this implementation. The La Danza routes and booking rules are unchanged.

## Account and storage

The LINE module verifies `@145eaybu`, uses its own `GLANZ_LINE_CHANNEL_SECRET`, `GLANZ_LINE_CHANNEL_ACCESS_TOKEN` and `GLANZ_LINE_BOOKING_ENABLED` flag. It never falls back to the La Danza token or secret. `GLANZ_PUBLIC_URL` defaults to `https://ladanza-booking.onrender.com/glanz`.

`GLANZ_CALENDAR_ID` must be a different calendar from `GOOGLE_CALENDAR_ID`. The existing service account needs write permission for it. Booking state is compressed into private, transparent Calendar events. Payloads larger than 6,000 characters use immutable chunks and a small manifest: all chunks are saved and read back before the manifest's ETag conditional update. Readers verify every chunk and the complete payload. This avoids Calendar's observed 8,192-character description truncation while retaining atomic capacity and cancellation changes across workers and retries. Existing single-event states remain readable. Old chunks are retained so in-flight readers keep a consistent snapshot. Calendar booking events are a display projection; `/glanz/admin` is authoritative if that projection temporarily fails. The admin “カレンダーに反映” action retries projections without creating duplicate reservations.

Admin requests require a bearer token matching `GLANZ_ADMIN_TOKEN`, or the existing `ADMIN_TOKEN` when no separate token is configured. No credentials or customer data belong in Git.

## Staff management (2026-12-24)

`/glanz/admin` provides responsive reservation cards, date navigation, upcoming reservations, teacher/salon filtering and customer-name search. Staff can add telephone/walk-in reservations, change an existing booking's slot/name/party size/memo, cancel it, and create or stop explicit booking slots. Every staff account created in the UI is a reception account with access to **all teachers and the salon**, as requested by the owner. Account issuance and migration/connection maintenance remain owner operations; the UI does not expose teacher-specific or view-only role choices. The underlying authorization checks retain support for those roles, but no restricted accounts are automatically created.

Owner login keeps the existing management password. Individual staff logins use a unique ID and password of at least 10 characters. Werkzeug's password hashing and ItsDangerous timed signatures are used; passwords are never saved in plaintext. Staff sessions last at most 12 hours, are kept only in page memory, and are invalidated by disabling/resetting an account or changing its version. The login endpoint has a bounded per-worker 10-attempt/10-minute throttle. Staff accounts are retained when the owner repeats a pre-launch reservation import. No live staff account is created by deployment.

Desk booking writes stay disabled until `GLANZ_LINE_BOOKING_ENABLED=true`, preventing changes in the replacement system while Pochico is still authoritative. Creating a booking uses a retry ID to prevent duplicate clicks. Edits use the current booking version; capacity and current staff authorization are rechecked inside the Calendar compare-and-swap transaction. Failed moves retain the original booking. Existing booking IDs, private links, verified LINE ownership and Calendar event IDs remain stable. The latest 20 staff changes per booking include the acting staff member and before/after values. Customer cancellations also advance the booking version so a stale staff edit cannot overwrite them. New desk bookings can be linked to LINE only through the intended customer's private link, never by name matching.

Calendar projections update the name, date, party size and staff memo while retaining other notes. Projection failure does not roll back a saved booking and is shown to the operator. Manual sync processes four bookings per request to fit the server request timeout. Staff changes do not send customer messages automatically.

`/glanz/practice` embeds the same screen at smartphone width. `?demo=1` uses synthetic in-memory reservations only, never calls a booking API, needs no password and resets on reload. Only this demo document may be framed by the same origin; normal admin pages retain `X-Frame-Options: DENY`.

Validation: `python -m unittest discover -p 'test_*.py'`; `node tests/glanz-ui.cjs`; `node tests/glanz-staff-ui.cjs` with jsdom in the test environment. Password/session references: https://werkzeug.palletsprojects.com/en/stable/utils/#werkzeug.security.generate_password_hash and https://itsdangerous.palletsprojects.com/en/stable/timed/ (checked 2026-12-24).

## Monthly lesson availability (2026-12-24)

In the 予約枠 tab, **1か月の受付日を登録** opens a month calendar for one teacher. Select individual dates or whole weekdays, apply a common start/end time, and optionally adjust the hours for each selected day. A separate review lists all selected dates, hours and the count of new/existing 30-minute slots before saving. This creates availability, not customer reservations.

`POST /glanz/api/admin/lesson-days` accepts one month and up to 31 distinct days. The server validates dates, future times, half-hour boundaries and teacher access. All slots are added in one compare-and-swap transaction. Existing slots (including closed slots and notes) and bookings are preserved; repeats add no duplicates. One full month may contain more than the older 500-slot form limit. Newly created slot IDs are retained across the final pre-launch Pochico import, including any later staff stop settings. Staff can prepare availability while customer/desk booking writes remain disabled. The practice adapter implements the same calendar flow entirely in memory.

Validation includes `python -m unittest test_glanz_lesson_days` and `node tests/glanz-lesson-days-ui.cjs` in addition to the existing suites.

## Customer flow

`[予約を希望]` (existing rich menu), `予約`, `予約する` and `レッスン予約` open teacher/salon cards. Teacher selection directly opens the published dates, then time and confirmation. Display-name booking is for one person, with no phone entry. A signed confirmation is bound to the LINE user and selection. Repeated confirmation returns the existing result; an old cancelled confirmation cannot recreate a booking.

`[予約を確認]` and `予約確認` show white reservation cards with the date, menu, name, party size and a red cancellation button. Ten reservations are shown per carousel page; previous/next controls retain access to the complete list. Cancellation is confirmed inside LINE, is bound to the exact user and reservation, and retains deadline/capacity rules. Cards show both new and verified imported reservations. Existing Pochico records are never linked using a display-name match. The authenticated admin can verify the exact exported `L<bot ID>-<user ID>` against this bot and its LINE profile API, linking only exact successful identity matches. Unmatched records receive separate unguessable confirmation/cancellation URLs, distributed only to the intended customer. The private page can start a user-bound confirmation to add that single reservation to the current LINE account; it cannot reassign a previously linked reservation or claim other bookings belonging to the same old customer. Each URL can cancel that reservation without requiring a telephone number. A proxy booking's party size is counted and cancelled together.

Current verified rules (Pochico admin, 2026-12-24): Tomoe closes five hours before; Betto closes at 22:00 the previous day; salon customer cancellation closes at 22:00 the previous day. Other menus have no earlier deadline. Only imported or explicitly created slots are available. No inferred weekly availability is created.

## Migration and release gate

1. Export current Pochico booking CSV and slot rows, preserve settings and private backups. Use `migration.export_to_state` and `validate_import`; the occupied counts must match exactly.
2. Keep `GLANZ_LINE_BOOKING_ENABLED=false`. Configure the independent LINE credentials/calendar permission and verify account identity and Calendar persistence. Import the private JSON through the authenticated admin screen. Never publish the migration JSON to Git.
   If a pre-launch V1 import was truncated at 8,192 characters, retry the exact original file. Recovery requires the complete saved prefix to match that file and uses the current ETag; different files, newer formats and live intake cannot use this recovery path.
   While intake is disabled, the exact LINE text `グランツ接続確認` may receive a diagnostic reply without creating or changing reservations. Standby events never receive replies. The admin connection check shows only the last verified delivery time and whether this channel can reply; it stores no message text, user ID or reply token.
3. The optional Jan 9 correction reflects the owner's instruction: 2027-01-09 13:00–15:00, ¥5,000. It merges the two old salon slots into the 20-person slot, preserving the existing reservation. Proxy names and party sizes require the owner's explicit confirmation.
4. Stop the old booking intake, take a final CSV/slot export, reconcile the delta and refresh the import while disabled. The importer preserves existing private cancellation-link nonces. It refuses imports after opening or when non-Pochico reservations exist.
5. The webhook is `/glanz/line/webhook`. A connected Pochico Marketplace module currently keeps the primary channel in standby, so the replacement cannot reply yet. Complete preflight, staff practice and current-data reconciliation before proposing the cutover; do not report a live LINE reply or booking test as passed while standby.
6. Marketplace unlinking itself ends the Pochico contract. Obtain action-time confirmation before unlinking; do not terminate as an unannounced test. After the authorized switch, verify actual LINE cards, booking/cancellation, Calendar capacity and the owner's imported bookings, then send customer-specific links only with permission. Source: https://pochico.app/terms/ and https://developers.line.biz/ja/docs/partner-docs/module-technical-using-messaging-api/ (checked 2026-12-24).

The booking state has a conservative size limit and fails closed when it needs archival. Admin slot creation and closure are provided; cancellation is soft and retains audit data. The system does not send scheduled reminders (none were configured in the source). Existing Pochico legacy cancellation links do not automatically redirect to the replacement.

Sources: Pochico owner admin read 2026-12-24; Google Calendar conditional modification documentation https://developers.google.com/workspace/calendar/api/guides/version-resources ; LINE provider-specific identity documentation https://developers.line.biz/ja/docs/messaging-api/getting-user-ids/ .
