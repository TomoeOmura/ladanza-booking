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
- カレンダー画面から予約と空き時間を確認できます。2026年12月25日追加の「予約管理」一覧表では、予約の追加・変更・キャンセルにも対応します。「予約枠の設定」から受付時間を設定できます。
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
- Webフォームでの予約は従来の電話番号検索と専用確認リンクを利用できます。LINEトーク内で確定した予約は、完了メッセージの「予約確認・キャンセル」を利用します（下記参照）。

検証：`python -m unittest -q`、`node tests/admin-ui.cjs`、`node tests/reservation-ui.cjs`（後者2つは開発用jsdomが必要）。実際の予約データを書き換えず、電話番号の誤入力、保存不可、再読込、通信失敗、訂正・再発行・競合を検証します。


## LINEトーク内の予約日程選択（2026-12-24）

公式LINEの「レッスン予約」から、最初に「大村 尊先生」「大村 友恵先生」「廣瀬 裕貴先生」「サロン」「チャーター」「テーマパークダンス」「社会人サークル」を表示します。先生を選ぶとレッスン内容 → 日付 → 時間、サロンなどを選ぶと日付 → 時間をFlex Messageで選べます。日付と時間は2列のボタンで表示し、14件を超える場合は横に送れるカードに分けます。サロンなどは残席も表示します。変更前のトークに残るレッスン選択ボタンも引き続き使えます。

時間を選ぶと、予約内容とLINEの表示名、1名分の予約であること、個人情報の取り扱いへのリンクを表示します。「確定」を押すと、名前・電話番号の入力なしでLINEトーク内の予約が完了します。名前はLINE Messaging APIのプロフィールから取得します。本名と異なる場合も表示名で登録され、電話番号は取得しません。完了メッセージの「予約確認・キャンセル」とリッチメニューの「予約確認」は、トーク内の予約カードを開きます。「この予約をWebで確認」から従来の専用リンクも開けます。電話番号での予約検索には表示されません。

日付・時間の選択だけでは予約は作成しません。確定時はWebフォームと共通の登録処理で、満席・休業・講師予定・過去日時を再検証します。Webフォームの電話番号必須条件は維持し、JSONで `source=line` を指定しても入力は省略できません。旧カードのフォームリンクも利用できます。無料体験20分は電話番号による利用回数確認を維持するため専用フォームのみです。

### 接続設定

1. Renderの既存サービスで、ラダンツァ公式LINEの `LINE_CHANNEL_SECRET` と `LINE_CHANNEL_ACCESS_TOKEN` を環境変数に設定します。シークレットやトークンをGitHub・チャット・HTMLに記載しないでください。
2. `PUBLIC_URL=https://ladanza-booking.onrender.com` を確認します。LINE予約リンクにはHTTPSを使用します。
3. `LINE_BOOKING_ENABLED=false` のまま、管理者用 `GET /api/admin/line-booking/status?verify=1`（既存の `X-Admin-Token` 認証）で `account_verified: true` を確認します。接続先はラダンツァ `@232hclqj` に限定しています。値そのものは返しません。
4. LINE DevelopersのMessaging API設定でWebhook URLを `https://ladanza-booking.onrender.com/line/webhook` に設定して検証します。既存Webhookがある場合は用途を確認してから切り替えます。別の予約サービスを使用中の場合は、無確認で上書きしないでください。
5. `LINE_BOOKING_ENABLED=true` に変更し、Webhookを有効にします。LINE Official Account Managerで「レッスン予約」に一致する既存の自動応答があれば、このキーワードだけ二重返信にならないよう設定します。
6. リッチメニューの「レッスン予約」のアクションをテキスト `レッスン予約` に変更します。スタッフのLINEで先生・メニュー・日時と表示名の確認カードを確認してください。実際に「確定」を押すと本番の予約が登録されます。

Webhookは署名と送信先アカウントを検証してから処理し、通常の会話・グループ・別機能のpostbackには応答しません。確定ボタンはLINEユーザー、メニュー、講師、日時とランダム値に署名を付け、別ユーザーや改変した選択には使えません。プロフィール取得失敗時は架空の氏名を使わず再操作を案内します。

同じ確定ボタンからは同じCalendarイベントIDを作るため、再送・二度押し・再起動後の再操作で予約は追加されません。カレンダーにはLINEユーザーIDそのものではなく鍵付きハッシュとランダム値を保存します。同じ利用者が同一メニュー・講師・日時の新しい確認カードを開いた場合も、既存の有効な予約を返します。キャンセル済みの確定ボタンは予約を復活させません。新たな日程選択からの再予約は可能です。通信結果が不明なときは同じ確定内容で再確認し、成功を確認できない状態で完了と表示しません。異なる利用者からの同時予約に対する全体の定員判定は既存のCalendar照会・登録方式です。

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



## ラダンツァのスタッフ予約管理（2026年12月25日）

`/admin` は「予約管理」の一覧表から開きます。日付・開始時間・先生／サロン・予約者名・受付状況・予約人数／定員・詳細を横並びで表示し、空き枠と予約済みの枠を同じ表に並べます。期間（最大62日）、先生・サロン、お名前、空き状況、キャンセル表示で絞り込み、10／25／50／100件のページ切り替えと日時順の並べ替えができます。スマートフォンでは横にスクロールでき、日付と詳細ボタンを固定します。既存の予約カレンダー、日付指定・曜日の繰り返しによる予約枠設定も使えます。

管理者は従来の管理パスワードでログインします。「スタッフの設定」から名前とログインIDを登録すると、本人専用の初回設定リンクを発行できます。リンクは7日間有効で、本人がパスワードを設定すると一度だけ有効化されます。再発行すると以前のリンクは使えません。リンクは本人にだけ伝えてください。パスワードは10文字以上で、保存するのはWerkzeugで作成したハッシュだけです。既に利用中のアカウントは招待の再発行で無効化できません。

スタッフは各自の携帯で `/admin` の「スタッフ」を選び、個別IDとパスワードでログインします。全員が全先生・サロンの予約確認、電話・口頭の予約追加、日時・名前・人数・メモの変更、キャンセル、予約枠設定を行えます。アカウント発行・停止は管理者が行います。ログインは最大12時間、認証情報をページのメモリーにだけ保持し、ログアウトすると顧客情報も消します。停止・パスワード変更後は古いログインを受け付けません。Glänzのアカウント・セッションとは分離しています。

予約は既存のLa Danza Googleカレンダーへ保存します。スタッフが追加したグループ予約の人数は、LINE／Web受付の残席計算にも反映します。長い個人レッスンは重なる時間帯を使用中として表示します。予約の編集ではGoogle CalendarのETagを必須とし、他の画面の変更・キャンセルを上書きしません。予約番号、既存の予約確認リンク、検証済みのLINE利用者情報を保持し、スタッフの最終操作名と日時を記録します。お客様へのメッセージは自動送信しません。

Calendarへの予約追加とスタッフ編集は同じファイルロックで直列化します（Renderの単一インスタンス、同一ホストの複数ワーカーに対応）。複数インスタンスへ増やす場合は分散ロックへの変更が必要です。予約枠設定の保存も同じロックで保護し、読み込み時の設定リビジョンを照合します。スタッフアカウントは専用の非公開・透明Calendar設定レコードに圧縮して保存し、比較更新と保存結果の完全一致を確認します。認証／予約の設定を互いに上書きしません。

公開練習画面は `/admin/practice`、全幅は `/admin?demo=1` です。架空のデータだけをページ内で使い、管理APIへの通信を行いません。予約追加・変更・キャンセル、絞り込み、ページ切り替え、予約枠の入力、スタッフ設定を練習できます。再読み込みで元に戻ります。

検証：`python -m pytest -q`、`node tests/admin-ui.cjs`、`node tests/ladanza-desk-ui.cjs`。認証・店舗分離・失効、招待の一回利用／期限／再発行、権限、複数名の残席計算、既存リンク保持、長いレッスン、競合更新、外部予定、入力検証、ページ切り替え、モバイル用構造、練習画面の通信分離を確認します。実際の顧客予約はテストで作成・変更しません。


## ラダンツァのLINE予約確認カード（2026年12月25日）

「予約確認」「予約を確認」「[予約を確認]」に対し、検証済みLINE利用者の今後の予約だけをGoogleカレンダーから取得し、予約中○件目・日時・先生またはサロン名・人数・赤いキャンセルボタンをFlex Messageで返します。10件ごとにページ分けし、前後のページへ移動できます。新しい予約完了カードにもトーク内の予約確認ボタンを設けます。

キャンセルは内容表示→確定の2段階です。LINE利用者・予約ID・更新状態に結び付いた確認を使い、他人のボタン、スタッフ編集後の古い確認、開始時刻を過ぎた予約では取り消しません。Google CalendarのETagと既存の排他制御を使用し、再送で二重処理せず、専用Web確認リンクを保持します。

既存のLINE予約も保存済みのline_user_hashで表示できます。Web／電話・スタッフ予約にLINE情報がない場合、同じ名前という理由で自動的に結び付けません。その場合は従来のWeb確認画面へ案内します。カレンダーの取得失敗を「予約なし」と表示しません。

LINE Official Account Managerではリッチメニューのテキスト「予約確認」を使い、同名の応答メッセージは短い処理中の案内にします。古い専用リンクを探す案内と混在させないでください。新規のアクセストークンやWebhook切り替えは不要です。

## 「La Danza 予約用」への保存先変更（2026年12月25日）

`calendar_transfer.py` はサーバーでのみ実行する移行コマンドです。既存のGoogle認証を使い、秘密情報や予約の内容をログに出しません。移動先の正確な名前を照合し、La Danzaのアプリ予約・予約枠設定・スタッフアカウントだけを対象にします。イベントID、LINE連携情報、予約確認・キャンセル用情報をコピー先から読み直して完全一致を確認した後、保存先を切り替えます。旧カレンダーの対象予定はETagで更新競合を確認して通常の削除を行います（完全削除ではありません）。無関係な手入力予定は移さず、引き続き空き状況の判定に含めます。Glanzのカレンダーは対象外です。

導入手順（既存の予約サーバー1台で実施）：

1. 移動先を既存の予約サービスアカウントに「すべての予定の詳細の変更や表示」で共有します。
2. このコードを先にデプロイします。`LADANZA_CALENDAR_ROUTING` が未設定なら保存先は変わりません。
3. Start Commandを `python calendar_transfer.py --destination <移動先カレンダーID> && LADANZA_CALENDAR_ROUTING=true gunicorn main:app` に変更し、デプロイ完了を確認します。コマンドは読み取り専用で件数・競合数だけを表示します。競合があれば作業を止め、既存の予定を上書きしないでください。
4. 旧ワーカーも切り替え処理に対応したことを確認してから、先頭コマンドに `--apply` を追加してデプロイします。切り替え中は新規登録・変更を一時的に止め、すべてのコピーを確認してから受付を再開します。失敗時は元の予約を保持し、不完全な切り替えを成功として扱いません。
5. `state=active`、`source_retained=0`、Googleカレンダー上の対象予約を確認後、Start Commandを `LADANZA_CALENDAR_ROUTING=required gunicorn main:app` にします。移行コマンドの毎回実行を終了し、接続レコードが消えた場合に旧カレンダーへ書き戻さない設定にします。

`GOOGLE_CALENDAR_ID` は移動元を維持してください。そこにある透明の接続設定レコードの非公開拡張プロパティが移動先を指定します。このレコード自体の表示権限は移動元の既存ACLを継承し、個人情報・資格情報は含みません。移動元が `writerWithoutPrivateAccess` 権限でも動作し、共有権限を追加変更する必要はありません。移行後にフラグを外したり旧版へ戻したりすると旧カレンダーを参照してしまうため、単純な設定・コードの巻き戻しはしないでください。移行コマンドの再実行は同一の移動先に限り可能です。途中で人が変更した予定、内容を検証できない削除済みコピー、同じIDの別予定があれば自動で上書きせず停止します。`source_retained` がある場合は手動変更を確認してから整理してください。

検証は `python -m pytest -q`。移行・再実行・通信断・競合更新、LINEの予約一覧とキャンセル、設定保持、手入力の休業予定、接続レコード欠落時の停止を合成データで確認します。


## La Danza staff desk parity (2026-12-25)

`/admin` now uses the same Reservation / Slots / Settings navigation and bulk weekday editor as the Glanz desk. The Calendar-backed La Danza staff accounts and booking records remain separate from Glanz. The burgundy theme and La Danza menus remain intact.

- Staff can preview monthly bulk entries on a calendar, exclude dates, and load the last ten weekday patterns per instructor. Preview does not write. Saving requires the settings revision shown in the preview. Existing reservations, stopped slots, date-level closures, and published salon/charter conflicts are preserved.
- Individual slots can be added or stopped/reopened in the slot details. Group slots keep per-slot duration/capacity/fee/note in the existing Calendar settings record; public availability, LINE booking, and staff booking read the same settings. Stopping a slot leaves existing customer events untouched.
- Advanced recurring schedules and the existing reservation calendar are available under Settings. The new-password confirmation matches Glanz.
- `/admin?demo=1` runs the complete flow locally in the page without sending reservations or settings to external services.

Validation: `python -m pytest test_ladanza_staff.py test_main.py test_ladanza_reservation_cards.py test_line_booking.py test_google_calendar.py test_calendar_transfer.py -q`; `NODE_PATH=... node tests/ladanza-parity-ui.cjs`; existing `tests/admin-ui.cjs`. Production validation must use the practice page for writes.
