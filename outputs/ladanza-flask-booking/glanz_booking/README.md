# Glänz LINE booking

Separate Flask blueprint at `/glanz`, hosted on the existing Render service. No new paid service is required by this implementation. The La Danza routes and booking rules are unchanged.

## Account and storage

The LINE module verifies `@145eaybu`, uses its own `GLANZ_LINE_CHANNEL_SECRET`, `GLANZ_LINE_CHANNEL_ACCESS_TOKEN` and `GLANZ_LINE_BOOKING_ENABLED` flag. It never falls back to the La Danza token or secret. `GLANZ_PUBLIC_URL` defaults to `https://ladanza-booking.onrender.com/glanz`.

`GLANZ_CALENDAR_ID` must be a different calendar from `GOOGLE_CALENDAR_ID`. The existing service account needs write permission for it. Booking state is compressed into private, transparent Calendar events. Payloads larger than 6,000 characters use immutable chunks and a small manifest: all chunks are saved and read back before the manifest's ETag conditional update. Readers verify every chunk and the complete payload. This avoids Calendar's observed 8,192-character description truncation while retaining atomic capacity and cancellation changes across workers and retries. Existing single-event states remain readable. Old chunks are retained so in-flight readers keep a consistent snapshot. Calendar booking events are a display projection; `/glanz/admin` is authoritative if that projection temporarily fails. The admin “カレンダーに反映” action retries projections without creating duplicate reservations.

Admin requests require a bearer token matching `GLANZ_ADMIN_TOKEN`, or the existing `ADMIN_TOKEN` when no separate token is configured. No credentials or customer data belong in Git.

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
5. Set webhook to `/glanz/line/webhook`, switch the existing rich-menu text actions to the new receiver, verify LINE cards, real Calendar capacity/cancellation, and existing customer links. Preserve the old subscription until this verification and customer-link delivery are complete.
6. Obtain action-time confirmation before the irreversible Pochico termination. Pochico becomes unavailable immediately on termination; do not use termination as the initial cutover action.

The booking state has a conservative size limit and fails closed when it needs archival. Admin slot creation and closure are provided; cancellation is soft and retains audit data. The system does not send scheduled reminders (none were configured in the source). Existing Pochico legacy cancellation links do not automatically redirect to the replacement.

Sources: Pochico owner admin read 2026-12-24; Google Calendar conditional modification documentation https://developers.google.com/workspace/calendar/api/guides/version-resources ; LINE provider-specific identity documentation https://developers.line.biz/ja/docs/messaging-api/getting-user-ids/ .
