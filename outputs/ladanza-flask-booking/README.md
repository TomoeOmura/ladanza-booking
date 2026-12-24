# La Danza Flask予約システム

La Danza Dance Studioの予約画面・講師別予約枠管理・Googleカレンダー連携を提供するFlaskアプリです。

## 予約ルール

- 講師：大村 尊、大村 友恵、廣瀬 裕貴
- 管理画面ではサロン、チャーター、テーマパークダンスの予約枠を別々に設定します。毎週の曜日・時間と日付指定の両方に対応し、お客様は担当講師を選択しません。
- 通常メニュー：個人レッスン60分・30分、初心者パック30分、初級パック30分、サロン、チャーター30分、テーマパークダンス60分
- LINE友だち追加専用メニュー：無料体験20分（電話番号ごとに1回）
- 3名の講師は、同じ時刻に別々の予約を受けられます。
- 同じ講師の時間が重なる予約は受け付けません。
- サロンは同じ回に10名、チャーターは同じ回に6名、テーマパークダンスは同じ回に15名まで受け付けます。
- テーマパークダンスは管理画面で開始時刻を1個選ぶと、その時刻から60分の予約枠になります。
- GoogleカレンダーはLa Danza共通の1個を使用します。アプリが作成する予定には担当講師情報を付け、講師別に重複を判定します。
- 講師情報が付いていないGoogleカレンダー予定は、スタジオ全体の休業・使用不可時間として全講師を停止します。

## 安全上の変更

- API接続に失敗した場合、架空の予約枠は表示しません。
- 管理パスワードに既定値はありません。
- 予約確認用tokenと二重送信防止キーは、Googleカレンダーの非公開項目へハッシュ化して保存します。
- 同意日時と予約元（`website` / `line`）を保存します。
- 空き状況・グループ残席・予約確認・キャンセルはGoogleカレンダーを基準に処理します。
- 受付時間などの管理設定もGoogleカレンダーの非公開項目へ圧縮して保存します。
- Google認証JSONはGitHubへ保存しません。

## 必須の環境変数

```env
GOOGLE_CREDENTIALS_FILE=/etc/secrets/credentials.json
GOOGLE_CALENDAR_ID=La Danza共通カレンダーID
PUBLIC_URL=https://公開するRender URL
ADMIN_TOKEN=十分に長い管理パスワード
LINE_CHANNEL_ACCESS_TOKEN=LINE Messaging APIのチャネルアクセストークン
LINE_ADMIN_USER_ID=通知先となる管理者のLINEユーザーID
```

`ADMIN_TOKEN`、LINEのチャネルアクセストークン、管理者ユーザーIDは、チャット、GitHub、メールへ貼り付けないでください。

## Google Cloud / Googleカレンダー

1. Google Calendar APIを有効にします。
2. 予約専用サービスアカウントの新しいJSON鍵を作成します。
3. La Danza共通カレンダーをサービスアカウントへ「予定の変更」権限で共有します。
4. RenderのSecret Fileとして `/etc/secrets/credentials.json` に設定します。
5. 漏えいした可能性のある旧鍵をGoogle Cloud Consoleで無効化・削除します。

## Render

- Root Directory：`outputs/ladanza-flask-booking`
- Build Command：`pip install -r requirements.txt`
- Start Command：`gunicorn main:app`
- Health Check Path：`/health`

Renderの対象サービスで「Environment」を開き、`LINE_CHANNEL_ACCESS_TOKEN`と
`LINE_ADMIN_USER_ID`をSecretとして追加します。Messaging APIチャネルにはプッシュ
メッセージを送信できるチャネルアクセストークンを設定し、通知先には管理者本人の
ユーザーIDを設定してください。どちらかが未設定の場合は通知を省略しますが、予約と
Googleカレンダー登録は通常どおり完了します。

予約情報と管理設定はGoogleカレンダーへ保存するため、Renderの永続ディスクと有料インスタンスは不要です。無料インスタンスは15分間アクセスがないと休止し、次回の初回表示に時間がかかる場合があります。

## 導線

- ホームページ：`https://公開URL/?source=website`
- 公式LINE：`https://公開URL/?source=line`
- 公式LINEの予約確認：`https://公開URL/reservation-lookup`
- 管理画面：`https://公開URL/admin`

## 日付別の予約確認（2026年10月24日追加）

- 管理画面にログインすると「当日の予約」を表示します。前日・翌日・今日・日付入力で切り替え、講師やメニューで絞り込めます。
- Googleカレンダーを直接読み取り、お客様名、時間、メニュー、担当講師、予約番号を表示します。カレンダーに直接追加した予定も区別して表示します。
- キャンセル済み予約は件数を表示し、「キャンセルも表示」で一覧に含められます。日時は日本時間です。
- 「再読み込み」で最新の状況を確認できます。取得に失敗した場合はエラーを表示し、予約が0件とは表示しません。
- 一覧は閲覧専用です。「予約枠の設定」から既存の受付時間設定へ切り替えられます。
- `GET /api/admin/bookings?date=YYYY-MM-DD` は既存の管理認証が必要です。レスポンスは保存・キャッシュを禁止し、認証用の情報や連絡先を返しません。

## チャーターの開催日（2026年10月24日修正）

- チャーターは毎月第1木曜日のみです。時間帯は既存の木曜日設定を使用します。
- 第1木曜日の休講・時間変更は日付指定で設定できます。第1木曜日以外は日付指定があっても受付不可です。
- 公開空き枠と予約確定APIの両方で開催日を検証します。既存の予約は自動キャンセルしません。

## ローカル確認

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python main.py
```

## API

- `GET /api/slots?instructor=大村%20尊&menu=個人レッスン%2060分`
- `POST /api/bookings`
- `GET /api/reservations/<token>`
- `POST /api/reservations/<token>/cancel`
- `POST /api/reservations/lookup`
- `POST /api/reservations/lookup/cancel`
- `GET /api/admin/settings`
- `PUT /api/admin/settings`

更新日：2026年9月1日


## 社会人サークル（2026年10月14日追加）

- 第2・第4水曜日19:30〜20:30、定員10名。初回1,000円／通常1,500円を予約画面に表示します。料金の自動決済は行いません。
- 2026年10月14日以降の開催日を自動計算します。第1・第3・第5水曜日には通常枠を出しません。
- 管理画面の「社会人サークル」で開始時刻と日付指定を管理できます。日付指定は通常開催日より優先され、休講（空の枠）・振替を設定できます。
- 既存設定に社会人サークルがなくても、新しいメニューと通常枠のみ補完します。他の予約枠は保持します。

### 管理画面の月カレンダー・時間帯入力（2026-10-24）

- 「予約カレンダー」に月の予約件数・カレンダー予定件数・空き状況を表示。日付を選ぶと予約一覧と講師別の空き時間を確認できます。空き時間は公開予約と同じ競合・定員の判定を使用します。個人レッスンは30分メニュー基準です。
- 予約枠は開始〜終了の時間帯で入力。既存の30分枠と日付別設定をそのまま読み書きします。社会人サークルとテーマパークダンスは従来どおり開始時刻を保存し、終了はメニューの所要時間から表示します。
- 「繰り返し」の曜日ごとに毎週／毎月第1〜第5／第1・第3／第2・第4を設定できます。`recurrence_rules[resource][weekday]` は1〜5の週番号配列で、未指定は毎週。日付別設定が優先します。チャーターの第1木曜制限とサークルの第2・第4水曜の既存ルールは維持します。
- 保存前に変更前後を確認。失敗時は入力を保持します。設定GETの `revision` をPUTに添え、他画面で更新された場合は409で上書きを防ぎます。旧画面からの保存では新しい繰り返し設定を保持します。
- 管理API: `GET /api/admin/month?month=YYYY-MM`、`GET /api/admin/bookings?date=YYYY-MM-DD`。管理トークンが必須でキャッシュ不可。月APIは顧客氏名を返しません。

検証: `python -m unittest -q`。画面操作テストは開発用に `jsdom` をインストールした環境で `node tests/admin-ui.cjs`（本番依存には追加不要）。

## 電子チケット受付への予約人数連携

`GET /api/integrations/ticket/today` は、電子チケット側のサーバー署名がある場合のみ当日（Asia/Tokyo）の予約集計を返します。公開鍵 `ticket-integration-public.pem` は公開可能な検証用の鍵です。対になるRSA-2048 PKCS#8秘密鍵は電子チケットのSites秘密環境変数 `BOOKING_RECEPTION_PRIVATE_KEY` にのみ保存します。予約アプリやGitには秘密鍵を置きません。

署名対象は `GET\n/api/integrations/ticket/today\n<UNIX秒>`、RSA-SHA256/PKCS#1 v1.5。`X-LaDanza-Timestamp` と `X-LaDanza-Signature`（base64url、パディングなし）を使い、有効期限60秒・未来時刻許容10秒です。管理APIの権限は与えません。応答はno-storeで、氏名・電話番号・予約番号・カレンダーIDなどは返しません。

当日開始、予約アプリ経由、取消／透明イベントを除く予約が対象です。予約者数は正規化した氏名＋電話番号ハッシュで重複を除きます。予約件数と延べ人数は別に返します。現在のフォームは1予約1名です。過去の複数人予約や本人情報の不足は人数不明とし、カレンダー読取失敗を0件で返さないでください。

停止・鍵更新時は公開鍵を交換してRenderへデプロイし、電子チケット側の秘密環境変数も更新してデプロイします。`python -m unittest -q` に署名、日付境界、取消、重複、個人情報の非返却、障害時の検証を含みます。

## お客様の予約確認と電話番号の訂正（2026年11月20日）

- 予約完了時と専用確認リンクを開いた時に、そのブラウザへ確認用token・予約番号・予約日時だけを保存します。氏名・電話番号は保存しません。`/reservation-lookup` の「このスマホの予約」は毎回サーバーから最新の日時・取消状況を取得し、通信失敗を予約なしと表示しません。
- 同じスマホでもLINE内ブラウザとSafari等は保存先が異なります。以前の予約は従来の電話番号検索を利用するか、専用確認リンクを開いて保存します。保存不可の場合は予約完了を維持し、リンクのコピー・保管を案内します。一覧から外しても予約は取り消されません。
- 電話番号の全角数字・ハイフン等を正規化し、文字の混入や桁数不一致を検出します。予約確定の前に氏名・電話番号・予約日時を確認する画面を追加しました。
- 管理画面の各予約に「電話番号の修正・確認リンク再発行」を追加。スタッフが本人と予約を確認したうえで電話番号を訂正し、専用リンクをご本人へ手動で案内します。`GET/POST /api/admin/bookings/<event_id>/recovery` は既存の管理者認証が必須です。書き込みはCalendarのETagを使い、他の更新と競合した場合は409で止めます。
- 確認リンクを再発行しても、元の予約完了リンクは無効にしません。再発行リンクは最新のものだけ有効です。予約日時・定員・取消状況・その他のカレンダー項目は保持します。
- LINEアカウントとの本人連携・お客様へのLINE自動送信はこの段階では追加していません。現在の公式LINEの予約確認URLはそのまま利用できます。

検証：`python -m unittest -q`、`node tests/admin-ui.cjs`、`node tests/reservation-ui.cjs`（後者2つは開発用jsdomが必要）。実際の予約データを書き換えず、電話番号の誤入力、保存不可、再読込、通信失敗、訂正・再発行・競合を検証します。


## LINEトーク内の予約日程選択（2026-12-24）

公式LINEの「レッスン予約」から、メニュー → 講師（個人レッスンのみ）→ 日付 → 時間をFlex Messageで選べます。日付と時間は2列のボタンで表示し、14件を超える場合は横に送れるカードに分けます。サロンなどは残席も表示します。

選択後はLINE内で既存の予約フォームを開き、お名前・電話番号・プライバシーへの同意を入力して確認画面から確定します。トークで日付や時間を押すだけでは予約は作成しません。フォームでも最新の空き状況を取り直し、満席・休業・講師の予定変更を反映します。予約枠の判定は `/api/slots` と共通です。

### 接続設定

1. Renderの既存サービスで、ラダンツァ公式LINEの `LINE_CHANNEL_SECRET` と `LINE_CHANNEL_ACCESS_TOKEN` を環境変数に設定します。シークレットやトークンをGitHub・チャット・HTMLに記載しないでください。
2. `PUBLIC_URL=https://ladanza-booking.onrender.com` を確認します。LINE予約リンクにはHTTPSを使用します。
3. `LINE_BOOKING_ENABLED=false` のまま、管理者用 `GET /api/admin/line-booking/status?verify=1`（既存の `X-Admin-Token` 認証）で `account_verified: true` を確認します。接続先はラダンツァ `@232hclqj` に限定しています。値そのものは返しません。
4. LINE DevelopersのMessaging API設定でWebhook URLを `https://ladanza-booking.onrender.com/line/webhook` に設定して検証します。既存Webhookがある場合は用途を確認してから切り替えます。別の予約サービスを使用中の場合は、無確認で上書きしないでください。
5. `LINE_BOOKING_ENABLED=true` に変更し、Webhookを有効にします。LINE Official Account Managerで「レッスン予約」に一致する既存の自動応答があれば、このキーワードだけ二重返信にならないよう設定します。
6. リッチメニューの「レッスン予約」のアクションをテキスト `レッスン予約` に変更します。スタッフのLINEで日程・時間・入力フォームへの引継ぎを確認してください。

Webhookは署名を検証してから処理し、通常の会話・グループ・別機能のpostbackには応答しません。利用者の名前や電話番号はWebhookで収集しません。空き状況を取得できない場合は再操作を案内します。受信済みイベントの短期キャッシュはプロセス単位であり、再起動や複数ワーカー間の重複排除はLINEの一度だけ使えるreply tokenに依存します。Webhookから予約を作成しないため、再送による予約重複は発生しません。

停止する場合は `LINE_BOOKING_ENABLED=false` に戻し、リッチメニューを既存の `https://ladanza-booking.onrender.com/?source=line` へのリンクに戻してください。

### 検証

```sh
python -m unittest -q
node tests/line-booking-ui.cjs
node tests/reservation-ui.cjs
node tests/admin-ui.cjs
```

JavaScriptテストには `jsdom` が必要です。自動テストではLINE・カレンダーへの書込みを行いません。本番のLINE表示・Webhook接続設定は別途確認が必要です。

参考（2026-12-24確認）:
- https://developers.line.biz/ja/docs/messaging-api/using-flex-messages/
- https://developers.line.biz/ja/docs/messaging-api/verify-webhook-signature/
- https://developers.line.biz/ja/reference/messaging-api/
