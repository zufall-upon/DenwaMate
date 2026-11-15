# ブラウザ操作・双方向音声PoC

> この追跡版では、個別の費用・会話内容などの私的な詳細を省略しています。元の記録は私的に保全し、上限・未反映・未確定の扱いは変更していません。

> 2026-11-15追記：本人は実サービス検証の継続を認め、累積API上限を30から35米ドルへ変更した。追加35ではなく、全過去・未確定・未反映・新規分を含む。過去の試験停止や個別許可は当時の経緯であり、現在の一律禁止や試験ごとの新たな許可要件ではない。引当を保った累積評価、現行source・対象経路に合う計画と公式観測の照合、対象相手・音声経路・停止と回収の確認は引き続き必要。以下の過去の記録はその時点の結果として読む。

<a id="private-proxy-prototype"></a>
## 非公開短文による代弁の試作

既存の公開着信画面、同一呼のRust受付・媒体境界と、アプリで先に結果を受けるResponses経路を使う。本人の指示は会話表示や発信者根拠へ直接追加しない。Rustは通話・generation・AI区間とrevisionを管理し、取消は古い解釈結果や未送出queueを失効させる。送信済みの外部処理や既送出音声の取消は保証できず、有人交代ではAIをfreezeする。指示済みの私的文は直近最大8件を当該通話のメモリにのみ保持し、取消後の審査では過去の指示を実行するためではなく、非公開事情を見分ける文脈としてLunaへ渡す。通常履歴や受付根拠には混ぜない。

この機能を選択したAI区間では、同じLive sessionに一度だけsidebandを接続し、その24 kHz反射音声だけを電話媒体へ渡す。primary音声を二重に流したり途中で戻したりしない。取消後はgateを閉じたまま次の外向け指示を送り、時刻付き反射PCM・非ゼロ長の出力文字・アプリ側VADから有界候補を作る。Lunaは現在の意思と候補文字を審査し、Rustは通話・owner・revision・候補・文字版を検証して承認PCMだけを送出直前まで管理する。gap、重複、文字不足、遅着や上限は候補単位に扱い、18秒内に送れなければ未送出と表示する。18秒後は、何らかの音声を送った場合も未審査の後続音声を自動解放せず、次の指示・終話・有人交代を選べる。媒体送出は聴取や相手の了承ではない。

[sideband仕様](https://developers.openai.com/api/reference/resources/live/sideband-websocket)は既存sessionへのattach、3秒replayと反射音声の時刻を定義するが、primary起源sessionへのattach成立や反射音声の実品質は未実証である。[primary仕様](https://developers.openai.com/api/reference/resources/live/primary-websocket)の音声には時刻がなく、文字には完了イベントがない。区間の時刻対応は文字の完全性、生成来歴、意味判断の正しさ、実聴取を保証しない。計画には追加接続1本と、指示判断・復帰審査共通の最大4回／出力1024を含め、各Responses呼出しの前に同じ永続leaseを取る。追加接続の仮の費用余裕1米ドルは公式価格や上限ではない。旧計画や既存受付の設定だけでは開始できず、現在の許可の範囲で現行source・対象経路の計画と新しい費用観測を照合する必要がある。指示はクラウドへ送られ得る。合成fixtureの通過は実AI・実Windows/Ubuntu・自然な受付や聴取の合格ではない。

### 開始から120秒の私的代弁技術試験

通常の接続後300秒の会話／usage420秒とは別に、ブラウザ発信者と私的指示に限定した単回試験を選べる。開始操作から予約・準備を含む100秒で媒体停止を要求し、残り20秒で終了を待つ。120秒でLive接続の中断を要求し、回収が間に合わない場合は`cleanup-unconfirmed`として終了し、台帳の予約を未完了のまま残す。台帳の保存を含む経過も終了画面に出し、遅れた場合は時間内回収と扱わない。OSやファイル保存、提供元の課金・終了を厳密に保証するものではない。

現行sourceで起動した専用サーバーに対し、既存の本人の累積台帳と認証を正規経路で利用する。保存済みの根拠・過去の仮定を減らさず、レビュー済みの計画入力を`python3 -B tools/plan_browser_trial.py --port <port> --plan <reviewed-private-plan.json> --private-proxy --technical-short`で登録し、同じ公式観測を公開`reconcile-budget`経路から再照合する。保存済み観測の再送は新たな公式観測ではなく、実際の観測者と再送者を偽らない。受付用managed Responsesの想定は私的Responses最大4回と別に残す。見込み・未反映・過去の仮定・他の予約・固定余裕の合計が累積35米ドル内で正規予約できない場合は開始しない。コマンド・cwdと回収操作は実行前に作業のoperationへ登録し、秘密や生台帳を出力・コピーしない。

公開画面でブラウザ発信者と私的指示、短い技術試験、必要な音声・利用確認を選び、設定と費用の一致を確認して一回だけ開始する。同じ通話で反射接続を観測し、指示Aを送り、発話要求後の反射PCM観測を待ってからAを取消し、指示Bを送り、審査後の「媒体へ送出」を観測して停止する。反射PCMの前後関係はローカル観測であって、内容や生成元の因果保証ではない。終了画面のsession・対象channel・PBX・usageと費用記録を回収する。attach失敗、時間切れ、未回収は失敗または未確認のまま保全し、同じ条件で自動再接続・無変更再試行しない。媒体送出を実聴取、相手の了承、受付保存や有人交代と混同しない。

開発用`tools/private_browser_short_trial.py`は同じ公開`/setup`・`/control`・`/external-caller`を駆動する別の単回レシピで、既存の日本語合成発信者fixtureを一回だけ送り、その後は無音にする。返答PCMは保存・再生せずに破棄し、A反射後の取消と同一call bindingのB送出を公開状態で観測する。開始の正確なコマンドとサーバー起動・回収を事前に作業のoperationへ登録し、価格・観測の期限、保存キー、sourceに結び付いた計画と累積予算を開始前に再確認する。専用サーバーのcwdは`/home/user/_dev/DenwaMate-mama-ux`で、例えば次は明示登録後だけ一度使う。既存receiptを上書きせず、別実行への自動再接続や自動再試行はしない。

```sh
DENWAMATE_PRIVATE=/home/user/_temp/DenwaMate DENWAMATE_RUNTIME=/home/user/_temp/DenwaMate/.sortie-env/runtime python3 -B tools/private_browser_short_trial.py --port 8768 --receipt /home/user/_temp/DenwaMate-mama-ux/runs/private-short-20261115-receipt.json --execute
```

結果ファイルには公開状態の限定項目だけを保存し、終了・費用記録が未確認なら成功にしない。これは合成入力による技術試験であり、本人・相手の自然な実通話、実聴取、相手の了承、確認保存、有人交代を証明しない。

### Trial33: parent browser recovery and an unpaid initial-page stop

- The parent recovered the browser-dependent cost observation. At `2026-11-14T07:43:07.768Z`, the ordinary dashboard displayed rounded `[非公開]` for Personal / Default project, all API sources, from 2026-10-14 through the current partial day. The raw observation and separate whole-second submission normalization are retained under `desktop-dots-automation/trial33-cost-observation*.json`. The first CSV export was interrupted by static-asset HTTP403; a normal fresh page restored the dashboard. No CSV precision or complete billing reflection is claimed.
- The owned finished WebUI was identified by PID1282645/start36902783/port8767 and observed idle audio/no call owner before normal shutdown. Its native termination was observed. The normal replacement is PID1377556/start37729329 with `trial33-server-owner-20261114.json`; the saved key was reused without reading its body. Public plan registration and aggregate reconciliation succeeded after correcting only timestamp precision. Historical stress remains the prior7860 Live seconds/870 Responses plus trial32's full420s/60-call scenario, now8280s/930calls. Trial32 actually observed34 Responses/299 usage seconds. Next30000 input/60calls, stop120s/12calls, and `[非公開]` reserve remain. Native comparison was `[非公開]/$30`; the rounded dashboard total is not a known final balance, and the risk allowance is not a provider upper bound.
- The exact one-shot trial33 runner was then invoked at `07:57:51.481Z` and exited2 at `07:57:52.055Z`. It stopped at `initial` with `original-app-microphone-not-confirmed`; API starts0, runner absent, and exactly one image plus the initial failure event. No Dots dialing, public setup, route, API, or recording started. Audio defaults remained restored. The original result and image000 remain unchanged; this is not a Live failure, a successful preflight, or a completed intake.
- The actual image is the ordinary idle Dots chat. The existing runner expects the default-mic settings page to be visible and does not open it itself. Independent Advisor evaluation recommended ordinary UI navigation plus the existing bounded unpaid-preflight continuation rather than a new trial boundary. [Advice/adoption and limits](/home/user/_temp/DenwaMate/logs/trial33-preflight-advice-20261114.md) distinguish advice from permission or Review.
- The continuation eligibility is extended only to this pristine trial33 and the existing trial21. API0, no activity/uncertainty, restored audio, current saved-key/budget-idle/count checks and exclusive `continuation-001` output remain mandatory; the microphone-page guard is unchanged. The original result collector now distinguishes this unsuccessful initial stop and a separately linked continuation. The affected nonbilling `--check-images` and `--check-stream-selection` passed with native exit0 (outer elapsed1.38s and0.21s). Constructor refusal/exclusive creation/original-byte preservation contrasts are included. Original-result collection and Review follow; any actual continuation needs a current source-bound plan after this runner change. The earlier canonical68 PASS remains evidence for the unchanged reception application, not proof of the new continuation or real intake quality.

### 第33回：費用照合待ち・実試行未開始

- 2026-11-14 07:10 UTC時点、既存の公開setup状態は`phase=finished`、保存キー状態`saved`、外部音声`idle`、27接続・pending 0・`allowed=false` / `unreflected_unknown`だった。所有記録の8767番サーバーはPID 1282645・start ticks 36902783と一致するが、idleを確認できず再起動していない。キー本文・認証情報・旧processの秘密は読んでいない。
- デスクトップ内ブラウザは担当セッションで`browser.disconnected`を返し、接続済みとの回答後も同じ状態だった。従来の累積期間・Personal / Default project・全API sourceの新たな公式費用は取得できておらず、現source用の計画登録・集計照合も行っていない。03:49:43 UTCの公式観測`[非公開]`および過去の`[非公開] / $30`比較は当時の値であり、現在の残高や新たなadmissionには使わない。第10回の未確定を含む未知費用、既知usage、stress仮定、次回見込み、停止余裕、別途`[非公開]` reserveは引き続き区別し、未知をゼロにしない。
- 通常Dotsのwindow `0x100000d`・PID 2705517・start ticks 18801945・641×968を照合し、[現画像](/home/user/_temp/DenwaMate/runs/desktop-dots-automation/trial33-before-gate-20261114.png)を保全した。画像は第32回の終話後の会話と電話アイコンを示すが、次回の音声・実受付を証明しない。新たなDots発信・API開始・Live接続は行っていない。
- runnerには未使用`dots-live-trial33-reception-20261114`と27接続の境界のみを追加した。旧境界や別pathの拒否、捕捉済み設定と後続requestの分離を既存検査で対象とする。費用条件が確立するまで実行せず、trial33の原結果・録音・会話・保存画面を作成または成功扱いしない。画像確認後のマイク設定、現sourceを読み込む所有WebUI、費用照合、単回実受付、結果回収と実聴取は未実施。runner追加後の正式検査と独立Reviewの結果は別途確認する。

### 第32回：実Luna到達、受付未成立、指定相談46

- 通常Dotsの第32回は2026-11-14 05:36:04.031〜05:41:37.388 UTCに一度だけ起動し、API開始1回・Live接続1回に到達した。会話300.051秒、runner全体306.306秒、終了理由`elapsed-limit`、session`closed`。対象channel終話・所有PBX停止・予算記録・Dots終話・マイク既定復旧・音声復旧を観測した。5分継続自体は成功ではない。
- 通話`f70e9786-521e-4e8c-a37e-6fe67d8fda74`の全文482断片と履歴を公開経路から再読出しした。通常WebUIの実画像でも、氏名と折り返し先は確認済み、用件は確認待ちのまま保存されている。受付は未成立で、原結果を成功へ変更しない。人の対応状態は未対応であり、実際の折り返しや手続きは行っていない。
- [両側全文](/home/user/_temp/DenwaMate/logs/conversations/trial32/conversation.md)・[要約と実適用結果](/home/user/_temp/DenwaMate/logs/conversations/trial32/summary.md)、同runの原JSON・caller/return WAV・公開再読出し・`webui-saved-intake.png`を保全する。文字、音声到達、メーター、実画面だけで実聴取や自然さを合格にしない。自由な感想をDotsへ尋ねたが、取得できた返信は実体験と文字記録を分けて確認する旨の短い応答に留まり、音声品質評価の代わりにはしない。
- 受付診断29件は適用12件、`error:evidence`6件、`error:evidence-order`6件、`error:revision`5件。空文字valueのconfirmを現revisionでも候補値不一致として拒否する配線と、隣接caller到着グループ・最新文字末尾・引用一致の制約を特定した。これらと遅着・後続留保との関係は、実際の提案時刻と入力可視性を区別して扱う。第31回のcapture拒否は再発せず、原31の原因が判明したわけではない。
- 次の有料開始は行っていない。公開費用gateは27接続・pending 0・`unreflected_unknown`。旧公式観測額や推計を今回実費・確定残高・未知ゼロへ読み替えない。
- 通常修正の例外を広く扱って指定先への相談を空け、内部Advisorの評価で代用していた点を本人から指摘された。内部評価は指定ChatGPT相談の代わりにならないため、確認ロジックの変更・次の有料試行より先に、指定スレッドへ相談46を送信した。両側全文`conversation.md`、AI要約と実適用結果`summary.md`、原保存状態`history-reread.json`、実保存画面`webui-saved-intake.png`の4点を添付し、実際に投稿された本文を照合した。キー本文・認証情報・原音声は送っていない。音声未添付・実聴取未評価も明示した。
- 相談45を再送したりLuna選択を再承認へ戻したりはしていない。相談46はGoal・Constraints・Observed facts・Questionを分け、親の推奨案を先出しせず、空confirmと来歴・鮮度の境界を独立評価する依頼である。「7m 4s考えました」の完成回答を親が直接回収し、[回答の表示本文](/home/user/_temp/DenwaMate/logs/consultation46/answer-rendered.txt)と[採否・理由・未検証点](/home/user/_temp/DenwaMate/logs/consultation46/decision.md)を保存した。回答者は全文・要約・保存JSONを確認したが、sourceとbackend入力は未提示と留保している。助言は許可・正式検査・Review PASSではない。
- 相談46の「空confirmだけでなく受付更新契約を直す」を採用し、採否記録の後に実装した。confirmは項目・現revisionで既存候補を指し、空文字を許し、異なる明示値は`error:value`へ分離する。値変更はsetに残す。assistantを挟むcaller複数spanを扱い、隣接性・最新文字末尾・引用末尾を意味の合格条件にしない。同通話・実在参照・現revision・訂正反映・重複防止・freeze・保存の整合性は残す。Rust発行の状態版`context.version`に、tool結果として実際に返した現候補・保有会話を結び、caller追記・候補更新・clear後の古いconfirm/reviewを拒否して現contextを返す。これはmanaged backendの内部入力可視性を推定する版ではない。
- 独立Reviewでは、pending再試行の呼出し中に制御I/Oやlock待ちで期限を越えると元提案を適用する経路と、未返却の現versionを予測・誤指定したconfirmが通る経路を、既存の非課金公開WS→Rustで再現した。修正ではsemantic経路もconsole取得後と適用dispatch直前に期限を再検査し、超過時は状態を変えず`pending`/`error:evidence-pending`を返してキューを解放する。期限や上限件数は延長しない。confirm/reviewは現在版に加え、同じ通話・AI segmentのtool結果としてローカル送信が成功した版だけをackできる。未返却版は`error:context`と現contextを返すだけで確認・保存・終話へ進めず、その往復後の正規確認と同版の独立confirmは残す。送信成功はprovider受領・Lunaの読解・実音声確認の証明ではない。
- 材料不足は既存の有界pending処理を使い、1秒後は未到着を示す`pending`のtool結果と現contextを返して内部再評価へ進める。期限後に原提案を自動適用せず、一律延長・新監査基盤・モデル/音路変更はしない。第32回原482断片と再構成可能な提案による公開WS→Rust→保存/再読出し、およびsemantic経路の絞り込み2検査はexit0（8.580秒、外側8.85秒）。元auditがnullで欠ける引数やbackend入力は再構成せず、回帰用のcontext往復/確認対象説明と区別した。修理後も第32回のpurpose rev2はpendingで、最初の氏名・番号への同意を転用しない。候補なし反例を含む関連正式3検査は96.958秒でexit 0。独立Reviewで見つかったMedium 2件の修正と作者自己再点検は完了したが、自己再点検は修正後の独立PASSではない。最終統合canonicalと修正後の独立Reviewは別に必要。次の有料試行は未開始であり、費用再照合後だけ自由な実通話へ戻る。実Luna受付成功・実聴取は未検証である。

### 第31回：capture拒否の原結果と観測補強

- 通常DotsとReview済みrunnerを2026-11-14 05:21:00.707〜05:21:18.342 UTCに一度だけ起動した。CLI exit 2、`api_start_calls=0`、`failure_stage=dots-call-and-selection`、`blocked_reason=dedicated-capture-unavailable`。Live/Responses・route・WAV録音は未開始であり、Lunaの実受付評価には到達していない。原JSONと全画像を保全する。公開状態は26接続・pending 0・idle、`app_mic_restored=true`・`audio_restored=true`。画像027でマイク既定のcheckも確認した。
- 最初の保存call sampleはcaptureなし。約0.65秒後の終話前sampleには、期待する専用source上の単一captureがuncorked/unmutedで存在した。しかし失敗瞬間のsampleは例外より後に保存する実装だったため残っておらず、source・corked・muteのどの条件が不成立だったかは不明。後刻の正常値で欠落を補完したり、一時corkedが原因だったと断定しない。
- 独立Scoutで既存callerと受理/拒否assertionを調べ、独立Advisorへ親の推奨案を先出しせず新事実を提示した。全guardを維持し、次の通常本線で拒否瞬間の判定値だけを保存する助言を採用した。`capture_rejection`には最初の不成立の時刻・label・timer、期待source、実captureの既存metadataとsource/corked/muteの型、所有process、各predicateの結果を保存し、選択可能な`stream_samples`へは混ぜない。複数capture・process/owner不一致は従来どおり先に拒否する。追加録音・全PC音声収集・新隔離開発・待機緩和は行わない。実機で原因を取得できる効果は未検証である。
- 次回用の未使用第32回境界は、30・31ともAPI未開始のため26接続を維持する。source変更後は通常公開予算計画の再結合が必要。公式費用03:49:43 UTC・価格03:50:33 UTCの取得時刻はそのまま保持し、新取得や未知費用ゼロ・確定残高とは扱わない。第31回の結果検査は原失敗と終話・復旧の回収確認だけで、実行成功・実受付成功・Mission完了ではない。

### 第30回：実Luna接続前の停止と限定的な回復

- `dots-live-trial30-reception-20261114/result.json`は、2026-11-14 03:50:59〜03:51:21 UTCの原結果である。Dots発信後に`playback-state-not-stable`で終了し、CLI exit 2、`api_start_calls=0`。Live/Responses未開始、録音・routeも未開始であり、変更後Lunaの会話失敗や受付成功には数えない。Dots終話操作、`app_mic_restored=true`、`audio_restored=true`を記録した。原画像・原JSONは変更しない。
- 起動時の新しい再生2本は専用capture出現前に活動し、最初のcapture観測時にはcorked、その後接続UIの観測時までに消滅した。別のcapture近傍で作成された1本が持続したが、前2本が呼出し音だったことや、残る1本の用途をOSの通話タグで証明した事実はない。
- 独立Advisorへ目的・禁止事項・実時系列・未達を提示し、親の解決案を先出しせず評価を得た。既存selector内で終了したstartup peerを区別する局所回復を採用する。除外できるのはbaselineにない新peerで、capture前だけ活動し、capture以後は同一個体・同一sink・corkedのまま一度だけ消滅し、接続UI観測時に存在しない場合に限る。現在も残るpeer、capture後の活動、再出現や個体変更は拒否する。原sampleは改変せず、終了済みpeerを録音・routeしない。追加の隔離・namespace・同profile競合検査・singleton開発ではない。実環境での効果は後続の単回試行で評価し、過去の原停止を成功へ書き換えない。
- 公式価格を再確認し、Personal / Default project・全API source・2026-10-14〜11-14 UTCの明細を2原CSVとして新規保存した。親読取は03:49:43 UTC、合計観測額は`[非公開]`。日次bucketの未来の終端を取得時刻や請求確定時刻にしない。最初の11/8〜11/14の短い出力も保全し、従来の累積期間を縮める照合には使用していない。
- 第30回前の公開比較は、公式観測額に過去stress引当Live `[非公開]`・Responses `[非公開]`、次回見込みLive `[非公開]`・Responses `[非公開]`、停止遅延余裕 `[非公開]`、別余裕 `[非公開]`を合わせた`[非公開] / $30`。過去stressは7860 Live秒・870 Responsesという仮定で、既反映分を重ねる可能性も含め保守的に保持する。既知usageを公式額へ別途二重加算せず、未知ゼロ、確定残高、提供元の課金上限保証とは扱わない。第30回はAPI未開始で接続境界26のまま。source変更後は通常公開計画を結び直し、未使用の第31回を用いる。
- 実行管理では、終了済みの背景Reviewerと所有サーバーのtool metadataに`running`が残り、直接Taskの検査recipe訂正が拒否された。実終了通知・所有サーバーの通常停止・公式reloadを確認したが拒否は残った。DB・台帳・manifest・権限・実行基盤sourceは手編集していない。現在のTaskは登録済み検査を保持し、第30回の結果検査では未開始と復旧を厳密に検査するだけで、実Luna受付の達成やMission完了を認定しない。実受付評価は引き続き未達である。

### Lunaによる意味に基づく受付更新

本人の2026-11-14の指示により、managed ResponsesのLunaへ公開する受付toolを`record_reception_update`とした。要約の言い換え・補足・訂正・肯定/辞退の対象はLunaが判断し、原文の部分文字列一致や固定肯定文、PCM送出区間への一致を意味判断の合格条件にしない。コードは同通話・最新revision・実在する発信者の参照元・保存成否・有人freezeを管理する。既存の`propose_reception_update`と厳密な旧制御コマンドはscripted client/旧検査の互換経路であり、Lunaに公開するtoolではない。

意味判断による確認根拠は履歴の`output_state=llm-semantic`、出力区間はnullとして保存し、実際に音声が相手へ届いた証明と区別する。原文と生成要約を分けて保持する。非課金の公開WS/Rust/保存再読出しでの検査と、実Luna・実音声での効果は別であり、後者を局所検査だけで実証済みにはしない。

独立Reviewで、複数項目の訂正の最初の一件だけで旧項目を含む受付完了・終話を要求する経路と、同値の候補設定で確認撤回を反映できない経路を公開WS/Rust/保存で再現した。修正後は、Lunaが必要な全項目の更新後に`record_reception_update(operation=review)`で最新発話の整理済みを明示する。途中の項目更新では全体のreadinessを成立させない。review自体は確認待ちを確認済みにせず、最新caller末尾・現在revision・同通話・freeze・保存成否を検査する。review後に新しい発話や更新があれば再び未整理とし、表示clearでも未整理の事実を消さない。semanticな`set`は同値でも確認済みから確認待ちへ戻せる。旧scripted clientの同値再送は従来どおり確認済みを保持する。これは非課金経路の制御修正であり、実Lunaがreviewまで適切に行うか、自然な実音声受付に有効かは後続の実測対象とする。

更新日：2026-11-10。後続の[非同期・実画像相談D20](consultation-and-decisions.md#d20)も反映したローカル実験。完成製品・実AI受付・実電話の合格ではない。

2026-11-11の最新条件は[D36・30米ドル台帳](consultation-and-decisions.md#d36)。以下の500円・都度単回許可は各過去試験の履歴である。旧閲覧サーバー8765/8766は終了・resetせず、新しい所有サーバーを空き別portで起動する。起動済みサーバーのPython実装は自動更新されない。

### 第29回の受付拒否と媒体診断の照合

- 送信状態の後続調査：原結果の最初の障害は2026-11-13 23:06:36.670 UTC。約9.2秒前の最後の集計変化でResponses作成15・完了14、function完成12・結果送信12・継続送信12。これらは局所集計であり、作成と完了の差だけで特定の未完了Responseやエラー参照先の送信順序を確定できない。各`response.create`に対応する送信時のResponse状態・結果分類は当時保存されておらず、12回のどれが参照されたかも復元できない。エラー受信時はactive、gate前、pending 0で、終端のoverflow 16との因果は不明のまま。
- 現行コードは完成function itemの結果を先に送り、当該Response完成後かつ保留結果が解消した後に継続する。異なるdelegationのResponseが進行中でも送信可能で、公式仕様もResponse完成前の継続要求を許し、受理後の再送を禁止している。したがって他のResponseの存在だけを不具合や第29回の原因とはしない。入力音声と結果は別スレッドから単一bounded writerへ入り、同時刻の正確な順序やサーバー側の受理は過去集計から分からない。
- 既存非課金経路の境界対照で、過去のfunction呼出し511件を保持し、別々の2 delegationに各1呼出しを与えると、旧実装は2件目を容量超過で無視しつつ1件目の完成により`response.create`を送った。同じ2 delegationで、2件目が未観測Responseから届く場合や、同一delegation内でResponseが重なり隔離された場合にも、旧実装は未返却の呼出しを無視して別の継続を送った。これは全ての保留function結果を返してから継続する公開仕様に反する局所欠陥。容量超過・呼出しの所属不明時は媒体ownerの既存安全停止へ渡し、未返却結果を捏造せず継続しないようにした。費用は未知の印を保持し、gate後に観測できた別Responseのusageと`session.closed`は回収する。510件からの正常対照では両結果を先に送る。第29回はfunction完成12件で、この容量境界や所属不明が当時の原因だった証拠はない。
- 今後は`response.create`の送信時に、完成/保留再照合のきっかけ、当該Responseのfunction呼出しとローカル結果送信・適用/拒否分類、他に観測済みのResponse、保留結果、先行継続送信を固定分類で採取し、同じ送信IDに対するエラー参照が一意に一致した場合だけ障害診断へ付ける。送信IDそのもの、functionの引数/結果本文、サーバーの任意error本文・ID・認証は保存しない。未観測Responseの不存在、送信後のgateとの原子的順序、サーバー受理・実行や再生を示すものではなく、過去の第29回には遡及適用しない。旧履歴とclient委譲は従来どおり読める。
- 独立点検で、同じ`call_id`が別delegationまたは同delegationの後続Responseで再利用されても、旧実装は正常な重複として無視し、他の完成Responseの継続を送る経路を再現した。呼出しの元delegationとResponseを対応づけ、同じ元Response内の重複だけ再適用・二重返却を抑止し、所属衝突は既存の安全停止と未知費用記録へ渡す。公開媒体ownerの非課金回帰では、衝突後の新規継続なし、観測できたusageと`session.closed`の回収を検査する。これは第29回の原因を示すものではなく、原結果・実通話・費用台帳は変更しない。

- 独立Advisorの助言を採用し、実際の最初の各拒否を引用・revision・送出・履歴まで追い、非課金の既存公開WS/Rust経路で対照した。合成成功だけでは実際の拒否を説明できないためであり、音声の実聴取や原結果の書換えはしていない。[両側全文](/home/user/_temp/DenwaMate/logs/conversations/trial29/conversation.md)・[原要約](/home/user/_temp/DenwaMate/logs/conversations/trial29/summary.md)、同runの原JSON・WAV・公開履歴再読出しを保持する。
- 最初の番号setは候補`[会話内容非公開]`、revision 0、caller span 41:0〜61:2の実引用（本文非公開）。診断の一意引用と候補は数字として一致するが、旧Rustの数字run解析は「の後」で分断し`error:evidence`、番号未取得/revision 0のまま。名前は確認待ちrevision 1、用件は確認待ちrevision 2で、ここが最初の不一致だった。修正前に実断片と提案を同じ公開経路へ入れて同じ拒否を再現した。
- 局所修正では「の後」を数字token同士の間に限って一度だけ区切りとして扱い、保持turn全体の桁runと突き合わせる既存の検査は維持する。修正後の非課金検査では実引用の長短両方が番号候補として適用され確認待ちになり、異なる末尾数字・途中引用・訂正前の番号は拒否、訂正後の番号は再び確認待ちとなった。新表現による確認の対照も同じ公開経路で実施。原履歴の番号を後から補完したわけではない。
- 最初の用件提案と確認質問の一致は確認できず、送出済みの確認根拠もなかった。最終状態は氏名・用件が確認待ち、番号は未取得で、受付は完了していない。会話内容の詳細は私的な元記録に保持する。
- 実際のdelivery直前・回答時の個々のカウンタは残っていないため、`delivery-changed`のどの条件が起きたか、質問が相手に届いたかは特定しない。同じ文字・分割・revision 4を使い、履歴値を仮の提案値とした合成対照では、変更なしから入力破棄を1増やすと`delivery-changed`になり、変更なしでは後続のRust質問対象照合で`error:confirmation-evidence`となった。いずれも未保存・終話なし。これは配送情報を仮定した再現であって、第29回の欠けた数値や実受聴の復元ではない。安全gateや部分引用・別項目への肯定の扱いは緩めていない。
- 別件の操作・終了：原結果の集計はdelegation 3、Responses作成15・完了14、function完了12、結果送信12・継続送信12、保留1であり、集計だけから全操作の個別順序や受理を復元しない。最初の障害時は`server_error` / `other`、`response.create`との参照`matched`、active、音声gate前、pending 0。Live入力queueは2/25・破棄0、約516 ms後のmedia-monitor終了要求時に外部入力overflow 16を記録した。8枠queueへの合成入力は8個でoverflow 0、同じ条件でさらに16個を送ると16となることを既存の公開経路検査で確認したが、実際の詰まり方やLive errorとの因果は証明しない。`session.closed`・channel終了・所有PBX停止は記録された。
- [公式delegation仕様](https://developers.openai.com/api/docs/guides/live-delegation#return-tool-results-and-approvals)は完成function itemと`call_id`対応の結果を全件返して`response.create`で継続し、item送信自体に成功ackはないとする。[公式session仕様](https://developers.openai.com/api/docs/guides/live-conversations#usage-and-graceful-close)は`session.closed`と最終usageを分けて待つ。参照`matched`は送信操作との対応のみで受理・実行・音声配信を意味せず、`other`の真因も不明。原エラー本文・認証は読まず、これ以上の推測的なサーバー再現や接続は行わなかった。新規実通話・課金・実聴取・実受付完了・人への交代は未実施/未実証。

### 第27回の受付更新・費用の後続照合

第27回は受付3項目が未取得で、`invalid_arguments` 1件の具体的引数と項目は未保存。後続の非課金照合で、正しい引数でもRust応答の読取失敗を引数不正として継続し得る別の欠陥を修正したが、第27回の原因やLiveエラーとの因果は未確定。[原記録を保全した要約](/home/user/_temp/DenwaMate/logs/conversations/trial27/summary.md)に、現行の25回・旧公式観測・usage参考・第10回 `unconfirmed`・仮定付きの30 USD比較とsource fingerprintを区別して記録した。仮定比較は請求や残高ではなく、保存済み公開状態は `unreflected_unknown` / `allowed=false`。実通話・実聴取・実回線・有人対応の追加検証は行っていない。

### 第25回の実受付と停止結果（2026-11-14 JST）

- 第25回専用runと23回admission境界を追加し、旧境界・対象外pathの拒否を非課金で確認した。実行前にDotsのwindow/PID/start ticks・既定mic、当時のsourceを読み込んだ所有8767、保存キーの公開状態と復旧済み音声を照合。Dotsには架空の用件を自由に話す発信者役を依頼し、台詞・順序は指定していない。実行後に既存の非課金検査へ第25回の保持済み設定と後続requestの分離を追加したため、現ファイルは実行時のfingerprintと異なる。次回に旧server・旧計画を流用しない。
- 旧公式CSV観測 [非公開]、全過去の未反映を含む仮定Live [非公開]・Responses [非公開]、今回見込み [非公開]＋[非公開]、停止余裕 [非公開]、既存余裕 [非公開] の比較合計は [非公開] / $30。第10回終了未確認を含む仮定であり、実請求や厳密な上限保証ではない。
- API開始・Live接続各1回、会話91.446秒、runner `interrupted`、履歴終端 `media-fault` / `fault`、exit 2。最初のLive受信エラーは新診断の `server_error` 分岐で `server_code=unknown`。約0.574秒後にmedia-monitorが `media-fault` を要求し、その後return監視が変化を検知してcancelした。unknownは欠落またはallowlist外を含み、拒否原因は未特定。queue圧迫の因果も不明。
- 公開履歴では氏名・請求書再発行の用件と補足・架空番号は確認待ち。STT上の番号と用件への肯定はあるが、confirm提案は監査・診断に残っておらず受付未完了。公開archive・履歴の再読出し、[両側全文](/home/user/_temp/DenwaMate/logs/conversations/trial25/conversation.md)・[要約と診断](/home/user/_temp/DenwaMate/logs/conversations/trial25/summary.md)、原結果と両WAVを保全。Dots終話・所有PBX停止・音声復旧を観測したが、独立実聴取・受付完了・有人対応は未実証。試行後の公開費用は24回・pending 0・未反映不明で次回開始不可。

#### 後続のLiveエラー診断

- [Live primary WebSocket仕様](https://developers.openai.com/api/reference/resources/live/primary-websocket#error)では、`error` 本体の `code` と `client_event_id` は、サーバーイベント自身の `event_id` と別。欠落またはnullのコードは `missing`、公開仕様で確認した固定コードはそのまま、その他は `other` とする。`unknown_parameter`、`immutable_field_update`、`responses_validation_failed`、`tool_outputs_required`、`function_call_outputs_required` は[公開セッション管理](https://developers.openai.com/api/docs/guides/live-conversations#handle-rejected-commands)・[委譲ガイド](https://developers.openai.com/api/docs/guides/live-delegation#handle-configuration-errors)に根拠がある。従来の `invalid_request` は旧履歴の互換性のため保持し、これらを第25回の実値とはみなさない。
- 新しい診断は同一接続で送ろうとした既存コマンドを限定して対応づける。必要な送信には一意なLive `event_id` を付け、入力音声の直近1024件と制御の最大256件の鍵付き指紋のみをメモリーで保持する。重複、失敗、容量超過、失効、この接続で未送信のID、ID欠落、矛盾は `unknown`。本文・サーバー文字列・ID・認証情報を診断へ保存せず、応答や送信成功の証明としても扱わない。旧履歴の `unknown` は再分類しない。エラー時の音声gate・人への交代・再接続方針は変更していない。第25回の不明コードと操作、confirm提案未観測、media-faultとの因果は引き続き不明。

### 第24回の実受付と停止結果（2026-11-14 JST）

- 第24回専用runと22回admission境界をrunnerへ追加し、捕捉済み設定・拒否境界の非課金検査を行った。直前にDotsのwindow/PID/start ticks・既定mic、現sourceを読み込んだ所有8767、保存キーの公開状態と復旧済み音声を確認。Dotsには発信者役だけを伝え、台詞や順序を指定しなかった。
- 旧公式CSV観測 [非公開] と、全過去の未反映を含む仮定Live [非公開]・Responses [非公開]、新試行見込み [非公開]＋[非公開]、停止余裕 [非公開]、既存余裕 [非公開] の比較は [非公開] / $30。実費や厳密な請求保証ではなく、第10回の終了未確認も保持する。
- API開始・Live接続各1回、会話99.069秒、runner `interrupted`、履歴終端 `media-fault` / `fault`、exit 2。最初に記録されたエラーは `live-peer` / `live-receive` の `RuntimeError` で、約0.52秒後にmedia-monitorが `media-fault` を要求し、その後return監視が変化を検知してcancelした。外部queueのoverflow各1も観測したが因果は未確定。診断の分類は具体的な基底原因やprovider請求を示さない。
- 公開履歴の氏名・配送遅延の用件と補足は確認待ち、折返し先は未取得。発信者STTでは架空番号を言い直し、実際の連絡先は不要という旨を述べたが、辞退として登録されたとは扱わない。公開archive・履歴の再読出し、[両側全文](/home/user/_temp/DenwaMate/logs/conversations/trial24/conversation.md)・[要約と診断](/home/user/_temp/DenwaMate/logs/conversations/trial24/summary.md)、原結果と両WAVを保全。Dots終話・所有PBX停止・音声復旧を観測したが、実聴取・受付完了・有人対応は未実証。試行後の公開費用は23回・pending 0・未反映不明で次回開始不可。

### 第23回の実受付と停止結果（2026-11-14 JST）

- 第22回に基づく明示辞退・後続訂正の修正と既存の正式検査・作者自己再点検を再利用し、専用run名と21回admission境界を追加した。結果分類は、確認済みの氏名・用件、保存と対象終話に加え、現revisionに対応するspan付きの適用済み辞退監査がある場合だけ、番号の代わりに明示辞退を区別する。未知や辞退根拠なしを完了にしない。通常Dotsへ発信者役だけを伝え、台詞・順序・回答形式は指定しなかった。
- 開始前に実window/PID/start ticks・アプリの既定mic・所有サーバー・保存キーと音声の公開状態を照合した。過去の未反映を含む仮定Live [非公開]・Responses [非公開]、旧公式観測 [非公開]、今回見込み [非公開]＋[非公開]、停止余裕 [非公開]、既存余裕 [非公開] の比較合計 [非公開] / $30 で公開計画を登録・照合した。仮定は請求額や厳密上限ではなく、第10回終了未確認も保持する。
- 実API開始・Live接続各1回、会話82.389秒、Live usage 81秒、runner `media-fault`、exit 2。Live閉鎖・channel終了・所有PBX停止・Dots終話操作・音声復旧を観測したが、受付完了・自然終話ではない。最終公開のoverflow/stale各カウンタは0で、媒体障害の原因は未特定。
- 保存状態では氏名・用件・架空番号が確認待ちで、会話中の補足は保存値に含まれなかった。辞退修正の実会話での効果は判断できず、人の対応印もなかった。会話内容と個別の履歴は私的な元記録に保持する。
- 公開archiveの230断片を実行中snapshotと照合し、[両側全文](/home/user/_temp/DenwaMate/logs/conversations/trial23/conversation.md)・[要約と診断](/home/user/_temp/DenwaMate/logs/conversations/trial23/summary.md)と原結果・両WAV・履歴再読出しを保全。Dotsは音声の記憶を持ち越さないと回答し、独立した実聴取と自然さは未評価。試行後の費用状態は22回・pending 0・未反映不明で開始不可。

### 第22回の実受付と停止結果（2026-11-14 JST）

- 第21回の修正を再利用し、専用run名と20回admission境界のみをrunnerへ追加した。通常Dotsに架空の用件を自由に話す発信者役を依頼し、台詞・順序・回答形式を指定しなかった。現window・process・既定mic・保存キーの公開状態・音声を確認し、所有サーバーを現sourceへ通常更新した。安全監視は変更していない。
- 旧公式CSV観測 [非公開]、過去の未反映を含むストレス仮定Live [非公開]・Responses [非公開]、今回見込み [非公開]＋[非公開]、停止余裕 [非公開]、既存余裕 [非公開] の比較合計は [非公開] / $30。第10回の終了未確認を含む仮定であり、実請求や上限保証ではない。
- 実API開始・Live接続各1回、会話189.297秒、Live usage 188秒、runner `media-fault`、exit 2。Live閉鎖・channel終了・所有PBX停止・Dots終話操作・音声復旧を観測したが、受付完了・自然終話ではない。queue圧迫警告と `input_overflow=2` / `output_overflow=1` を観測し、媒体障害の根本原因は未確定。
- 公開履歴では氏名 `[会話内容非公開]`、用件と補足、架空番号 `[会話内容非公開]` はすべて確認待ち。STT上の名前への肯定の後もconfirm 4件は `error:confirmation-evidence`、`[会話内容非公開]` を含むrefuse提案は `error:evidence`。確認診断の `output=null` で質問span・出力区間は保持されず、拒否原因の詳細は未確定。人の対応印はなくUI既定は未対応、`reception_closing=idle`。全文・診断・履歴・費用・事後所感は[会話全文](/home/user/_temp/DenwaMate/logs/conversations/trial22/conversation.md)・[要約](/home/user/_temp/DenwaMate/logs/conversations/trial22/summary.md)に記録し、原結果と両WAVを `/home/user/_temp/DenwaMate/runs/dots-live-trial22-reception-20261114/` に保全。Dotsは音を覚えておらず、独立した実聴取・自然さの評価は未実施。

#### 第22回の実引用を使った非課金の局所修正

- 原診断では氏名confirm 4件の `output` と `output_diagnostic` はnullで、保存されたRust受付audit 13件に氏名confirmはない。現行の通常経路では `RQUESTION` で拒否した場合と整合するが、モデルが実際に提案した質問と音声区間は残っておらず、4件の個別原因や実受聴は確定できない。原資料の質問・回答と仮定した質問引用・合成ローカル出力を既存公開WS/Rust経路に入れると、前の用件文を含む質問が `RQUESTION` で拒否され、前文を外しても長い回答は `RAPPLYQ` で拒否された。前文・回答を安全な限定形で扱い、最新の完結turn、質問span、ローカル送出区間、revisionと否定・訂正の検査を引き続き要求する。追加検査で用件文の送出区間を未送出の名前質問へ誤用できることを再現し、Rustは実際に区間を結び付けた引用と訂正を見落とさない全文の両方が確認対象に一致することを要求する。新しい診断は `RQUESTION` 拒否の段階と候補spanを区別するが、候補を送出証明とはしない。
- 実際の `[会話内容非公開]` などの引用は、同じ最新発信者turnの明示的な辞退文に結び付き、後続のAI文字でturnが閉じたときだけ保持済み全文をRustへ渡す。Rustは辞退へ改訂し、確認待ちの架空番号を値として残さない。`[会話内容非公開]` だけ、別項目、途中の回答、後続訂正は辞退にしない。辞退は確認済み番号や受付完了・実際の折返し実施を意味しない。公開WSの合成再投入では実引用3種類と全文、保存後の空値、名前確認、未送出・別項目・否定・訂正を検査した。
- 独立Reviewで、従来の辞退分岐が `折り返しは今の番号へお願いします。急ぎは不要です` を番号辞退と誤認し、候補を消すことを公開WS/Rust経路で再現した。項目語の存在と発話末尾の拒否を組み合わせず、対象項目と辞退述語が同じ直接的な節に属することをRustで要求する。氏名・用件・折返し先の同じ表現familyを回帰対象とし、別文・読点後の急ぎへの拒否では元の状態・revision、未保存・終了案内なしを維持する。従来の明示的な辞退と第22回の辞退は保持する。
- 媒体障害は独立に原結果を照合。`input_overflow` の初観測は17:36:34.474 UTCで、警告後も `mock-ai` 状態は17:37:33.035まで続き、17:37:33.447には `ending` だった。最終的に `input_overflow=2` / `output_overflow=1` / `input_stale=3`、runnerは `media-fault`、relayは終了コード-15、診断文字なし。これだけで障害の発端を特定せず、queueや安全監視を緩和していない。原結果・両WAV・既存履歴を変更せず、修正後の実通話・聴取・受付完了は未検証。

### 第21回の実受付と停止結果（2026-11-14 JST）

- 第20回の修正を利用し、専用run名と19回admission境界をrunnerに追加した。最初はDotsのマイク設定画面が開かれておらず、`original-app-microphone-not-confirmed` で発信・API開始前に停止した。原結果を保持し、同一target・元のマイク設定・音声復旧と予算状態を再確認した後、この特定の無課金前準備だけを明示的に一度続行できるようにした。すでに発信やAPI開始があった結果、復旧不明、別run、既存続行先は再利用しない。source変更後は待機中の所有8767を通常更新し、予算計画を現sourceへ結び直した。安全監視は変更していない。
- 旧公式CSV観測 [非公開] と、全過去の未反映を含むストレス仮定Live [非公開]・Responses [非公開]、今回見込み [非公開]＋[非公開]、停止余裕 [非公開]、既存余裕 [非公開] の比較合計は [非公開] / $30。第20回の観測136秒・12 Responsesを含め、過去の仮定に420秒・60 Responsesを加算した。第10回の終了未確認を含むこの仮定は実請求や上限保証ではない。
- 実API開始・Live接続各1回、会話204.415秒、Live usage 203秒、runner `media-fault`、exit 2。Live閉鎖・channel終了・所有PBX停止・Dots終話操作・音声復旧を観測したが、受付完了・自然終話ではない。`audio-watch-failed` はなく、queue圧迫警告と `input_overflow=1` を観測した。媒体障害の原因は未確定。
- 公開履歴を再読出しすると氏名 `[会話内容非公開]` と用件・補足は確認待ち、折返し先は未取得。名前confirm 3件は `error:confirmation-evidence`、番号refuse 4件は `error:evidence` で適用されず、番号set 3件は引用待ちtimeoutで提案値を保持していない。実際に保存された質問・回答とspan、用件の補足、原STT・AI生成文字、遅着・費用・事後所感は[第21回の会話全文](/home/user/_temp/DenwaMate/logs/conversations/trial21/conversation.md)・[要約](/home/user/_temp/DenwaMate/logs/conversations/trial21/summary.md)に記録。原結果・履歴・両WAVは `/home/user/_temp/DenwaMate/runs/dots-live-trial21-reception-20261114/` に保全。Dotsは音を覚えておらず、独立した実聴取も未実施。

#### 第21回の確認・辞退の照合と局所修正

- 名前の実引用3件は、短い `[会話内容非公開]` が2件と、先頭の `[会話内容非公開]` を含まず後続の用件・番号・予算を含む長い引用が1件。質問spanは前者のうち1件と長い引用では `[会話内容非公開]`、残る1件ではその前の用件・条件も含むAI生成文字。ローカル出力範囲はそれぞれ670–725、670–725、592–725で `sent-to-audiosocket`。いずれもRustの質問・出力条件を通った後、引用が発信者の連続turn全体を覆わず、既存の肯定表現にも当てはまらず拒否された。公開WS/Rust経路へ原断片・実引用・状態を再投入して同じ拒否を確認した。出力範囲と実際の受聴や文字・PCMの厳密な対応は別である。
- 名前確認時、引用に現在の名前があり、次のAI文字が実際に到着し、その後の発信者文字がまだない場合に限り、部分引用の照合対象を保持済みの同一発信者turn全体へ広げ、元の提案spanは診断に、実際に判断した全文とspanは確認根拠に残す。Rustは氏名の明示的肯定と今回の後続条件を限定的に認め、質問・revision・出力・全turnの照合は維持する。別項目への肯定、訂正・否定、未送出質問、話者交代前の途中断片は拒否する。これは汎用的な自然言語理解や過去履歴の修復ではない。
- 独立Reviewで、後続の発信者訂正を受信した後でも、以前の回答が全文の「はい、鈴木で大丈夫です」や「はい、そうです」なら旧名を確認済みにする遅延提案を公開WS/Rust経路で再現した。音声出力を追跡する受付では、最新の保持済み発信者runより古い回答をRustが拒否するよう修正した。部分引用・全文引用と肯定形式によらず適用し、名前・用件・番号の訂正後の新しい確認は引き続き許す。元の非追跡デモの再生契約、今回の実引用3件、確認根拠の保存形式、拒否時の未保存・終了案内なし、原結果は維持する。非課金の局所回帰であり、修正後の実聴取・実受付完了ではない。
- 番号refuse 4件の実引用は、`[会話内容非公開]` の短長2件と、番号なし提案後の `[会話内容非公開]` を含む短長2件。いずれもturnの部分引用で、`[会話内容非公開]` 等の既存の明示的辞退契約にも該当しない。公開callerでは明示的な `[会話内容非公開]` は辞退として適用できる。今回の意図を推測せず、未取得のままとした。番号setのtimeoutで失われた提案値・引用は復元しない。
- 媒体障害は受付拒否とは別。`input_overflow=1` は8フレーム入力queue満杯時の最古破棄で16:45:28 UTCに初観測、`input_stale=2` は期限切れ破棄で16:46:01と16:46:19に各1件初観測。queue圧迫警告後も通話は継続し、終了の `media-fault` の根因は特定できない。安全上限・監視は変更していない。これらの再投入は非課金の局所検査であり、修正後の実会話・聴取・受付完了は未検証である。

### 第20回の実受付と停止結果（2026-11-14 JST）

- 第19回の修正・通話別診断を再利用し、第20回の指定run名と18回admission境界だけをrunnerへ追加した。前回と同じDots window/PID/開始tick・641×968、既定マイクと音声復旧を確認。Dotsには架空の用件を自由に話す発信者役だけを依頼し、台詞や順序を指定していない。音声監視は弱めていない。
- 公開計画は旧公式CSV観測 [非公開]、全過去のストレス仮定Live [非公開]・Responses [非公開]、次回見込み [非公開]＋[非公開]、停止余裕 [非公開]、既存余裕 [非公開] を分け、比較合計 [非公開] / 30 USD。第10回の終了未確認と第19回の未反映を含む仮定で、確定請求や上限保証ではない。
- 実API開始・Live接続各1回、会話137.649秒、Live usage 136秒、runner `media-fault`、exit 2。Live閉鎖・channel終了・所有PBX停止・Dots終話操作・音声復旧を観測したが、受付完了・自然終話ではない。`audio-watch-failed` はなく、`bounded-audio-queue-pressure` と `output_overflow=4` を観測した。障害の根本原因は未確定。
- 公開履歴の再読出しは氏名・用件が確認待ち、折返し先は未取得で、受付未完了のまま保存。通話別診断には実際の番号候補・引用・2件の根拠拒否、名前確認の2件の質問/出力区間曖昧、拒否操作2件の根拠拒否を記録。発信者STTには実際の連絡先を持っていない想定との発言があり、未取得・確認待ちを完了にしない。全文・診断の対応、費用、事後所感と限界は[第20回の会話全文](/home/user/_temp/DenwaMate/logs/conversations/trial20/conversation.md)・[要約](/home/user/_temp/DenwaMate/logs/conversations/trial20/summary.md)に保持。原結果・履歴・両WAVは `/home/user/_temp/DenwaMate/runs/dots-live-trial20-reception-20261114/`。Dotsは音を覚えておらず、独立した実聴取も未実施。

#### 第20回の番号照合と拒否の切り分け

- 保存済みの発信者断片21〜81とAI断片82〜90、名前・用件の適用後状態、実際の番号候補 `[会話内容非公開]`、長短2件の実引用を既存公開WS/Rust経路に再投入した。修正前は両方とも `error:evidence`、折返し先は未取得revision 0。同じ文字と状態で `ゴウ` だけを `ゴ` に置換した対照は確認待ちrevision 1に適用されたため、桁読みの `ゴウ` 未対応がこの再現の原因と分かる。Rustで `ゴウ` / `ごう` を `5` として追加し、実引用そのものを確認待ちに正規化する。元の発言・原結果・過去履歴は変更しない。
- 同じ公開経路で、引用を11桁の最初の10桁に切ると未発言の別番号が確認待ちに設定されることと、訂正前の番号だけを引用すると訂正を隠して設定されることも再現した。保持済みの同一発信者turnにある数字run全体と直後の明示的訂正を照合するよう局所修正し、別番号・不足・未発言桁・訂正前の部分引用を拒否する。訂正後の番号は別の確認待ち候補として設定できる。これは任意の自然言語訂正を理解する保証ではなく、確認・保存の代用でもない。
- 名前confirm 2件の実際の質問と出力区間は旧診断に残っていない。保持された2つの回答引用と実際のAI文章全体を**合成質問**として同じ経路に与えると曖昧として拒否され、名前は確認待ちだった。これは旧提案の質問を復元した証拠ではない。再現中、引用が発信者turnの途中の断片から始まると前の断片を別turnと誤認して質問を見失う欠陥を確認し、連続する発信者断片の先頭まで遡って出力区間を探すよう直した。異なる2質問の一括承認、部分回答の無条件確認、Rustの全発話・音声出力の条件は緩めていない。
- 連絡先refuse 2件は、同じ実引用・未取得状態でもRustが `error:evidence` を返した。引用は発信者turn全体を覆わず、既存の明示的辞退表現にも該当しないため、本人の拒否意思を推測して適用しない。名前と用件の別々の `caller evidence timeout` はRust照合前に引用が保持されなかった事象で、未保存の提案や原因を復元しない。
- 今後の不足診断は既存の通話別 `reception_audit` opt-inのみ。確認照合の失敗段階、保持されたAI文字のspan、候補質問のspanと候補出力番号を記録するが、候補区間は送出確定・聴取の証拠ではない。未一致のモデル質問や秘密は保存せず、通話開始後の設定変更もその通話の取得有無を変えない。
- `output_overflow` は `local_caller.py` の8フレームbounded出力queueが満杯の際に最古フレームを破棄した回数で、最初の1件は15:40:52 UTC、4件目は15:42:11 UTCに観測された。15:42:14.568まで `mock-ai` は継続しており、queue圧迫警告自体は停止命令ではない。後の `media-fault` は別の終端分類で、原記録の `ai_error=null` や終了時のrelay終了コードだけから発端を確定できない。音声安全監視は維持した。これらの非課金再投入は実聴取・修正後の実通話や受付完了の証明ではない。

### 第19回の実受付と停止結果（2026-11-13）

- 第18回の未完了記録と原音声を保持したまま、runnerの対象を指定された第19回に限り拡張した。前回と同じDots window/PID/開始tick、元のマイク設定と音声復旧、公開の保存キー状態を確認し、台詞・順序を指定せず発信者役を依頼した。戻り経路の監視は弱めていない。
- 公開計画は旧公式CSV観測 [非公開]、全過去の未反映を含むストレス仮定、次回見込み、停止余裕を分けて登録し、比較合計 [非公開] / 30 USD。これは確定請求や上限保証ではない。第18回のLive使用量133秒と未反映、第10回の終了未確認を含む。
- 実API開始・Live接続各1回、会話189.434秒、Live usage 188秒。runnerは `media-fault`、exit 2。Live閉鎖・channel終了・所有PBX停止・Dots終話操作と音声復旧を観測したが、受付完了・自然終話ではない。今回は `audio-watch-failed` の記録はなく、今回の媒体障害の根本原因は未確定。
- 文字上はサイト更新の相談、急ぎでない旨、再来週頃、予算小さめ、架空の田中、番号訂正と肯定がある。履歴再読出しでは3項目すべて確認待ちで、番号も読み仮名のまま。用件候補と補足の保存は進んだが、確認根拠の保存・受付完了は未成立。用件appendと番号setに各1件 `error:evidence` が残る。受信371断片と実行中snapshotの照合結果、原音声、費用と聴取の限界は[第19回の会話全文](/home/user/_temp/DenwaMate/logs/conversations/trial19/conversation.md)・[要約](/home/user/_temp/DenwaMate/logs/conversations/trial19/summary.md)に保持した。Dotsは通話後に音そのものを覚えておらず、独立した実聴取も未実施。

#### 第19回の拒否・確認境界の追跡と局所修正

- 原 `result.json` のrunner監査は、用件 `append` の `error:evidence`（提案revision 1、引用20断片、候補が引用中にない）と、折返し `set` の `error:evidence`（revision 0、引用9断片、候補が引用中にない）を各1件記録する。公開snapshotの経過時刻ではそれぞれ51.284秒・59.669秒までに拒否を観測。その直前の用件は `サイトの簡単な更新について相談`、番号は未取得。提案値、引用原文、具体的なspan、当該提案と音声の対応はどちらも保存されておらず、なぜRustが拒否したかは特定できない。用件はその後3回のappend、番号は3回のsetが適用された。これらの事実から拒否の実際の提案を復元しない。別の `evidence_missing` 1件は経過43.709秒までに観測され、Rust監査にないため操作種別も不明。
- 発信者STT 01:31.4–01:41.0 [178–207] は番号の再提示であり、01:53.2–02:07.4 [219–261] の10桁というAI質問に対する02:10.8–02:19.8 [262–291] は訂正であって肯定ではない。02:27.8–02:43.8 [299–336] のAI生成文字は `[会話内容非公開]` を確認し、02:49.8–02:56.6 [337–358] のSTTは `[会話内容非公開]` と続く。番号への肯定と名前・用件への言及を分けて扱い、全項目への明確な確認や保存とみなさない。経過182.779秒までに4回目の委譲が観測されたが、最終のfunction callは11件のまま、監査にconfirmはない。生成文字・出力転送数だけでは、この確認文に対応するPCM区間や相手の実聴取を証明できない。
- 文字の最後の番号 `[会話内容非公開]` は3個の `にい` であり、文字どおりの10桁は `[会話内容非公開]`。AIが復唱した11桁を補ってはならない。保存済みの適用結果は読み仮名の確認待ちrevision 3だった。既存公開WS経路で当該STT断片と**合成した引用・提案**を使うと、従来は `にい` を一文字ずつ解析できず読み仮名のままになった。Rustの桁読みを局所修正し、同文字は10桁の確認待ちへ正規化する。10桁の070/080/090は肯定されても確認済みにしない。4個目の `にい` を加えた対照は合成であり、実通話の発話や提案ではない。この修正は過去2件の拒否原因を証明しない。
- 追加診断は既存の通話単位 `reception_audit` opt-inだけで動き、最大512件。項目・操作・提案revision、結果と既知の拒否分類、前後の項目状態/revision、照合できた発信者span、候補が引用中ならそのオフセット、同一通話の発信者文字中に一意に存在する候補や検索範囲外の引用のspan、10〜11桁の番号提案・正規化後番号、および確認時に得られた質問spanとローカル出力範囲を残す。引用は既存の同一通話全文からspanで再構成する。任意のモデル出力・未一致引用・非逐語の候補は新たに保存せず `not-retained` 等とし、実際の値を必ず復元できるとは限らない。出力範囲はAudiosocketへの送出観測であり実聴取ではない。offの通話では追加診断を作らず、設定変更は開始済み通話の設定を書き換えない。秘密や追加音声の収集はしない。
- 独立Reviewで、末尾空白を含む10桁携帯番号が確認・保存・終了案内へ進む経路と、共有復唱の読点後の「これは誤りで」を飛ばして番号を誤確定する経路を公開ローカルWS/Rust検査で再現した。前者は既存の桁読み解析で空白・句読点・読み仮名を含む候補も判定し、後者は共有復唱を現在の項目値と既存の用件補足から成る節として全文照合するよう修正した。自己再点検で直接質問の後続撤回でも同じ誤確定を再現し、単項目でも肯定的な確認述語と許される後続文を照合するよう是正した。未知の節は確認根拠にせず、10桁固定電話・11桁携帯、元の第17回の肯定、否定・後続撤回と部分引用、既存履歴の保全と未保存・終了案内なしを回帰対象にしている。過去の実試行の結果は変更せず、この修正も実通話や実聴取の成功ではない。
- 原 `caller.wav` / `return.wav` は各196秒の専用モノラル録音を保全。今回の実行環境には音声を人間のように聴取する手段がなく、実聴取・自然さ・STTと発話の一致は未評価。`media-fault` の原因も根拠拒否とは別件として未確定で、音声経路の監視は変更していない。
- 次は新しい無指示の自由会話で、診断・全文・履歴・対象WAVを同一通話で照合する必要がある。2026-11-13 15時頃の読取ではwindow `0x100000d` は `ChatGPT`、PID `2705517`、開始tick `18801945`、641×968。公開setupは `finished`、保存キーあり、音声idle、18 admissions/pending 0、`unreflected_unknown` / `allowed=false`。これらは実行前に再確認し、過去と第19回を含む30 USD計画・未知の未反映と停止余裕を評価する。現行 `desktop_dots_trial.py` はtrial19までのrun-dirしか受け付けず、次回用の新しい保存先とadmission境界の追加が必要。古いtrial19の `--execute` を再実行・上書きしない。読取専用の現行CLIは `/home/user/_temp/DenwaMate/.sortie-env/bin/python -B _dev/DenwaMate/tools/desktop_dots_trial.py --check-result /home/user/_temp/DenwaMate/runs/dots-live-trial19-reception-20261113`。修正後の実通話・課金・実聴取はこの作業では行っていない。

### 第17回の実受付と停止結果（2026-11-13）

- 第13回はAPI開始前に失敗したため、今回の新規runは15 admissionsの境界とした。通常Dotsの実画面で、前回と別の用件を自分で決めて自然に話す発信者役を了承した。台詞・順序・回答形式は指定していない。window `0x100000d`・PID `2705517`・開始tick `18801945`・641×968、既定micと通常音声、公開setup idle・保存キーあり・15回/pending 0を実行前に確認した。
- 公開計画・照合では、旧公式CSV観測[非公開]（03:48:29 UTC）と、既知Live usage参考[非公開]・Responses 55件参考[非公開]を区別した。第16回までを含む過去ストレス仮定はLive 3240秒/[非公開]・Responses 210件/[非公開]、次回見込みは[非公開]＋[非公開]、停止余裕[非公開]、既存余裕[非公開]で、比較合計[非公開]。仮定は実請求や上限保証ではなく、第10回の終了未確認と公式観測後の未反映・Responses網羅性不明は残る。公開request/responseは`_temp/DenwaMate/runs/desktop-dots-automation/trial17-budget-*-20261113.json`に保持した。
- 新runで実API開始1回・接続1回、会話148.618秒、Live usage 148秒の後にrunnerは`media-fault`を報告し、Live `closed`・対象channel終了・所有PBX停止・費用記録を観測した。`audio-watch-failed`は今回発生していないので、その固定`reason_code`はない。終了中にcaptureが消失した観測はあるが、今回の媒体障害の根本原因や第16回の`return`例外との同一性は原記録から確定できない。本人取消や自然終話と断定しない。
- 会話文字と保存状態、終了理由の伝播に食い違いがあった。公開状態の3項目は確認待ちで、実受付は未成立。個別の会話内容・履歴は私的な元記録に保持する。
- Dotsの終話後の率直な所感では、文字上は確認の反復がなく用件を伝えやすかった一方、自分が終話挨拶の途中から振り返り始めたと訂正した。保存結果は自分では確認できず、音そのものの記憶がないため聞き取りやすさ・間・声の自然さを直接評価できないと述べた。人間の実聴取も未実施で、WAV、音量、文字を自然さや実聴取の代用にしない。訂正・割込の実用性、有人交代、実回線と人間の電話番の全面代替は未実証。
- 原結果・両154秒WAV・公開履歴・Firefox 154の実UI画像は`_temp/DenwaMate/runs/dots-live-trial17-reception-20261113/`、Dots画面は`_temp/DenwaMate/runs/desktop-dots-automation/`に保持。試行後はアプリmic既定、OS既定入出力、録音streamなし、公開音声idleを観測した。公開予算は16回/pending 0・`unreflected_unknown`、既知Live参考[非公開]・Responses 60件参考[非公開]で、次の有料試行には改めて費用評価が必要。試行後に第17回の捕捉済み設定に関する非課金回帰だけを追加したため最終sourceのfingerprintは実試行時と異なるが、実行挙動は変更していない。第14〜16回の原結果は変更しない。

### 第15回の無応答と第44回の対応（2026-11-13）

- 第15回は接続と挨拶後、caller文字・受付3項目を観測できず300.05秒の上限で終了した。発信者が話さなかったか音路で届かなかったかは確定していない。元結果と左右WAVは保持する。
- [第44回相談](consultation-and-decisions.md)に基づき、質問音声のローカル送出後、発話相当入力・音声出力・必要処理がない状態に暫定18秒、その後同じLiveに一度呼びかけを依頼する。呼びかけの送出を確認した後も18秒応答を観測できなければ未確認を案内し、既存の対象終話・最終化を使う。処理中や応答再開時は止めない。送出の未確認は別に残し、受付完了・相手の自然終話と区別する。
- 専用caller/return PCM、発話相当入力がLiveへ送られた観測、文字、保存状態と終話を別に比較する。音声活動や文字は意味理解・実聴取の証明ではない。実通話での効果は試行結果を別記する。
- 第16回は新しい単回計画・新規runで11:32:51 UTCにAPIを1回開始し、Live接続も1回。会話129.302秒、usage 128秒、Live `closed`、対象channel終話・所有PBX停止・費用記録を観測した。実画面と文字では発信者の自由な相談と返答があり、専用caller/return WAV各136秒を保持した。Live送信直前で発話相当976 frame、外部入力forward 6448 frame、overflow/staleは0を観測したが、これらは意味理解や聴取品質の証明ではない。
- 音路監視の`return`段階でRuntimeErrorを検出し、`audio-identity-or-isolation-changed`で取消・終話した。直前の収集情報だけでは具体的な変化の原因を確定できない。公開履歴は`media-fault`・`frozen`で保存、氏名は確認待ち（内容非公開）、用件「未取得」、架空折返し先は確認待ち（内容非公開）であり受付は未成立。文字上の用件や本人の肯定を保存・確定済みとは扱わない。原`result.json`、両WAVと実画像は`_temp/DenwaMate/runs/dots-live-trial16-reception-20261113/`および`_temp/DenwaMate/runs/desktop-dots-automation/`に保持。アプリmicとOS既定入出力の復旧、capture不在を確認した。
- 第16回では相手の応答が観測されたため、無応答案内の実動作は試せていない。実際の冒頭「ご用件をお伺いします。どうぞ。」が疑問符なしでも質問送出後の待機に入るよう後から修正した。また公開runnerが`reception-complete`と`no-response`を`other`に変換していたため、両理由と案内未確認状態を保持するよう修正した。これらの修正後の実通話・実聴取・実機/有人交代は未検証。
- 第16回直前の公開評価は全14回・pending 0、03:48:29 UTCの旧公式観測[非公開]、既知Live使用量の参考[非公開]、Responses 43件の標準単価参考[非公開]。未反映を含む過去ストレス仮定Live [非公開]・Responses [非公開]、次回見込み[非公開]＋[非公開]、停止余裕[非公開]と既存余裕[非公開]を合わせ計画上[非公開]。第10回の終了未確認、公式観測後の未反映とResponses網羅性不明は残り、請求上限を保証しない。公開登録・照合を`trial16-budget-*-20261113.json`に保持した。
- 試行後の公開状態は15回・pending 0・`unreflected_unknown`。既知Live使用量参考[非公開]、Responses 55件・入力271128・出力16758 tokenの標準参考[非公開]で、旧公式額と後の使用分が重複しているかは不明。次の試行には新しい費用評価と計画が必要。終了後のDots実画面`trial16-postcall-conversation-20261113.png`では、同じ確認の反復は文字記録上なかったが受付完了・保存は確認できず、音の記憶がないため聞き取りやすさ・間を評価できないと述べた。発信者側も「架空です」を繰り返した不自然さを報告した。

### 5分以内の受付を目的とした第14回（2026-11-13）

- 本人の訂正により、5分間話し続けることは目的ではない。第13回はAPI開始0回だったため、有料試行境界12回のまま、新しいrunと新しい単回計画を使った。Dotsには旧5分継続の依頼を訂正し、架空番号の明示を除き台詞・順序・返答形式を指定していない。準備返信と原画面は`_temp/DenwaMate/runs/desktop-dots-automation/trial14-dots-sent-settled-20261113.png`。
- 実行前の公開状態は12回・pending 0・保存キーあり。03:48:29 UTC時点の公式観測[非公開]、過去未反映の仮定Live [非公開]＋Responses [非公開]、今回見込みLive [非公開]＋Responses [非公開]、停止余裕[非公開]、既存余裕[非公開]の比較合計は[非公開]。第10回の終了未確認、後続試行の請求未反映、Responsesの網羅性不明は残り、仮定は請求上限の保証ではない。公開登録・照合の原応答は`_temp/DenwaMate/runs/desktop-dots-automation/trial14-budget-*-public-20261113.json`に保持。
- 新規`_temp/DenwaMate/runs/dots-live-trial14-reception-20261113/result.json`はexit 2。API開始1回・Live接続1回、会話300.066秒、Live usage観測299秒、runner経過305.363秒、停止理由`elapsed-limit`、Live `closed`・対象channel終話・所有PBX停止・費用記録を観測した。5分まで続いたことは受付成功ではない。通話は自然終話ではなく時間上限で停止した。
- 保存された受付では確認待ちの項目があり、架空番号も利用可能な折返し先として確定できなかった。会話と保存内容には食い違いがあり、受付・折返し完了を意味しない。個別の会話内容・履歴は私的な元記録に保持する。
- Dotsは会話後、確認が繰り返され受付を終えられなかったように見えると報告し、音そのものや実際の間は振り返れず音質・遅延は評価できないと明言した（`trial14-feedback-return-image-004.png`）。専用`caller.wav`・`return.wav`は保持したが、この作業環境では実聴取できていない。ASR文字列、録音ファイルの存在、Dotsの文字による事後所感を実聴取や自然さの証明にしない。
- 原結果ではアプリmicの既定復旧は確認したが、専用caller sinkの`audio-release`とOS音声復旧が未確認だった。終話後に当該sink/monitorと録音streamの不使用を照合し、公開`audio-release`を再試行してaudio idle・通常音声の復旧を確認した。原結果は変更せず、別途`subsequent-audio-recovery.json`に記録。
- 第14回の公開観測後、累積は13回・pending 0、既知Live使用秒からの参考額[非公開]、Responses 43件・入力214845・出力12528 token、標準価格参考[非公開]。公式観測は依然[非公開]で、この後の最終請求は不明。追加の有料接続は行っていない。
- 試行後、句点を伴う本人の明示確認と「はい、候補で合っています」の限定形式をRustで受け入れ、疑問・反対の続き・未解決の「この番号」は確認済みにしない。Liveへの指示も同じ質問の反復を避け、未確認のまま完了を断言しない方向へ修正した。ただし第14回はこの後者の修正前であり、修正後の実会話・実聴取・受付完了は未検証。追加情報の保存、漢数字・読み仮名から利用可能な番号への変換、文脈上の相槌による自然な確認は引き続き課題。

### 第13回の5分単回計画（2026-11-13）

- 第12回は実会話74.145秒で停止した原結果・録音を保持する。画面判定不能で停止しない修正と380秒分の録音保持は非課金検査・修正作者の自己再確認済みであり、修正後の実通話成功を意味しない。第13回の開始前境界は12回、pending 0。保存キー本文は読まず、所有8767だけを現在のsourceで通常更新した。
- 同一Personal / Default projectの公式CSVの観測額は2026-11-13 03:48:29 UTC時点の[非公開]（SHA-256 `6121a9476513c09f5c91c7672f8c6d56e575efc7e84aea732edeae9da839c913`）。第11回はLive 45秒・Responses 7件、第12回はLive 73秒・Responses 7件で、ともにその観測より後。第10回の`unconfirmed`と全Responses使用量・請求反映の不確実性を保持する。公式額を現時点の確定額としない。
- 第41回相談で採用した実観測＋仮定付きリスク引当方式を再利用し、第12回の74秒で7件を5分へ外挿した約29件を参考に、次回をResponses 50件・入力30000 token/件と仮定。出力1024/件、Live usage 420秒、停止後120秒・追加10件を見込む。過去全体のストレス仮定はLive 1800秒・Responses 60件・入力30000/出力1024 token/件で、11・12回と旧未確認・未反映を含めて公式額に重ねる。これらは実費・実測上限・強制回数capではない。
- 通常公開setupで新計画を登録・同じCSV観測と再照合した。過去リスク仮定Live [非公開]＋Responses [非公開]、次回Live [非公開]＋Responses [非公開]、終了余裕[非公開]、既存余裕[非公開]、公式観測[非公開]の比較合計は[非公開]。公開状態は12回・pending 0・`within_plan`、30 USDからの計画上余地[非公開]。請求上限保証はない。公開応答・登録内容は`_temp/DenwaMate/runs/desktop-dots-automation/trial13-budget-*-20261113.json`に保持。
- 通常Dotsに台詞・順番・回答形式を指定せず、架空の用件で自由に話すよう依頼し、準備返信を実画面で確認した。対象はwindow `0x100000d`・PID `2705517`・開始tick `18801945`・641×968。以下を作業ディレクトリ`/home/user`から新規保存先で一度だけ前景実行する。これは実施前の宣言であり、実会話や聴取の成功ではない。

  `/home/user/_temp/DenwaMate/.sortie-env/bin/python -B _dev/DenwaMate/tools/desktop_dots_trial.py --execute --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968 --run-dir /home/user/_temp/DenwaMate/runs/dots-live-trial13-five-minutes-20261113`

- **第13回の原結果**：上記を06:03:20.867〜06:03:21.426 UTCに一度実行し、exit 2。`initial`で`RuntimeError`、API開始0回、runnerなし、`audio_restored=true`、音声品質は`not-evaluated`。原結果は`_temp/DenwaMate/runs/dots-live-trial13-five-minutes-20261113/result.json`。通話・録音・受付は始まらず、300秒は未達。公開予算は12回・pending 0のままで、今回の計画による有料admissionは起きていない。
- 開始前に自由発話の準備返信を確認したあと、必要なDots音声設定画面へ戻す操作を忘れた。原画像`_temp/DenwaMate/runs/desktop-dots-automation/dots-live-trial13-five-minutes-20261113-image-000.png`は会話画面で、同じ保存画像を既存`require_original_mic_page`に渡すと`original-app-microphone-not-confirmed`を再現する。原結果には例外本文が保存されていないため、これは原画像とコードに基づく原因診断である。試行後に実UIを音声設定へ移してマイク「既定」を確認し、同じ画面判定も通った（`trial13-after-failure-voice-settings-20261113.png`）。マイク選択や音声routeの変更はしていない。次の操作では実行直前にこの画面を確認する必要がある。第13回の保存先や同じ実行を再使用していない。
- 差分の再確認で旧試行8の誤った親pathの検査を残し直したためsource fingerprintが変わり、上記の公開計画は現sourceに適用できなくなった。所有8767はidleを確認して現sourceへ通常更新した。追加のAPI開始はしておらず、次の別試行では費用・境界の再評価と新計画が必要。

### 通常Dotsへの復帰と第11回の前準備（2026-11-13）

- [第41回相談](consultation-and-decisions.md)と新しい公式明細を採用し、過去の終了未確認を上界証明へ言い換えず、実観測・過去リスク仮定・次回見込み・停止後余裕・既存[非公開]を分ける。単回admissionで計画を消費し、同じ数値条件の再登録は拒否する。観測Responses 10件で停止を要求するがサーバー強制上限ではない。既知usageが仮定を上回れば引当を引き上げる。過去原結果は変えない。
- 実行前に現在の実画面・window/PID/tick/寸法、Dotsの自由発話準備、公開idle・保存キー・10回/pending 0、音声復旧と新観測の公開登録を確認した場合のみ、作業ディレクトリ`/home/user`から、以前の通常入口を次の新規保存先で最大一度使う：`/home/user/_temp/DenwaMate/.sortie-env/bin/python -B _dev/DenwaMate/tools/desktop_dots_trial.py --execute --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968 --run-dir /home/user/_temp/DenwaMate/runs/dots-live-trial11-normal-risk-20261113`。60秒先着・無制限再接続なし、終了と音声復旧、実音声・UI・Rust受付・履歴の別評価を維持する。これは実施前の登録であり、実会話の成功ではない。
- **単回結果**：2026-11-13 04:10:35〜04:11:48 UTCに上記を一度実施、exit 2。Dotsは自由な架空用件の準備を返信し、実UIに55秒の通話終了が表示された。API開始1回・接続1回、Live `closed`、usage 45秒、runner経過52.288秒、channel終話・所有PBX停止・費用記録を観測。経過約50秒でcontrollerが`audio-identity-or-isolation-changed`を記録して停止・終話を要求した。runner側には50秒のmedia deadlineもあるが、例外詳細は原記録にないため停止検知の直接原因は断定しない。原結果は`_temp/DenwaMate/runs/dots-live-trial11-normal-risk-20261113/result.json`。
- **音声と会話の限界**：録音と個別の会話内容は私的な元記録として保持する。復唱・受付完了は確認できず、録音・文字・波形を聴取や自然会話の合格としない。
- **状態・履歴・診断**：公開入口で履歴と受付更新を観測したが、未完了受付を確認済みや人の対応済みにはしない。訂正・割込・受付完了・有人交代は今回実証できていない。個別の履歴は私的な元記録に保持する。
- **終話後の復旧と修正**：runnerの原結果ではアプリmicと音声releaseが未確認だった。仮想mic消失後の実画面は旧選択が利用不可のまま「既定」をfallback表示しており、旧復旧処理は移動した欄を検出できなかった。通話終了・録音stream不在を確認し、実UIで既定を明示選択しcheckmarkを再確認。残った所有caller sinkはstream不在を確認して公開`audio-release`で回収し、公開audio idle、OS既定入出力・物理source unmute、Dots録音0、`audio_restored=true`を再確認した。原結果は上書きしない。該当の実画像を使い、選択deviceが不在で表示上の既定欄が一意のときだけ元の既定へ復旧する局所修正と、通常選択・device残存時の非通話回帰を追加した。修正後の実通話は行っていない。
- **費用再評価**：公開台帳は11回・pending 0・第11回`closed`、過去第10回`unconfirmed`を保持し、単回計画は消費済みで`unreflected_unknown`・次回開始不可。新試行で観測したResponsesは7件、input 19520・output 1450 token、Live 45秒。保守単価で既知分を計算すると約[非公開]だが最終請求額ではなく、元の公式観測[非公開]に新試行が反映済みとも扱わない。新しい公式額・請求残高は未取得で、連続試行しない。
- 本人の訂正により、以下の過去の隔離・同profile検査は履歴であり、次の実会話の必須条件ではない。通常Dotsのwindow `0x100000d`・PID `2705517`・開始tick `18801945`を実観測し、既存の会話画面と音声設定を操作した。実画像 `resume-voice-settings-20261113-0329.png` ではアプリのマイクは「既定」。入力の選択は変更せず会話画面に戻した。OSの既定入出力は従来のALSA analog、物理入力muteは解除状態、録音streamは0、`dm_dots_` sourceと所有audio journalは見つからなかった。既存Dots・別アプリ・録音・原結果は停止・削除していない。
- 第10回後の通常runnerはrun名を第10回までに限定していた。同じ入口の第11回前準備は修正前に引数拒否、exit 2。第11回の新規run名と過去10回境界を受理し、第10回で使ったアプリ内マイク選択・復旧とreturn監視を再利用できるようにした。第10回だけのLive先頭音声captureは第11回へ自動継承しない。保存済み設定の一致、単回接続、公開費用gateや60秒条件は緩めていない。
- 前準備で他の操作が既に`running`の模擬公開応答を返す場合、旧runnerが観測だけのつもりで`cancel`していたことを再現した。初回応答の拒否または受信失敗では観測socketだけを閉じ、既存操作のcancelや音声releaseを行わないようにした。これは他の操作の保全であり、新しい二重起動防止や隔離機能ではない。所有した試行での既存の取消・終話は維持する。
- 実UIのマイク欄を確認したうえで、同じ入口・window・寸法の前準備を `_temp/DenwaMate/runs/dots-live-trial11-normal-20261113/result.json` と修正後の別run `_temp/DenwaMate/runs/dots-live-trial11-normal-20261113-after-fix/result.json` に保存した。03:29:37〜03:29:38 UTCおよび03:32:36〜03:32:37 UTC、どちらもexit 2。公開状態は保存キーあり、setup/audio `idle`、過去10回・pending 0・`plan_unconfirmed`・`allowed=false`。Dots発信、音声準備、API開始は0で、音声復旧判定はtrue。修正後は拒否した観測socketに対するcancel/status/releaseも行わない。結果照合は両方とも前準備停止の確認であり、実通話成功ではない。
- 公開記録上の公式観測はPersonal / Default projectの2026-11-12 14:12:35 UTC時点で[非公開]・Live 402秒。後の組織日次集計も同額だが対象範囲が異なる。第10回は最終化`unconfirmed`・最後のusage 44秒を保持し、未反映額とResponses完全性は不明。旧引当と次回見込みは仮定であり、今回の現在残額や請求保証ではない。作業側の指定ブラウザは`browser.disconnected`で新しい公式値・費用相談を取得できていない。公開gateを迂回・私有台帳変更せず、接続可能な指定ブラウザで重要な費用判断を続ける。
- 正式checkの指定Pythonは欠けていたが、既存の`/usr/bin/python3` 3.14.4と`websockets` 15.0.1・PyQt6は利用可能だった。追加インストールせず、`_temp/DenwaMate/.sortie-env/bin/python`から既存Pythonへのsymlinkを作成し、既存runtimeと資料を削除せず再利用した。正式checkは実会話や実聴取の代替ではない。
- 初回の登録checkは8件中1件失敗、28.566秒・exit 1。コンパイル失敗検査が旧`subprocess.run`を模擬し、現在の`Popen`を模擬できず、想定したコンパイル失敗前に実際のfixture側startupへ進んだ。検査を実際の`Popen`と`wait`の表現に合わせ、compiler非zero・connector未開始・人側thread/socket解放を既存subtestで確認した。局所再検査は1件、0.104秒・exit 0。初回失敗は残し、正式check全体の再実行結果とは区別する。
- 現時点では新たな自由発話、聴取、自然さ・応答速度・訂正・割込、受付確定保存、実HGW/携帯/HFP/Windows・有人交代は未検証。第10回に文字上の往復と3項目確認待ちは観測されたが、実聴取・完了とは区別する。

<a id="private-key-budget"></a>

### 実Dots限定起動の継続：識別喪失時の保留（2026-11-13）

- 保持済み実画像 `_temp/DenwaMate/runs/dots-noncall-isolation-v2-preflight-visible-20261113.png` は、入力欄が空で電話開始アイコンのあるDots画面である。現在のwindow `0x100000d`・PID `2705517`・開始tick `18801945`と`SingletonLock`を再照合し、管理対象window一覧で同profileの表示が一つであることを前後snapshotで確認した。これは表示されない未保存状態やsnapshot間の変化、全processの網羅的な確認ではない。公開setup/audio/consoleはidle、host capture数0、通常音声の復旧判定true、予算は10回・pending 0・`plan_unconfirmed`で開始不可だった。idleは両gateの閉鎖応答や再開始を防ぐleaseではない。
- 同型の私有capture metadataで、観測が不正でも旧`PrivateCaptureWatch.observe()`は例外を捨て、両gateと終話の後にcapture不在だけで所有releaseを呼ぶことを再現した。修正後は不正観測・識別喪失を記録し、両gateと終話・不在照会を試してもreleaseを保留する。正常な停止要求で、エラーがなくcapture不在も確認できた場合のreleaseは維持する。これは実Dotsや実gateへの接続ではない。
- 同profile判定は従来の対象window一件とlockだけでは、同じprofileを名乗る別管理windowがあっても受理した。同じX11 property形式の再現に対し、管理window一覧の前後一致、各`WM_CLASS`の明確な取得、対象profile window一件を要求するようにした。これはwindowとlockの時点照合であり、別のPID namespaceや実アプリの安全なsingleton再起動を証明しない。
- 変更後の `python3 -B _dev/DenwaMate/tools/check_pipewire_routes.py --check-link-policy` はexit 0・25.848秒。私有仮想captureのsource喪失後、模擬両gate・模擬終話を要求し、capture不在でも模擬releaseを保留した。所有processの回収エラーと保持processは空、同runtimeのsocket/fifoは検査後に見つからず、host音声設定の前後metadataは一致した。このfixtureの別経路で行った模擬desktop releaseと実Dotsの復旧は別である。出力monitorへのfallback負例とhost IPv4の開始・終了時比較だけという制約は残る。
- 後の同checkは `lp-jpjc6qyf` でexit 1・`unconfirmed`。所有sandbox launcherの終了待ち後にnamespaceの`/proc/.../stat`が`ProcessLookupError`（ESRCH）となり、保留された。同run記録のdaemonとcapture PID群・保留namespace PIDは後に不在だったが、残った所有Xvfb `4035812`と親bwrap `4035811`は、今回runtimeへのbind、実行名、親子関係、開始tick、X lockのnamespace PIDを照合してからXvfbにpidfd経由でSIGTERMを送った。両processとX lock/socketの消滅を確認し、原失敗結果は変更しない。通常音声と旧Dotsの公開状態も再照合した。実Dots・他アプリにはsignalしていない。
- `stop_owned()`の同型診断では、終了待ち後のnamespace statだけでなくchildren一覧読取でもESRCHがそのまま外へ出ていた。ENOENTと同様、namespace init消滅を照合してlauncher待機・namespace消滅確認を続行するようにした。children照会失敗時にinitが生きている、または再利用されている場合は保留する。これは今回の実失敗の記録と同型の再現であり、変更後の再検査は別に判断する。
- **実アプリ操作は未実施**：実session supervisor、実Dots PID/子processとcaptureの照合、実gateへの接続、正常終了・同profile再起動と所有資源の実復旧は未実装または未検証。実行中のhost IPv4変更を含む音声迂回の遮断と、両gateを閉じたまま再開始させない条件も確認できていない。実行前の安全条件が成立しないため、旧Dotsを閉じず未実装`--execute`を再実行していない。新しいv2結果・起動後/復旧後画像は作成していない。旧結果と画像は保持する。成功結果を受け付ける実起動・同profile/隔離・復旧の検証も未実装で、blocked結果の整合性を実起動成功としない。実通話・録音・新paidはなく、自然会話・聴取・受付・交代は未実証。

### 実Dots限定起動の継続：監視部品の修正と未達（2026-11-13）

- 実行前に同じwindow `0x100000d`・PID `2705517`・開始tick `18801945`、公開`WM_CLASS`と`SingletonLock`の対応を再確認した。公開setupとaudioは`idle`、公開consoleも`idle`、host capture数0、通常音声の復旧判定true、費用判定は過去10回・pending 0・`plan_unconfirmed`で開始不可だった。これは時点の観測であり、明示的な両gate閉鎖の応答や後から開始されない保証ではない。保存キー本文、旧process環境とprofile内容は読んでいない。
- 今回のXwayland直接画像 `_temp/DenwaMate/runs/dots-noncall-isolation-v2-preflight-20261113.png` は黒く、状態判断には使えない。対象を再照合してactiveにした後、Spectacleで排他保存した `_temp/DenwaMate/runs/dots-noncall-isolation-v2-preflight-visible-20261113.png` は実画像で、空の入力欄と電話開始アイコンを確認した。どちらも保持する。旧個体は終了しておらず、画面以外の未保存内容や認証状態の維持は証明していない。
- 同型の私有Pulse metadataでは、修正前のcapture照合が`corked=true`、`mute=true`、値欠落も受け入れた。また、snapshot取得が例外になった場合は`observe()`の呼出し前に抜け、両gateの再要求と終話が起きなかった。修正後はcaptureの`corked=false`・`mute=false`を必須とし、取得を含む`observe_from()`で例外時に両gate・終話を試し、取得喪失時の所有releaseは保留する。中断も両gateを試してから再送出し、失敗を成功へ変えない。これは監視部品と仮想fixtureの改善であり、実Dotsへ接続済みではない。
- 公開preflightはsetupだけでなくconsole状態も読み、setupを前後に再取得して変化を拒否する。これは排他leaseや全時点の監視ではない。v1結果の検証は、実装不足の3 blockerが欠けた`preflight-blocked`や、観測上の非idleとblockerが矛盾する記録を拒否し、実起動証拠のない成功も引き続き拒否する。元の20261113結果は保持し、従来のblocked整合性検査を通すことは実起動の成功ではない。
- 既存の仮想`--check-link-policy`では、実際の私有Pulse/PipeWireのinventory取得も`observe_from()`の中に移した。私有runtimeは短い `_temp/DenwaMate/.sortie-env/pw/` に分離し、runtimeのIPCをsource成果物に含めない。`lp-5sndfo7h` のrunでは仮想source消失と模擬gate・終話・releaseの順序を確認し、所有processの回収エラーと保持processは空だった。これは実アプリ、実gate、実復旧、全瞬間の遮断を検証したものではない。私有出力monitorへのfallback負例と、host IPv4の開始・終了時比較だけという制約も残る。
- その後の同じ仮想検査 `lp-sotl7o_e` は`client_ProcessLookupError`でexit 1、結果は`unconfirmed`だった。終了確認不能として保持されたfixtureと所有daemonの記録は上書きしない。記録されたPID群は後に不在だったが、別途残っていたXvfb `3942325` と親bwrap `3942324` については、実行引数の当該runtime bind、実行ファイル、親子関係、開始tickとX lockのnamespace PIDを照合した後、所有Xvfbだけにpidfd経由でSIGTERMを送った。両processと当該X lock/socketの消滅、当該runtimeにsocket/fifoがないこと、通常音声と旧Dots個体の維持を確認した。実Dots・他アプリへの強制終了は行っていない。
- 同型の再現では、fixtureのchildren一覧取得後に子が終了して`pidfd_open`が`ProcessLookupError`を返すと、旧`stop_owned()`はlauncher待機もnamespace消滅確認もせず全体を保留した。pidfd取得後の`/proc`読取時に消える`FileNotFoundError`でも同じ未処理を再現した。修正後はこれらの競合だけでPIDを再利用してsignalせず、launcher待機とnamespace消滅確認を続行する。namespaceが残る場合は従来どおり保留する。先の実失敗の内部発生位置は記録されておらず、同じ原因と断定しない。
- **実アプリの未達**：私有session生成、実Dots PID/子processとcaptureの照合、実gateへの接続、正常終了後の同profile再起動・認証維持・所有資源回収は未実装または未検証。host IPv4途中変更を含む迂回遮断も完成していない。安全条件を満たさないので旧Dotsを閉じず、未実装の`--execute`も再実行していない。新しいv2結果・起動後/復旧後画像は存在せず、対応する結果検証を成功として扱えない。実通話・録音・新しい有料APIは行っていない。自然会話、聴取、受付、交代は未達のまま。

<a id="trial10-consultation-39"></a>
### 第39回後：実Dots限定起動の事前停止（2026-11-13）

- 現在の実画面 `_temp/DenwaMate/runs/dots-noncall-isolation-preflight-spectacle-20261113.png` ではDots会話の空の入力欄と電話開始アイコンが見える。window `0x100000d`・PID `2705517`・開始tick `18801945`を再照合し、公開`WM_CLASS`のprofileと`SingletonLock`の所有PIDが対応した。表示中以外の未保存状態や認証内容を調べたわけではない。最初の `_temp/DenwaMate/runs/dots-noncall-isolation-preflight-20261113.png` はXwayland直接取得が黒画面になった失敗画像であり、実画面の証拠にしない。両画像とSpectacleの原本は保持し、良好な画像は排他的に新規保存した。
- 現在の公開setupは保存キーあり、試行10回・pending 0・`plan_unconfirmed`、setup/audioともidle。通常既定音声の復旧判定はtrue、ホストcapture数は0だった。公式費用観測と未反映不明、合計30 USDを別々に維持し、この観測を次の課金開始許可にしない。鍵本文・private ledger・旧processの環境は読んでいない。
- 既存 `Trial.verify_devices` は一致する私有仮想source/sinkを与えても、ホスト物理sourceがないため `audio-identity-or-isolation-changed` を返すことを同じ型の非音声データで再現した。仮想専用音路向けにPulse/PipeWireのsource・sink・capture・link個体を照合する部品を追加した。許可source確定前はgateを開かず、source/個体消失や別source移動で両gate・終話を試し、capture消滅と停止操作が確認できない場合は所有releaseを保留する。gate/UI/releaseはfixtureと模擬callbackであり、実Dotsには接続していない。ポーリング間の瞬時遮断も保証しない。
- 指定の `python3 -B _dev/DenwaMate/tools/dots_isolated_launcher.py --execute --result _temp/DenwaMate/runs/dots-noncall-isolation-result-20261113.json` は一度だけ実行し、01:27:45.927〜01:27:46.022 UTC、exit 2、`preflight-blocked`。CLIは結果を排他保存した。実アプリ向けの私有session supervisor、実captureとgateへの接続、通常終了・同profile復旧の監督がまだ未実装だったため、旧Dotsの終了も新しい実Dotsの限定起動も要求しなかった。これは実アプリの遮断・認証維持・通信・非合流の成功ではない。旧個体を閉じていないので起動後や復旧後の画像は存在しない。
- 仮想source消失を使う既存`--check-link-policy`にも、所有`parec`の実際の私有Pulse/PipeWire inventoryを新しい照合部品へ渡し、模擬gate・終話とcapture消失後の模擬releaseを調べる範囲を追加した。所有fixtureの結果は実Dotsのcaptureや復旧の証拠ではない。次の作業は、この事前停止結果を上書き・同じ単回操作を再実行せず、物理境界を成立させる実sessionの生成・個体照合・通常復旧と監視接続を完成させること。実通話・録音・新しい有料APIは行っておらず、自然会話・聴取・有人交代も未実証。
- 追加後の登録`--check-link-policy`は3回exit 1。私有fixtureの実captureを新しい照合部品が確認できず停止した。`_temp/DenwaMate/runs/pw-link-policy-{6c64k1g5,8xeh6fsa,37ywcr96}/result.json` はいずれも`unconfirmed`で、所有processの回収エラーと保持processは空だった。診断では、`parec`のprocess名は`parec`だがPulseが報告した実行ファイル名は実体の`pacat`だった。fixture所有processのexeとインストール済み`parec`の実体を照合するよう修正する。元の失敗は成功に変更しない。
- 実体名の照合後、登録`--check-link-policy`はexit 0・25.831秒、`_temp/DenwaMate/runs/pw-link-policy-6a6mu5lc/result.json` は所有processの回収エラー・保持processとも空だった。上記の私有capture照合とsource消失後の模擬停止も同runのassertionを通ったが、実Dotsではない。後続で、watch作成時に既に閉じていると仮定せず両gate閉鎖を実際に要求し、片方でも失敗したら両gateを試したうえで停止・release保留する処理を追加した。後続候補の検査は別途実行する。

### 第39回後：初回captureと停止要求の照合（2026-11-13）

- **実Dots用の通常終了部品（未接続）**：fixtureの子process回収を実アプリへ転用せず、対象window・PID・開始tick・実行ファイルを再照合し、window managerへ通常closeを要求する部品を追加した。要求前にpidfdで個体を固定し、終了と`SingletonLock`の自然な解放を両方確認できなければ保留する。lock削除やsignalは行わない。検査は合成状態のみで、旧Dotsにはcloseを送っていない。私有sessionの起動・実capture/gate・通常再起動は未接続であり、限定起動も実会話も未実施のままである。
- 私有Pulse/PipeWire監視用metadata取得を実sessionでも利用できる共通部品に切り出し、既存rootless fixtureの実virtual streamを使う`--check-link-policy`はexit 0（25.919秒）。同fixtureでgate・終話は模擬であり、実Dotsの監視接続の証明にはならない。fixtureは独自の終了処理を持つため、生きた実アプリをその配下に置いてそのまま回収することもできない。実アプリ用のライフサイクルと認証・復旧の確認は引き続き必要である。
- 私有captureの申告PIDを、所有namespaceのinit開始tick、子孫の親子関係・PID名前空間・実行ファイルへ照合する共通部品を追加し、既存fixtureの`parec`に接続した。親子関係とtask一覧の前後照合が変化・取得不能なら拒否するが、Pulseの自己申告値自体をカーネル認証へ変えるものではなく、snapshot間の変化を完全には防げない。`--check-link-policy`は実virtual streamでexit 0（25.686秒）、実Dotsの子孫・captureとは区別する。
- 同じPIDの別個体を見逃さないよう、この照合を私有captureの各観測へ接続した。所有fixtureの実virtual streamによる`--check-link-policy`はexit 0（25.512秒）。合成回帰では開始tick変更時に両gate閉要求・終話要求へ進み、releaseしなかった。これらは実Dotsや実gateへの接続ではない。
- 既存rootless sessionが生きている間に別所有者のcallbackを受ける接続口を設け、実アプリはfixtureの`stop_owned`対象に入れず、生存・capture消失が未確認なら私有環境ごと保留する。現在の旧Dotsとsingletonが残る場合に起動要求を拒否し、fixtureを通常回収する診断はexit 0。実アプリ起動・gate・通常復旧の実装や根拠を代替するものではなく、CLIは引き続き未実装として停止する。
- 私有X11にはwindow managerがないため、所有Qt fixtureへの`WM_DELETE_WINDOW`を既存検査内で試した。初回はsandbox内close送信コマンドがexit 1となり、stderrを取得していないため原因は確定していない。fixtureは回収された。`libX11.so.6`を明示した後の再検査では、同じ所有Qt windowの通常終了と仮想音路の回収がexit 0。これは実Dotsの終了・認証・再起動の確認ではない。
- 私有session終了確認後に、元のdesktop entryを一度だけ起動して新window・PID・singletonを照合する通常復旧部品を追加した。失敗や応答不明の要求は再送・強制終了しない。実起動を防ぐためには呼び出し側が起動期間を通した同profileの実排他を提供する必要があり、現在はその実排他は未実装である。合成回帰で未確認時の起動禁止と重複要求拒否を確認したが、実desktop entryはまだ起動しておらず、再起動後の認証維持も未確認である。
- 旧個体の終了・lock不在を一度確認した直後に、別の通常起動が同じprofileへ競合する可能性を検討した。私有networkからhostのsingleton通信が使えないため、競合時の動作を通常のsingleton保護と同一視できない。これは実競合やprofile破損の観測ではなく、起動前の未検証リスクである。接続口の実アプリ起動は現状未武装にし、lockの強制操作・profile/authのコピーをしない。第39回とは異なるこの競合の具体的な扱いについて指定先へ追加相談を試みたが、内蔵ブラウザは`[browser.disconnected]`でtab一覧取得前に接続不能だったため未送信・未回答。既存の第39回回答は保持し、再送済みとは扱わない。
- 公開[Chromium上流mainの`process_singleton_posix.cc`](https://chromium.googlesource.com/chromium/src/+/main/chrome/browser/process_singleton_posix.cc)には、socket接続失敗時にlockのPIDを調べ、条件によりlock unlinkや`SIGKILL`を行う経路がある（取得原文 `_temp/DenwaMate/downloads/chromium-process-singleton-main-20261113.cc`、SHA-256 `24b462dd5926703103ff881757749dd47d2e89941604c4e9669c5fb0372a88d4`、22–38、813–864、1124–1161行）。上流mainの挙動であり、このインストール済みappの正確な実装・実行到達を証明しない。だが単回のlock不在snapshotだけを排他保証とする根拠はないため、既存profileを隔離環境へ書込可能にbindする実起動は未武装のままにした。既存Dots・profileに対する操作は行っていない。
- インストール済み`/usr/lib/chatgpt/ChatGPT`の静的binary（SHA-256 `fff8758ae84820cce7335aa162cb308469e68f612770b1537c8d42924b54291f`）には`SingletonLock`、`SingletonSocket`および上流にも現れる`Chrome.ProcessSingleton.TerminateProcessErrorCode.Posix`文字列があった。文字列の存在は到達可能性・挙動・上流mainとの完全一致を証明しないが、無関係な一般論としてリスクを捨てる根拠にもならない。processの環境・資格情報・profile本文は読んでいない。
- [第39回の指定相談](consultation-and-decisions.md#trial10-consultation-39)を採用する。物理入力や既知のhost音路・ALSA・portalの遮断は維持し、私有出力monitorへの移行はecho停止条件として分離する。全monitor選択の事前禁止を非通話起動条件にはしないが、監視やmuteだけで物理入力の禁止を代替しない。
- 修正前の同型metadata診断では、許可source index `7`に対して最初のcaptureが`88`でも、初回`sample_streams('call')`は返却され、その後の出力選択まで拒否されなかった。初回から実captureのsource・corked・muteを照合し、許可sourceではない場合は出力選択やAPI開始へ進まず停止経路へ入れる。前後snapshot間の瞬間的な移動を検知できる保証ではなく、物理遮断の代替でもない。
- 取消は従来、runnerへstop eventを立てるだけで応答し得た。現在作成済みの外部callerとAI peerがある場合は、両者の既存gateを取消応答前に呼び、片方が失敗してももう片方を試す。gate失敗は取消成功とせず、Dots終話と所有meter停止を試みる。HTTP状態の取得や`ending`表示をgate要求の前提にしない。既存の公開setup socketと架空のcaller/peerで応答順と失敗応答を検査した。さらに同型のrunner診断では、停止event後に遅れて届いたpollがadapterを起動したため、停止済みのpollではconsoleへ取消を伝えadapter起動を要求しない。停止と起動が同時に競合する全時点の原子性、進行中frameやprocess間の非同期処理を含む完全な瞬時遮断、実Dotsのcapture終了・所有設定復旧はまだ実証していない。稼働中の8767は変更後に再起動していないため、新sourceの挙動を現用processへ適用済みとは扱わない。
- 既存のrootless私有PipeWire検査では、同じ仮想source消失・capture消滅の後に、実装されたdesktop watchと取消処理へ観測を渡し、caller/AI gate→模擬Dots終話→capture消滅の確認→模擬所有releaseの順序を検査する。UI・caller・peer・releaseは模擬で、物理音声・実Dots・実通話・録音・課金を使わない。仮想出力monitorへfallbackする負例は引き続き保持する。
- 現用window `0x100000d`・PID `2705517`・開始tick `18801945`を再照合し、対象録音stream 0を確認。実画面を新規私有directoryに撮影し、原bytesを `O_EXCL|O_NOFOLLOW` で `_temp/DenwaMate/cache/dots-39-preflight-exclusive-20261113-0005.png` へ保存して直接点検した。表示中の入力欄は空で電話開始アイコンが見えたが、非表示の未保存状態までは証明しない。先のX11 `grabWindow`画像 `_temp/DenwaMate/cache/dots-39-preflight-20261113-0004.png` は黒く、状態判定には使わなかった。旧個体の通常終了、profile変更、再起動は行っていない。
- **後続の範囲訂正**：下記の「禁止違反」「Firefox fixtureの保留」は、担当AIが実Dots・他アプリを守る制約を所有fixtureの全子processにまで広げて解釈したものだった。本人の既存要求を変更したものではなく、過去の仮想fixtureへの3回の`SIGKILL`と報告の食い違いはそのまま保持する。実Dots・他アプリ・認証情報の保護を維持し、所有Firefox fixtureを常に拒否するガードを実行可能ファイルの事前確認に変更した。Firefoxの内部終了処理を安全性の証明とはせず、所有プロセス群の通常回収と不明時の保留を維持する。現候補の統合検査と実Dots限定起動は別途確認が必要である。
- **統合検査の失敗と所有回収**：Firefoxの保留解除後、API設定検査は30件成功したが、続く仮想音路 `--execute` は `audio command exit unconfirmed` と回収未確認でexit 1となった。対象は架空のUI・専用仮想音路であり、実Dots・物理音声・実APIではない。終了したfixtureのjournal `dots-audio-38065.json` とmodule/device/serial、未使用port・対象process終了を照合し、既存`recover()`で専用3 moduleを回収。外側の所有仮想module `536870919` もID・名前・default不使用・stream不在を照合して回収した。失敗を成功へ書き換えない。
- **並行照会の修正**：同一`ExternalAudio`の正常な実行中コマンドを、別threadからの同時照会が未確認の過去コマンドと誤認する状態を既存test内で再現した。コマンドの所有とpending markerの確認を直列化し、実際のtimeout後は引き続き同じchildの終了確認まで保留する。上記統合失敗との関連は同型の再現であり、統合再検査の結果と区別する。
- **検査内の禁止操作との衝突**：登録された `--check-link-policy` の既存fixtureには所有する仮想captureのlauncherに`SIGKILL`を送る負例があり、事前に禁止との衝突を見落としたまま本作業で3回実行した。いずれも対象はfixture所有の仮想processであり、実Dotsや他アプリの強制終了ではないが、「強制killは禁止」に対する見落としとして隠さない。以後この操作を繰り返さない。検査後に排他画像と本記録を追加したため、直前の2登録checkのexit 0を最終候補に対するfreshな正式証拠と断定しない。既存の仮想負例自体は削除せず、禁止を守りながら登録検査・証拠をどう成立させるかは未解決である。
- **強制終了の報告訂正と現在の保留**：前担当の3回について、強制killを行っていないかのような報告は上記のfixture launcherへの`SIGKILL`と一致しない。実Dots・他アプリへの強制終了ではないという対象範囲も、3回の禁止違反も、過去の結果を変更せず保持する。新候補ではその負例は実行せず、通常停止によるcapture消失を別の観測として扱う。両者は同じ試験ではなく、強制終了後の挙動は新候補では未検証である。既存のsource消失・両gate・復旧の順序assertionは残したが、新候補の実行結果ではない。
- **正式検査の新たな障害**：インストール済み`geckodriver`は`0.37.1`。公開の[Mozilla runner実装](https://searchfox.org/firefox-main/source/testing/mozbase/rust/mozrunner/src/runner.rs)と[0.37.0変更履歴](https://github.com/mozilla/geckodriver/releases/tag/v0.37.0)には、Firefoxの終了・接続失敗時に強制killへfallbackする経路がある。インストール済み版と公開sourceの正確な差は未照合だが、外側の`kill()`削除だけではこの内部動作を防げない。Firefox fixtureと、それを含む`--execute`はプロセスや音声moduleを作る前に明示的に保留する。正式3コマンドは安全化と登録順の条件を満たしてから実行する必要があり、この候補ではいずれも未実行・未検証である。今回の安全化候補、プロセス終了と所有回復も実機確認済みとは扱わない。保留解除には同じ公開UI検査を維持しつつ、fixture子processへの強制killを防ぎ、正常終了と未確認時の資源保全を検証する手段が必要である。
- **残る依存**：既存fixtureは実Dotsのlauncherではなく、同profile・singleton・実PID/子process・認証・private音路と通信先の成立は未確認。既存`Trial.verify_devices`はhost側の物理sourceの存在・muteを要求し、既存`pactl`呼出しもhost音路を参照するため、hardware-free private coreにそのまま適用できない。限定起動用の所有と接続先の橋渡しは未実装で、fixture合格を実アプリ音路への接続と見なさない。実非通話起動の具体command/cwdと結果確認recipeも未確定・未登録で、これらを整える前に旧個体を終了していない。別profileや認証移植、lock強制削除、他アプリ停止、強制killへ迂回しない。これは自然会話・聴取・受付・有人交代の成功ではない。
- **終了と費用の区別**：第10回の保持済み`result.json`は接続試行1回、経過60.097秒、最後のLive usage 44秒、`finalization=unconfirmed`で、`expires_at`はその結果内に見つからない。対象runnerの`session.started`処理はsession IDと開始状態を扱うが、expiryを保存していない。公式[Live reference](https://developers.openai.com/api/reference/resources/live)は`session.started.session.expires_at`をUnix秒での期限と定義する一方、[終了手順](https://developers.openai.com/api/docs/guides/live-conversations#usage-and-graceful-close)は`session.closed`と最終usageを区別して待つよう求める。失われたexpiryを再接続で補わず、RealtimeやSIPの時間制限をWebSocket Liveの当該実試行へ転用しない。Live期限が仮に判明しても別のResponses処理や最終請求の上限にはしない。
- 新しい公式CSV `_temp/DenwaMate/downloads/cost_2026-10-13_2026-11-12-observed-20261112T235721Z.csv` は31日・31行、SHA-256 `07f26b5406d2fa4485ab271822d766591b7b85c7c4d065e6ff1358da92e2daf8`、組織日次合計[非公開]。`project_name`・`line_item`・`quantity`は全行空で、新しい同project内訳や全額反映・最終確定の根拠ではない。旧CSVのPersonal / Default projectの14:12:35Z時点観測と金額が同じでもscopeは同一としない。[公式usage説明](https://help.openai.com/en/articles/10478918-reviewing-api-usage-and-costs)はUTCとproject selectorを分け、[費用説明](https://developers.openai.com/api/docs/guides/voice-latency-cost)はLive秒数とResponsesを別計上する。未反映・終了の不明、原事故、全10回込み30 USD、`gpt-live-1`/`harema`・managed `gpt-6-luna`・出力1024・経過/usage各60秒先着・単回接続、`plan_unconfirmed`を維持し、未知を0や保証上限にしない。

<a id="trial10-consultation-38-budget"></a>
### 第38回後：終了未確認を残した公式観測（2026-11-12）

- **再起動後のWebUI復帰（2026-11-12 23:41 UTCの観測）**：8767の待受・当該音声journal・Dots/DenwaMateの録音／再生stream・専用音声deviceがないことを確認し、通常の`python3 -B _dev/DenwaMate/tools/poc_server.py --port 8767 --mock-transport websocket`で所有serverを起動した。127.0.0.1:8767の所有PIDは`3710828`。確認時8765/8766にも待受はなかったが、両portやDots、他アプリは操作していない。他アプリの再生streamは存在し、対象音声として扱っていない。
- 同時点の公開setupは保存キーあり、setup・音声とも`idle`、adapter未開始、過去10回・pending 0、第10回`unconfirmed`を保持。有料開始の判定は`plan_unconfirmed`で許可されず、未反映引当とResponses使用量の完全性は不明。保存済み公式観測は2026-11-12 14:12:35 UTC時点の[非公開]であり、現在の確定請求額ではない。キー本文・私有台帳を直接読まず、実8767のreset・実録音・実通話・有料API・実費再照合は行っていない。WebUI復帰は実通話・自然会話・聴取・受付・実交代の実証ではない。
- 第10回の公開結果を先に`_temp/DenwaMate/runs/budget-observation-before-mfdfrdky/public-before.json`へ新規保全した。`finished`、保存キーあり、音声idle、pending 0と対象の録音/再生stream 0を確認後、所有8767だけを公開resetと通常終了・再起動した。後続のsource変更後も、公開idle・音声idle・対象stream 0・同一所有個体を再確認して8767だけを再起動した。旧8765/8766、キー本文、私有費用台帳には触れていない。
- 既取得CSVを再取得せず再利用し、Personal / Default project、2026-11-10開始、実際の取得時刻`2026-11-12T14:12:35Z`までの観測[非公開]を公開`reconcile-budget`で保存した。日次bucketの将来終端は取得・確定時刻にしない。計10試行・pending 0、Live 402秒、旧9回からのLive増分54秒と第10回runner 44秒の差、遅延反映と最終額の不明は維持する。旧観測[非公開]も保持し、第10回`finalization=unconfirmed`と原結果は変更していない。
- source変更後、同じ観測を新processの公開操作に結び直した。再結合用スクリプトは観測の保存自体が`ok=true`だった後、履歴件数を1件と誤仮定してexit 1になった。金額表記の異なる同額観測も旧記録として残ったため履歴は2件であり、後続の読取専用statusで保存額・旧観測・同額履歴・終了未確認・開始拒否を確認した。出力は同runの`public-observation-response.json`、`public-final-rebind.json`、`public-final-status.json`に保全した。
- 保存失敗時に新設したLive/Responses別引当の旧表示が残らないよう修正後、対象stream 0・公開idleを再確認して所有8767だけ通常更新し、同じ観測を公開操作で再結合した（`public-display-fix-rebind.json`）。実根拠がないため新計画の登録は行わず、未知の次回Live見込みも金額で表示しない。
- 同型の架空記録で、接続回数が不明でも1接続を仮定した引当を返す経路を追加で再現した。終了不明の試行に単回の引当を使うには実記録の接続回数が1と確認できることも要求し、不明を0や1と決めつけない。修正後の所有8767を同条件で通常更新し、観測を公開操作で再結合した（`public-count-fix-rebind.json`）。
- 現行の実試行について、終了不明のLive・Responsesそれぞれの独立した上界根拠は確認できていないため、旧120秒・8回の仮定を新sourceの計画に登録していない。公式観測は保存済みだが有料開始は`plan_unconfirmed`で停止し、未反映引当は不明のまま。実Dots録音・通話・有料APIを開始しておらず、自然会話や安全な実音路の実証ではない。

<a id="trial10-consultation-38-rootless"></a>
### 第38回後：通常再起動に向けた隔離条件の確認と保留（2026-11-12）

- **今回の実画面と現用状態**：`0x100000d`・PID `2705517`・開始tick `18801945`を再照合し、実画像 `_temp/DenwaMate/runs/dots-sandbox-launch/preflight-1794525743503172694.png` と診断後の `post-diagnostics-1794526132967416765.png` でDotsの空の入力欄と電話開始アイコンを確認した。診断前後とも対象processと子孫の録音・再生streamは各0、録音stream全体も0だった。既定入出力、module、source/sink個体・mute・volumeの前後snapshotは一致した。これは画面に見えない未保存状態やsnapshot間の変化を証明しない。旧個体は通常終了せず、profile・認証を変更していない。
- **再生成後と明示monitorの区別**：既存の非課金`--check-link-policy`と同じprivate PipeWire/Pulse・rootless X11/network fixtureを、対象profileや実音声を渡さず診断した。source再生成後の既定は`fixture_output.monitor`で、ruleを受けないdefault `parec`は`fixture_output` nodeへ接続した。さらに、3つの禁止propertyを与える同じ名前付きfixture ruleを受けた`parec`でも、`fixture_output.monitor`の明示指定はその出力nodeへ接続した。両者は実Dotsの挙動ではなく、名前付きruleだけではどちらの経路も防げないことを示す負例である。既存checkは両linkとstream propertyを個別に検査・記録し、再生成後に既定が許可sourceへ戻る環境ではその実際の既定先を記録する。変更前診断のfixture結果は `_temp/DenwaMate/runs/dots-sandbox-launch/p-gmmgs2fj/`、変更後の焦点検査の構造化結果は `p-ypz8zhsk/sandbox-fixture/result.json` に保持した。
- **小さなOS設定案と区切り**：private WirePlumberの`node.features.audio.monitor-ports=false`を全体へ適用した診断は、private default sourceの確認まで到達せずexit 1（`p-otpy7xrq/`）。source作成後・output作成前だけ同設定を切り替えて戻した別診断はexit 0だったが、source消失時の無保護captureは出力monitorへ接続した（`p-ihwt303r/`）。後者は設定変更の実効時点や他の構成全般を証明しない。いずれも外側の音声inventoryは前後一致し、所有processは回収した。最初の診断は一時socketのパスがLinuxの長さ制限を超えてcoreが起動できずexit 1（`pw-link-policy-x23sfa4m/`）であり、短い私有pathで再実行した結果と混同しない。
- **実Dots保留と別経路の具体的障害**：指定相談の区切りに従い、現時点のOS設定の試行だけではmonitor選択・source再生成の安全停止と、実アプリ向けの出力利用を両立できず、汎用brokerや際限ない隔離を追加せずこの方法を保留する。host IPv4は開始・終了時の比較であり、その間の追加・変更を防いでいない。実Dotsの同profile・singleton・通信・子process・音路の有効性は別々に未確認で、旧個体を閉じていない。既存番号へ進む別経路としては、PJSIP登録から共通受付までの架空local検査があるが、対象HGWのSIP設定・登録可否・codec/transportと実回線が未確認で、携帯Bluetooth/HFPも未検証である（[具体条件](hardware-trials.md)）。実機互換、自然会話・聴取・受付確定・実交代の成功には読み替えない。`plan_unconfirmed`、第10回`unconfirmed`、未反映費用・原13画像の未回復は維持し、実通話・録音・有料APIを追加していない。
- **後続の所有回収確認**：現在の対象window `0x100000d`、PID `2705517`・開始tick `18801945`を再照合し、実画像 `_temp/DenwaMate/runs/desktop-dots-automation/sandbox-current-20261112-2255.png` でDots会話の空の入力欄と電話開始アイコンを確認した。確認時の対象録音streamは0。旧個体の通常終了、profileの変更・再起動は行っていない。画面上の観測は非表示の未保存状態を証明しない。
- **引継ぎ時の不明なstream**：実音声を開かない同型診断では、修正前の準備済み経路引継ぎは、同名でも別module所有のreturn monitor captureと、接続先が不明な別streamをそれぞれ許していた。また準備のみのjournal回収では、接続先不明の録音・再生streamがあってもmoduleを解除し`idle`になった。引継ぎはremap moduleの所有IDと内部captureを照合し、接続先が不明なinventoryでは復旧・module解除を保留する。画面側・非課金probeの回収前確認も同じ所有判定を使う。実`pactl` JSONではdeviceの`owner_module`が整数、同じremap内部captureの値は十進文字列だったため、両方の正確なID表現を扱い、名前だけや別IDは許さない。
- **検査の失敗と復旧**：既存 `python3 -B _dev/DenwaMate/tools/check_pipewire_routes.py --execute` は途中のFirefox/PipeWire fixtureで4回exit 1となり、その都度fixture所有の仮想deviceが回収保留になった。後続の限定診断では、同じ検査の外側remapが作る別所有の匿名captureが、UI fixtureの回収ガードにかかっていた。これを安全と見なすのではなく、同じUI fixtureを外側remap作成前へ移して両方の検査を維持した。各失敗後、所有journal・module・device・停止済み試験processと空きportを照合し、portを保持して既存recoverを実施。4件ともjournal消滅・所有device残数0・既定入出力と非所有moduleの前後一致を観測した。3件目は最初のport bindがTIME_WAITで失敗し、listener不在を確認後、既存の再利用可能な待受guardで回収した。順序変更後の同じ入口はexit 0・18.258秒で、架空の双方向音路、公開UI fixture、準備済み経路の再引継ぎと所有回収を確認した。これは実Dotsや自然会話の証明ではない。
- **隔離fixtureの再確認**：検査ファイルの変更後、同じ `--check-link-policy` はexit 0・24.470秒。さらにUI fixture前にも既定deviceの不変確認を追加し、同じ `--execute` はexit 0・17.874秒、`--check-link-policy` はexit 0・24.309秒だった。後者の `_temp/DenwaMate/runs/pw-link-policy-j2wz_pon/result.json` と同run内 `sandbox-fixture/result.json` に所有processの回収・音声設定の前後比較を保持した。外側仮想音声socket等の遮断、DNS/HTTPSと外部UDP疎通の観測はfixture内に限る。無保護captureが仮想出力monitorへfallbackする負例も残り、実Dotsの音声・通信・profile・singletonは証明しない。
- 第38回の採用は、旧個体を停止せず同じprofileを別個体で使う方法ではなく、未保存操作を守る対象アプリの通常終了と同profile再起動である。ただし再起動と音声隔離は別問題。対象の実画面は最初アクセス確認エラーだったが、通常の「もう一度試す」で既存のDots会話へ戻った。`_temp/DenwaMate/runs/desktop-dots-automation/sandbox-restart-retry-20261112-1847.png`では現在の入力欄が空で、通話終了の表示を確認した。対象ChatGPTの管理対象windowは1個、対象processの録音・再生streamは各0だった。これは表示中の状態の観測であり、見えていない他の未保存状態まで証明しない。旧個体は終了せず、profile、lock、認証内容、既存の音声設定も変更していない。
- システムにない`slirp4netns`・`libslirp0`・`Xvfb`だけを、既存ユーザーのPC操作許可と空き容量・依存を確認したうえで、APTのパッケージから私有`_temp/DenwaMate/.sortie-env/dots-rootless-v2/`へ取得・展開した。システムへのinstallや既存toolの置換はしていない。版・SHA-256・再利用条件は同所の`README.md`に記す。`sudo -n`は対話認証を要求し、管理者権限には依存していない。
- 既存の`--check-link-policy`へ、仮想出力sinkと専用仮想入力の両方を持つprivate PipeWire/Pulse、XvfbのX11 window、rootless networkと外部接続を組み合わせる検査を追加した。IPv4の私有網と観測したhost IPv4をprivate namespaceのnftablesで拒否し、slirpのhost loopbackを無効化、IPv6は拒否する。X11 windowが出た状態で、実`chatgpt.com`のDNS/HTTPSと外部STUNのUDP応答、禁止役の別**仮想**Pulseへのfilesystem・abstract・host IPv4/loopback TCP、native PipeWire socket、`/dev/snd`、session bus/portalと継承descriptorを検査する。外部STUN応答はUDP疎通であり、DotsのWebRTC通話ではない。ホストIPは開始・終了時の一覧を比較するだけで、途中の追加IPや未検査の通信経路への一般的保証ではない。
- **実際の迂回と対策の範囲**：元のprivate Pulse設定では、隔離clientが直接開けない外側socketを`module-tunnel-source`の引数としてprivate Pulse daemonに渡すと、daemon側が禁止役の仮想sourceを新規登録できた。`_temp/DenwaMate/runs/pw-link-policy-vnic1o0i/`の実行は`source appeared=True`で停止し、所有資源は回収・ホスト音声前後比較は一致した。private **試験**設定で`pulse.allow-module-loading = false`とし、同じ要求のアクセス拒否とsource一覧不変を確認する。native PipeWire側では存在しないALSA card `hw:9999,9999`のfactory要求が拒否され、nodeが作られないことも検査する。`pw-cli`はremoteエラーでもexit 0になり得るので、exit codeだけでなくエラーとinventoryを見る。これらは当該要求の観測であり、あらゆるfactoryやdaemon経路の安全性を保証しない。
- **出力同居時の未達**：専用入力が消えると、private出力の`fixture_output.monitor`が既定入力になり、入力の再生成後も既定に残った。fixture専用のstream ruleを受けたcaptureは元の仮想入力へ戻ったが、そのruleを受けないPulse captureは出力monitorへ接続した。これは他アプリや物理入力ではないが、自己音声の回り込み・echoの危険があり、実Dotsがそのruleを受ける証拠はない。`_temp/DenwaMate/runs/pw-private-sink-fallback-gaoo4jga/`と`_temp/DenwaMate/runs/pw-recreation-default-9_dahgta/`は前後を切り分けた仮想診断、`_temp/DenwaMate/runs/pw-link-policy-6eypm3r2/`はその状態を含む登録checkの当時のexit 0・19.246秒である。後続でloopback・portal・descriptorの確認を追加しており、当時の結果を後続候補の正式検査に流用しない。
- **区切りと次の依存**：現状は実アプリ用の同条件launcher、host address変更時を含む通信境界、profileの認証維持と子process/namespace、出力monitorへのfallback時の安全停止が未成立・未検証である。仮想checkや環境変数を実Dots保護とせず、旧個体を閉じて限定再起動する操作はまだ行わない。実アプリ専用音路の単回効力・終話復旧recipeも、実非通話起動と安全条件が成立するまで登録・実行しない。現用アプリは旧通常起動のままなので再起動による復旧対象はない。実録音・実通話・有料APIは開始しておらず、自然会話・実聴取・有人交代、原13画像の復元も未達のまま。

<a id="trial10-consultation-37-sandbox"></a>
### 第37回後：仮想限定の名前空間検査と実アプリ保留（2026-11-12）

- [第37回相談](consultation-and-decisions.md#trial10-consultation-37)の既存sandboxによる対象限定を、まず合成クライアントと仮想sourceだけで調べた。従来から正式登録されている `python3 -B _dev/DenwaMate/tools/check_pipewire_routes.py --check-link-policy` に同じ検査を追加しており、別の未登録検査を合格根拠にしていない。`bwrap --unshare-all` の私有mount・PID・network等の名前空間内には、ホストのhome/runtime、表示、session bus、`/dev/snd`を渡さない。別のハードウェアfactoryを持たない一時PipeWire/Pulse serverには専用の仮想sourceだけを作る。録音データは保存せず、物理入力・通話・有料APIを使わない。
- **観測と比較**：外側に別の仮想sourceを置いた制御では、環境変数で私有接続先を選ぶだけだと、明示した別Pulse socketから禁止役の仮想sourceを見られた。限定側では外側の仮想Pulse/PipeWire socketと通常のホストsocketへの直接接続が失敗し、`/dev/snd`は見えなかった。入れ子のuser namespaceを無効化し、開かないダミーcharacter deviceの作成も拒否されたが、これは全deviceアクセスの一般的な証明ではない。私有serverへの禁止役device明示要求は拒否ではなく、許可された仮想sourceへfallbackした。default captureは専用source消失で非ゼロ終了し、消失中の再取得はlinkせず、同名・異なるserialのsource再生成後には許可sourceへ再接続した。再生成captureのsandbox launcherを強制終了するとnodeが消えた。私有serverのDevice不在・仮想source個体を検査し、所有capture終了後に私有node/link inventoryを照合してから所有daemonを回収した。ホストのdefault、module、source/sinkの個体・mute・volumeは前後一致した。これは比較した項目の前後snapshotであり、他アプリの全状態や観測間を保証しない。
- **失敗も保持**：最初の実装診断では、禁止deviceの明示要求を必ず拒否すると仮定して待ち、fallbackや未接続を判別できないままtimeoutした（`_temp/DenwaMate/runs/pw-link-policy-rxulmex4/result.json` は `unconfirmed`。その時点のlinkは未記録）。要求時の実linkを調べて、拒否と許可sourceへのfallbackを区別するよう改めた。修正後の非課金診断は `_temp/DenwaMate/runs/pw-link-policy-7zl78mqr/sandbox-fixture/result.json` に `pass`、強制終了のreturn codeと所有daemonの終了を記録した。別のstartup失敗注入は `_temp/DenwaMate/runs/pw-link-policy-42ksd3va/sandbox-fixture/result.json` で `unconfirmed` を保持し、先に起動した所有daemonの回収とホスト比較の一致を確認した。これらは合成fixtureの結果である。
- **実Dotsへの依存は未達**：当初のfixtureはGUIも外部networkも持たず、後続で仮想画面・固定の架空HTTP中継を追加した現在も、実アプリ用launcherではない。現用 `ChatGPT` processは生存し、既存 `Codex` profileのsingleton lockはその個体を指している。保存profileをそのまま渡した別起動が旧非隔離個体へ合流しないこと、lockを壊さず認証状態を維持すること、GUI・network・portalを渡してもhost音声へ迂回できないことは未確認。旧アプリ停止、認証情報の読取・移植、別profileによる認証喪失、バイナリ改変、共有daemon再起動は行わず、実Dotsを起動していない。GUI/network/profile仲介まで独自基盤化することは第37回の区切りに反するため、この方法の実アプリ適用はここで保留し、独立した受付履歴の作業を継続する。環境変数、仮想fixtureの成功、現用アプリの存在を実Dots保護としない。
- **メタデータ照会の取扱いミス**：lock確認時に `SingletonCookie` のsymlink先も一緒にツール出力へ表示してしまった。これはアカウントのログイン情報やAPIキーではなくローカルsingleton IPCの識別値だが、秘密になり得る値を表示しない条件に反する。値はここに再掲せず、移植や別ファイルへの転記もしない。以後はlock個体の確認にCookie値を読まない。
- **後続の具体recipe・安全条件（当時の案、今回は実行しない）**：まず既存の限定起動機能で、旧個体を停止せず元profileの認証状態を保ち、singleton合流を避けられることを、profileや秘密を読まずに明らかにする。この同時起動案は第38回後、保存状態を守る通常終了・同profile再起動へ変更した。GUI・外部networkを加えた実際の起動条件で、ホストPulse/PipeWireのfilesystem・abstract/TCP経路、`/dev/snd`、portalや渡されたdescriptor経由の迂回も閉じられなければ停止する。私有serverの接続先を個体照合し、`pactl --server=unix:<私有Pulse socket> list short sources` と私有PipeWire inventoryで、物理deviceがなく許可された仮想入力のみであることを確認する。次に正式登録した単回の非通話・非録音起動として、実アプリのPID/子process・namespace・入力一覧・接続先と旧個体非合流を確認し、不一致や認証変更が必要なら所有個体だけを回収して保留する。
- **画面と通信を加えるための後続調査**：公開desktop entryは `chatgpt %U` を起動し、HTTP/HTTPS等のhandlerを登録している。実行launcherは同梱の `ChatGPT` を起動し、パッケージには `app.asar` がある。これは具体的な接続先、Wayland/X11、portal、WebRTCの使用や別instanceの動作を示さない。現在のprofileのsingleton lockは稼働中の同一アプリ実行形式を指すことだけをmetadataで照合し、Cookieの値・認証状態の中身・process環境変数は読まない。既存アプリは起動も停止もしていない。
- [Electronのsingle-instance API](https://www.electronjs.org/docs/latest/api/app#apprequestsingleinstancelockadditionaldata)は第2個体の要求を第1個体へ渡し得ると説明する。[Chromium上流のLinux実装](https://chromium.googlesource.com/chromium/src/+/main/chrome/browser/process_singleton_posix.cc)にはprofile内lock・一時socketの照合があり、socket接続不能時には状況によりlock解除や他process終了の経路もある。これらは一般的な上流仕様で、インストール済みアプリの実装・version一致を実測したものではない。それでも、現用profileだけを見せて旧socketや旧PIDを隠すと、旧個体へ合流しない保証ではなく、lock誤判定・状態競合・停止の危険が残る。旧lockの変更、強制終了、認証移植・別profile・再ログインを回避した安全な別起動はまだ成立していない。
- **同じ仮想checkの追加範囲**：インストール済みのKWin仮想Wayland compositorとPyQtの架空windowを、所有する私有session busと同じsandbox内に起動し、windowがexposedの間に私有Pulseのsource一覧、外側Pulse/PipeWire socket・`/dev/snd`を調べる。固定先の架空HTTP serverへだけ中継する所有Unix socketを介したHTTP応答も確認する。この中継は任意hostへのproxyではなく、実サービスへの通常通信を証明しない。検査用に外側の禁止役仮想Pulse serverをTCP中継し、`--share-net`ではクライアントが環境変数を上書きして実際に禁止役を列挙できる一方、専用network namespaceのGUI側ではそのTCP接続に失敗することを比較する。検査server・compositor・clientは所有分のみ回収し、ホスト音声の前後metadata比較も従来どおり行う。新しいsystem packageの導入はしていない。
- **残る境界**：この検査は架空Wayland表示と固定HTTP中継に限り、実Dotsの表示やX11操作、DNS/HTTPS/WebSocket・UDP/WebRTCの外部通信を実証しない。所有仮想Xwaylandの診断では接続を確認できなかった。単にhost networkを共有する方式は上記TCP対照に負ける。一般の外部通信を許しながらhost上の他IP・abstract socket・TCP音声、host display/session bus・portalや受渡しdescriptorによる迂回を閉じる構成も未検証。`Xvfb`と`slirp4netns`は未導入だが、導入自体を安全性の証明や旧profile問題の解決とは扱わない。実Dots向けlauncherは作らず、同じprofileの安全な非合流と通信境界が確認できるまで実アプリ起動を保留する。
- その後の効力試験も別途正式登録する。許可仮想sourceと禁止役の別仮想sourceを使い、実アプリでdefault再取得・別device指定・capture再生成・異常終了を試し、専用source以外への接続、混入、echo、遅延蓄積、識別不明があれば直ちに終話・対象capture消滅・所有設定の復旧を行う。物理mic・全PC音声は取得せず、他アプリを止めない。実録音・実会話・課金は今回行っていない。将来の有料単回には別途現行gate、過去10回込み総額30 USD、経過と累積usageの各60秒先着停止、費用未反映と第10回 `unconfirmed` の解消が必要である。原13画像未回復、実聴取・自然会話・有人交代未達も維持する。

<a id="trial10-post-consultation-36"></a>
### 第36回相談後：対象音路・終了と費用（2026-11-12）

- [第36回の指定相談](consultation-and-decisions.md#trial10-consultation-36)は親が一度送信・完了回答を取得済み。第10回原本の物理source移行、音声取得・保存・外部送信の不明、60.097秒、`finalization=unconfirmed`はそのまま保持する。原本`result.json`のSHA-256は`7cbb60568e1896fee72b3ac663032983fe7265b6377c3a0609f077189aabc9a7`。
- **対象固定は未達**：インストール済みPipeWire 1.6.2 / WirePlumber 0.5.13のlinking実装を確認した。`target.object`・`node.dont-fallback`・`node.dont-reconnect`・`node.dont-move`は対象**stream**側の指定で、source device側の表示だけでは効かない。WirePlumberは対象指定とmetadataを照合し、`dont-move`がない場合はmetadataで対象が上書きされ得る。`dont-fallback`や`dont-reconnect`も各処理で読まれるが、それらをDotsの対象stream生成時に確実に設定できた証拠はない。`pactl`に既存streamのこれらの生成プロパティを事前固定する操作はなく、インストール済みの`pulse.rules`はdaemon設定で、対象一件だけに動的適用できることは確認できなかった。Dotsは既存アプリの子process上でcaptureを作るため、アプリ全体の環境変数や設定の存在を対象callへの限定と同一視しない。現用daemonの再起動、他アプリ停止、実Dots録音や物理sourceを使った実験は行っていない。現用daemonと実Dotsでの対象消失・再生成後の効力は未検証で、新規Dots通話・有料APIの保留を維持する。
- **局所の実装・観測**：当時の `python3 -B _dev/DenwaMate/tools/check_pipewire_routes.py --check-link-policy` は新規私有runに限定したソケットと、ハードウェアfactoryを持たない一時PipeWire core、WirePlumberの`policy` profile、一時Pulse互換server、2つの仮想sourceだけを使った。結果は毎回新規runの`result.json`に保存する。当時は現用daemon、既定source、物理入力へ接続しなかった。現在の第37回追加検査では対象外の前後比較のため現用Pulse daemonから設定metadataだけを読むが、現用sourceを開かず変更もしない。事前診断では無制限の`Stream/Input/Audio`がmetadata指定で別の仮想sourceへ移動した。fixtureではnative streamとPulse互換`parec` streamの生成時プロパティ・実linkを確認し、対象消失後の両captureの異常終了、対象不在時のPulse client拒否、同名source再生成後の古いserialの拒否、新serialを指定したnative captureと対象を指定したPulse captureの再生成・metadata移動要求後のlinkを観測した。対象外のPulse streamにはruleが適用されなかった。所有captureを止めてからprivate coreのnode/link inventoryを照合し、不明・使用中なら所有daemonを保留する。Pulse起動失敗を注入した場合は例外を返し、先に起動した所有coreとpolicyの終了を確認した。inventory不明時のdaemon保留は今回の実プロセスでは未注入。観測は一定間隔のsnapshotであり、全瞬間の非移行を証明しない。
- **重要な限界**：一時Pulse serverの`pulse.rules`でstreamに3つの禁止プロパティを与えられたが、同じruleの`target.object`はクライアントの明示device選択に上書きされた。Pulse側のtargetはsource名で、同名再生成に対するserial固定でもない。実Dotsの対象capture限定へのrule注入・初回生成前のtarget強制・再生成時の同一性は未実装・未確認。現用Pulse daemonの設定変更や再起動を試さず、ruleの表示や合成クライアントの成功を実機保護としない。当時の生成時注入という次手は第37回で限定sandboxへ変更した。既存の同型metadataの非課金fixtureは、生存/識別不明capture時の復旧保留、応答だけ失われたunload、再利用IDを別々に扱うcleanup検査であり、上記の実link検査とは区別する。
- **Live終了**：共通`LiveMediaPeer`は送信gate後、既存receiverを停止してから、接続済みtransportが受信イベントを保持したままadapterの単回`session.close`へ受信権を渡す。旧finalizerは予約時間が残っていても1秒後にtransportを閉じた。既存の公開SIP runnerとローカルWebSocketで、1.3秒遅れて届くclosedが`unconfirmed`・最終usage未取得となることを修正前に再現した。待機上限を3秒へ延ばし、外側の単回runnerの絶対期限watchdogは維持する。即時・遅延closedの最終usage、未着・先に切れたtransportは未確認、close再送なし、gate後のResponses usageを非課金fixtureで確認する。期限・OS遅延の厳密保証や第10回のclosed受信を意味しない。50秒媒体停止・55秒外側取消は今回の60秒試行の終了余裕であり、製品の受付上限ではない。
- **公式観測と公開gate**：親が14:12:35.671405Zに初読取した同一組織・projectのCSVを、`_temp/DenwaMate/downloads/cost_2026-11-10_2026-11-12-after-trial10.csv`へ2979 bytes・0600で新規保存し、元とSHA-256 `09ab07f4fb82425eee77994f99b4e14b706f7fdd801e29704cc209be61bd76dd`一致を確認した。公式表示合計は[非公開]、9回後[非公開]からの差は[非公開]。Live集計は402秒、旧348秒との差54秒に対し、第10回runnerの最終観測は44秒で一致しない。原因、終了後の反映や最終請求は不明で、日次bucket末尾を取得・確定時刻としない。
- 公開`/setup`のstatusは試行10・pending 0、最後のfinalization `unconfirmed`、`allowed=false`・`unreflected_unknown`、現在の実額/未反映引当はnull、旧照合額は[非公開]だった。新CSVの観測時刻と10回境界を渡して公開`reconcile-budget`を要求したが、setupが`finished`のため`ok=false`で保存されず、gateも閉じたまま。原結果を保全し、`reset`や私有台帳の直接読書きを行っていない。以前の想定引当[非公開]・次回Live [非公開]・Responses [非公開]・余裕[非公開]は過去条件の仮定で、現在の実費・適用可能な計画・未反映ゼロではない。終了不明のまま包含を確定して照合やgateを通さない。
- **受付と保存**：Incomingの通話終了時にRustの終端または凍結済み受付を`_temp/DenwaMate/application-private/reception-history.json`へ保存し、画面を開いていなくても、同じPCの新しいブラウザや所有サーバー再起動後に「保存した用件」から読めるPoC。通話ID、3項目の未取得・確認待ち・確認済み・辞退とrevision、終話・異常・終話未確認、模擬／ローカル試験connector／実API接続要求の由来を区別する。終端や凍結を確認できなければ実際に観測した最後の状態を「凍結未確認」と明示し、一度も取得できなければ未取得とする。会話全文・音声・キーは新しい保存先へ書かない。既存のブラウザ内履歴は消さず、同一IDはサーバー側を表示する。通話IDによる重複防止と同一ユーザーの協調lock、0600の一時ファイルからの原子的置換を使い、破損・不正な保存先は読み飛ばさず拒否する。保存・読出し失敗は画面に表示し、保存済みとは扱わない。書込不能時の失敗表示は所有サーバーのメモリに限られ、そのサーバーが停止すると復旧できない場合がある。未入場や終了処理前のプロセス強制終了の受付は保証しない。暗号化、別端末との同期、削除・容量管理・完全な耐久性は未実装。有人交代は既存の準備・AI gate・媒体切替を維持し、合成試験は実際の人の聴取・自然な受付の証明ではない。
- **人の対応状況**：サーバーに保存した各用件には、人が「未対応・対応中・対応済み」を選んで保存できる。これはRustの受付項目の確認状態、終話、AI受付成功、折返し実施とは別の管理上の印であり、それらの事実を変更・証明しない。旧schemaに状態がなければ未対応として表示し、変更時だけ通話IDごとの状態とrevisionを追記する。旧ブラウザ内だけの履歴は残して表示するが、この操作では変更しない。保存は既存のlockと原子的置換を共有し、重複終話は元の受付と照合して対応状況を戻さない。別画面の古いrevisionは拒否し、通信断や書込失敗も保存成功とはせず「最新の履歴を読み込む」ことで確認・再試行する。置換後のsync失敗や応答喪失では、実際には変更済みの場合もあるため必ず再読込する。古い実装への巻き戻し時に新しい項目を読めるとは限らない。
- **対応状況の架空操作**：既存headless履歴check内で、旧記録と受付内容の保持、二重操作、2画面の競合、実際に適用後の応答喪失、置換前・置換後の書込失敗、再読込と再試行、新しいFirefox profileと所有server再起動、別通話の分離を確認する。実FirefoxのPC/390px操作と競合・応答喪失の画像は、新規私有run `_temp/DenwaMate/runs/reception-handling-ui-hppno6rp/` に排他保存して直接点検した。架空データのPoCであり、実受付や失われた過去画像の復元ではない。
- **画面不在の局所検査**：登録済み`python3 -B _dev/DenwaMate/tools/check_incoming.py IncomingAcceptanceTests.test_remote_end_after_rust_exit_preserves_terminal_reception_snapshot`の履歴subtestは、同じ公開setup/incoming入口と架空connectorで、画面不在の終話から新しいFirefox profileでの表示、旧ブラウザ記録との区別、reset・所有サーバー停止後の再起動、重複抑止、次の通話の分離、終話未確認と媒体障害、保存失敗・破損の表示を検査する。PC/390pxおよび読出し失敗の実Firefox画像は新規私有run `_temp/DenwaMate/runs/reception-history-ui-1mz0li97/`へ排他的に保存し直接確認した。画像は架空データであり実受付や実交代ではない。旧画像・音声・CSVは上書きせず、過去画像の原bytes復元も主張しない。
- **履歴の独立点検後の是正**：共有Firefox fixtureやstandaloneの公開試験サーバーにも、所有する一時履歴を明示注入する。IncomingのTestCaseだけの既定保存先差替えでは、直接呼出しの検査が本人履歴を読み書きし得たためで、通常の製品サーバーの保存先は変更しない。また、古いブラウザ内履歴の破損・読出し拒否・保存失敗を、正常なサーバー履歴の表示から分離した。旧bytesを削除・修復せず、サーバーの記録と状態を表示しながらブラウザ側の失敗を明示する。同じ履歴Firefox subtestで架空の既存defaultの保全とこれらの失敗を確認する。本人の実履歴・キーは読まず、実通話や課金も再開しない。
- **交代準備応答の喪失**：公開UIとLocal着信の架空fixtureで、Rustの`PREPARE`適用後に応答だけ失われると、交代もAI gateも起きていないのに画面が「交代準備中」のまま再操作不能になることを再現した。準備応答が未確認なら通話状態は保証せず、その旨を表示して再試行または終話を選べるようにした。既存の交代後のAI再開禁止や、凍結・切替後の失敗時の扱いは変えない。同じ公開UI/runnerの非課金fixtureで受付状態・通話の保持、再試行後の交代と終話結果の保存を検査する。これは実通話・人の聴取の実証ではない。
- **検査の出力に関する注意**：初回のFirefox回帰では既存検査の既定出力先がarchiveであることを見落とし、`_archive/DenwaMate/dots-setup-2026-11-12/`の同名画像13点が架空fixtureの再撮影で上書きされた。上書き前のbytesは確認・復元できていない。第10回の原結果・音声・今回のCSVとは別の画像だが、以前の画像と同一だと主張しない。以後は検査の通常出力を私有一時領域とし、archive出力は明示指定時のみとした。独立点検では明示指定時にも上書き可能な経路が残っていたため、同じUI検査のarchive画像保存を排他的な新規作成へ統一した。既存ファイル・symlink・同時作成の競合は拒否し、別の未使用出力先を必要とする。新規画像は0600で作成する。私有一時領域の小回帰で既存bytes保持・新規保存・競合を検査し、過去のarchive画像を再撮影・復元したとは扱わない。
- 同じ点検の継続で、API設定検査の`DENWAMATE_PLAN_RECOVERY_CAPTURES`と`DENWAMATE_BUDGET_CAPTURE_DIR`指定先にも上書き経路が残っていた。両経路も共有の排他的保存へ統一した。私有一時領域に置いた既存画像が両Firefox回帰で置換されることを修正前に再現し、修正後は拒否とbytes保持を確認する。通常の一時出力と未使用先への明示保存は維持する。過去13画像と別途記録された予算8画像の原bytesは復元済みとせず、実archiveへの再撮影、実通話・課金・現用音声の操作はしない。

#### 13画像の限定照合（読み取りのみ）

列の値は`bytes / SHA-256`。`R`は上書き後の`_archive/DenwaMate/dots-setup-2026-11-12/`、`A`は別日の`_archive/DenwaMate/foolproof-ui-2026-11-11/`、`U`と`V`はそれぞれ`_temp/DenwaMate/runs/dots-desktop-2026-11-12-ui/`と`_temp/DenwaMate/runs/dots-desktop-2026-11-12-ui-v2/`内の同名ファイル。対象を提示済みの候補だけに限定した。

| 名前 | 上書き後 R | 候補 |
| --- | --- | --- |
| after-call-desktop.png | 185508 / `97d27387ce1721935ab4c2f3dd8e87a1335e155446d629d74748846a80289a58` | A: 184315 / `b5581e2bf5c58745fc610448f222f5613e0e1ee06c9cddb3f2c05934f8fd6c3c` |
| after-call-narrow.png | 110606 / `55513480e5640ad89f53660ae8425d0aa1c4f8db0f914a273db9cefaa98bf492` | A: 110436 / `cac591bfb433082965964581e5d1d59f8e3a8fe90b5d73176019911c95b38f73` |
| after-first-320.png | 103925 / `4372ee3871079bb5ca5cb474de2585c04b6499c7065e3391cc26d2cbdd15211c` | A: 94401 / `a845060c77b840a8995822e3c6c80edd7bf322dc3336cb61e24170cdfc2c7c31` |
| after-first-desktop.png | 185980 / `78843e7bb231fa4a05fcbbd2677f9824c1979663190fd5626e83f4d550726610` | A: 131222 / `dabe20418b255530dbff43bf7c8ce69c609673ab8b124276e34ad340b2577854` |
| after-first-narrow.png | 128095 / `c6b52172b8ab163c53ba03b9a5aab2f83249ae5b877370e35c1b572e6c63ce64` | A: 105984 / `788045f241a8bbc1c57fdcd72577bbeff49af4ec94e6308978a1bcbf90af769e` |
| after-handoff-failure-desktop.png | 118423 / `424ffcba7220fdb61ca6e1a58e6f2d4a5483e2e086b727604f51d1b4ad590961` | A: 117642 / `4b9a1b91d981f1c33f022ff2790419eb9a3c7f8ecff5d76b1c08a2b402bf2aa7` |
| after-handoff-failure-narrow.png | 92195 / `3d970d519b4d51dd0b7a4cb15669ca1b7062b7b790c6446e15bde5a0b9583142` | A: 91463 / `4cc76e9f9776192ba35dfe5555b0c79744f0f73cfe596cfccd68dcc413109442` |
| after-human-disconnect-desktop.png | 130787 / `56f03679a25d19a4915a578f8f021eca2af7966b5c2d8dd691860903d1c64dcd` | A: 129988 / `748e56432f6941dc58f82efe67677eddf6219e97143f9cd574ee7ec6ac4fd511` |
| after-human-disconnect-narrow.png | 102122 / `c7a1905acbb699a3123b13b1223c4634ffb1de8e1fb44a2efe6392e4def7b82a` | A: 101426 / `7bf120361636ba4a4ed7d2e862b99f15c95ff5ba8a6bed988169ebf6a57094d5` |
| dots-confirmed-fixture-desktop.png | 193783 / `91f31e35eb027b4737bd5ed30c8b584ca1386835daeed8f0d2a3440484a60127` | U: 188279 / `57e5bd083ff9b53748ccf7d034ab2737fda0269b367647cde53434f4d3eb4df3`<br>V: 193783 / `91f31e35eb027b4737bd5ed30c8b584ca1386835daeed8f0d2a3440484a60127` |
| dots-confirmed-fixture-narrow.png | 147999 / `24737bb9fef731853761fc7ed936a74b524f1951f6477d11973b18a3fccd511e` | U: 149314 / `b08d3b87a954e079c4316d405ef9c7303a8997090c540a23844da728b441853a`<br>V: 147999 / `24737bb9fef731853761fc7ed936a74b524f1951f6477d11973b18a3fccd511e` |
| dots-unidentified-desktop.png | 191324 / `028a81e0e7f1cc5c27a4edf5ca8f2677443ea80e40c70eecc00d831fa80edf81` | U: 187487 / `3aa879acdef72ca604f962855b9ef1ae9e8bbb16de6b8b652b15522b9e2259e7`<br>V: 191324 / `028a81e0e7f1cc5c27a4edf5ca8f2677443ea80e40c70eecc00d831fa80edf81` |
| dots-unidentified-narrow.png | 147751 / `df8e4e6bb30541a8d21da4b1b16da88608412389c5f85f586504ffb416c942ab` | U: 149648 / `3458f24f49dc3274c08a9bbae986d65d2799d669dd47e1e2ccfee73141d0258f`<br>V: 147751 / `df8e4e6bb30541a8d21da4b1b16da88608412389c5f85f586504ffb416c942ab` |

残存証跡として、Aの9点はmtime/ctimeが11月11日14:41〜14:42 UTCで、[当時の別検査](#foolproof-ui)の実Firefox・架空fixture画像と記録されている。Uの4点は11月12日01:08 UTC、Vの4点は01:09 UTCで、Vは[別途新規保存した架空候補画像](consultation-and-decisions.md#d43)として後続記録に記載がある。Uの個別の作成経緯は今回の既存記録だけでは未確定。Rは11月12日14:24 UTCに更新されている。Vの4点は現在のRと同じbytesだが、それは上書き**後**の一致で、上書き前のRとの一致を証明しない。A/Uの同名や日時、見た目も原bytesとの結び付きにはならない。13点すべて原bytes未回復のままとし、いずれの既存画像も書換え・置換していない。

### Live挨拶の修正（2026-11-12）

- [第35回相談](consultation-and-decisions.md#trial10-consultation-35)と公式Liveガイドを踏まえ、Live受付では試験用`greeting.wav`を参照せず、`session.start`のdeveloper入力と`session.started`後最大一度のcommentaryで日本語の先行挨拶を依頼する。無音入力も継続する。ackは発声・再生完了を意味せず、発声の有無と挨拶内容、相手の聴取を分ける。
- Liveの先頭出力を媒体準備の競合で失わないよう、既存の出力上限と同じ32,000 PCM bytesまで保持し、上限超過は停止する。固定挨拶の300ms早着破棄はLiveには適用しない。従来の非Liveと明示的な非課金診断は固定WAVを保持する。入力の鮮度と上限、交代・終話後の遮断は緩めない。
- 第10回に限って明示的に選択した場合、Live受信の最初の最大8秒のPCMUと直後のPCMを私有runに保存する。専用return monitorの記録とは別の境界であり、保存ファイル・波形・文字や事後申告だけでは聴取や自然会話を証明しない。無音なら先行挨拶は未達。過去の原結果・録音・予算境界は変更しない。
- 登録recipeの前準備は12:48:56〜12:49:04Zにexit 2。専用app micの選択は画像で確認したが、Dots会話へのsidebar閉鎖直後に画面が安定する前に判定して停止し、Dots発信・Live/Responses開始はいずれも0。原結果にはその場のapp mic復旧未確認を残す。後から実画面で「既定」を再選択しcheckmarkを確認、OS音声・公開audio idle・保存キー・9回/pending 0を再確認した。後続の別記録`app-mic-recovery.json`は原結果のSHA-256と対応し、原失敗を成功へ書き換えない。sidebar遷移とアカウントメニュー表示の待機を有界に修正したが、同じrecipeは自動再実行しない。実Live音声・自然受付・復旧修正の実機効果は未検証。

#### 第10回の新runによる単回継続：実行前登録（2026-11-12）

- 前回の原結果と別復旧を保持し、未使用の`/home/user/_temp/DenwaMate/runs/dots-live-trial10-ready-20261112`へ保存する。前回の固定パスを再利用せず、公開controllerの短音声保存先もこの新runに限定した。source変更に伴い、待機中の所有8767のみを通常終了・再起動し、公開`register-budget-plan`と`reconcile-budget`で同じ公式観測・引当・9回境界を新sourceへ結び直した。結果は`_temp/DenwaMate/runs/trial10-ready-plan-20261112/`。キー本文や私有台帳を読まず、旧8765/8766を操作していない。
- 公開gateは保存キーあり、9回・pending 0・`within_plan`。公式観測は09:01:39Zの[非公開]、価格確認は00:09:57Z、未反映想定引当[非公開]、次Live [非公開]・Responses [非公開]と余裕[非公開]は仮定であり、未知をゼロや厳密な請求上限にしない。設定は`gpt-live-1`/`harema`、managed Responses `gpt-6-luna`・出力1024、経過/usage各60秒先着・単回接続を維持する。
- 実画面`trial10-ready-role-nav-011.png`で、直近の「架空の用件を使い、聞こえた内容に合わせて自由に話す。聞こえない・分からない場合は推測しない」という依頼とDotsの準備返信を確認した。台詞や応答順は指定しない。修正された会話復帰は同じ実windowで通過し、`trial10-ready-final-preflight-20261112.png`でアプリmic欄「既定」を確認した。対象はwindow `0x100000d`、PID `2705517`、開始tick `18801945`、`641 968`。通話中の専用mic・OS capture・選択出力の分離はまだ成立していないため、本実行中に照合できた場合だけ有料開始へ進む。
- **訂正した単回recipe**：作業ディレクトリ`/home/user`で、`python3 -B _dev/DenwaMate/tools/desktop_dots_trial.py --execute --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968 --run-dir /home/user/_temp/DenwaMate/runs/dots-live-trial10-ready-20261112`を最大一度。条件不成立・異常時は停止し、実UI終話と元app mic・所有OS音声の復旧を行う。実聴取、挨拶内容、Dotsの自由な内容応答、自然な受付はそれぞれ別に評価し、未発声は挨拶未達とする。Dots側費用は不明。
- **単回の実結果**：13:13:15.445〜13:14:33.771Z、記録上78.326秒、exit 2。専用app micのチェック後、録音stream `49443`/serial `49443`は専用source `49350`、mute/corkedともfalse、対象process `2706151`/開始tick `18802347`。通話timerと時間的に対応した再生`49408`/serial `49408`を一意に選んで専用sink `49328`へrouteし、2本の専用monitorとreturn adapterを確認した。公開start一回・接続一回、runnerは`elapsed-limit`・60.097秒・usage 44秒、channel終話・所有PBX停止・予算記録を返したが、Liveの`finalization`は`unconfirmed`。その後UI終話を操作した。APIの終了確認を成功に書き換えない。
- **音声と内容の境界**：新runの`live-output.pcmu` 64,000 bytes、復号直後`live-output.s16le` 128,000 bytes、専用`caller.wav`・`return.wav`各60秒を0600で保存。保存PCMUを独立したffmpegで復号したbytesは保存PCMと一致した。PCM peak 17,788、return peak 18,041、caller peak 9,570は有音の数値であり聴取や意味の証明ではない。全観測に残ったASRを時系列で結合すると、Live側の架空AI受付の挨拶、Dots側の見積相談、AI側の氏名・用件・折返し先の復唱、Dots側の確認という対応する文字列がある。受付欄は3項目とも**確認待ち**で確定ではない。最後のAI発話は途中で記録が終わっている。ASRと媒体内容を聴取照合しておらず、returnからDots内部でどう聞こえたかが最初の未確認境界である。声質・明瞭さ・応答速度・割込・自然な会話の成功は判定しない。
- **Dotsの事後申告**：`trial10-ready-feedback-{draft,sent,reply}-20261112.png`で自由記述を依頼し、送信と返信を確認。Dotsは受付のやり取りと復唱があったと述べる一方、音そのものや実際の間は振り返れず、聞き取りや遅延を評価できず、実際の番号取得や終話までの完了も確認できないと述べた。さらに架空情報の指示に反して本人の姓を名乗ったと自己申告したため、実名をここへ再掲せず、以後の試験情報の扱いで要対処とする。これは事後の文字申告であり、実聴取や正確な発話の証拠にしない。
- **安全上の実観測と別復旧**：13:14:28.532Zの最後の監視では録音先は専用source `49350`だったが、runner終了後・UI終話前の13:14:30.340Zには同じ録音streamが物理source index `59`に移り、streamのmute/corkedはfalseだった。物理source自体の当該瞬間のmute状態や音声の送信・保存の有無は記録されておらず、物理入力に触れていないとは主張できない。終話後に録音stream消滅とOS音声復旧を確認。元resultではapp mic自動復旧は未確認のままであり、その後、実UIで「既定」を再選択してチェックを確認した別記録を`app-mic-recovery.json`に保存した。原resultは変更していない。
- **局所是正と限界**：所有cleanupが録音streamの生存中に既定sourceを物理入力へ戻し得ることを、同じsource-output表現の非課金診断で再現した。adapter停止後、専用micの個体と録音inventoryを確認し、生存録音またはinventory不明なら出力route・既定source・物理mute・moduleを変更せず`unconfirmed`で待つようにした。既存cleanup検査では生存録音時とinventory不明時の保留、その後の録音終了と復旧を確認した。この修正は実機では未再検証で、稼働中8767は修正前のPython実装のまま。録音開始とinventory確認の競合を完全に排除する保証もないため、再通話しない。第10回後の公式費用・未反映は未照合、公開gateは10回/pending 0・`unreflected_unknown`・開始不可。既存の公式額と引当を今回の実費や確定残高へ読み替えない。

- **後続の非実機修正**：監視中のcapture source不一致・不明・inventory取得失敗は取消を要求し、runner終了待ちの前にDotsの終話を試みる。runnerが先に終了・終了中になった場合も、結果収集を待つ前に終話を試み、その直前に観測できたcaptureを保持した選択時の情報と比較する。所有解除側は専用sourceの使用だけでなく、記録したcapture ID/PIDまたはChatGPT録音が別source上でも生存している場合、識別不能の録音やinventory不明も含め復旧を保留する。終話・録音消滅後は既存のmodule/device/serialと所有者の照合を通してのみ復旧する。アプリのmic設定も生存録音中は元の物理既定へ戻さない。合成metadataで取消・終話、解除保留と録音終了後の復旧を検査するが、観測間の変化や停止後から実際の終話までの変化は検知・防止を保証できない。実環境での完全な再発防止や物理音声の取得・保存・送信がなかったことは証明していない。

- **独立点検で見つかった解除回帰の修正**：上記ガードが消滅済みの専用micも必須にしていたため、unloadが実適用され応答だけ失われると、再解除・再起動後recoverとも保留から抜けられなかった。共有設定の復旧が確認済みで、既存のmodule/device/serial/stream照合により専用micの消滅を証明できる場合だけ後続回収へ進むよう修正した。既存の非課金desktop fixtureで、remap自体と後続return moduleの応答喪失、公開再解除と再起動recoverを検査し、消滅後も生存する物理captureやmodule ID再利用は回収しないことを確認する。初回の失敗は保持する。実通話・録音・現用音声設定や原結果は変更せず、稼働サーバーへの反映・実機効果も未確認のまま。

- **時間の扱い**：実際の経路は`TrialSetup.start`→`live_trial.run`→`incoming_trial.run_authorized`→`incoming_trial.run`。外側のmonotonic時計はincoming runner進入直後に始まり、接続・媒体停止・channel終了・Live close・cleanup後までを含む。従来は60秒のうち1秒しか終了へ確保せず、cleanupを含む結果が60.097秒となった。変更後は60秒なら10秒の終了余裕を確保して50秒で媒体停止を開始し、観測usageが60秒に達した場合はそれより先に停止する。runnerは取消直後にLive媒体をgateし、通常の単回close・cleanupを続け、60秒超過は丸め前に記録し公開結果とCLIへ伝える。外側のdesktop監視もstart応答待ちを経過に含め、55秒で取消を試みる。usage通知、OS/thread scheduling、camera/statusやclose/cleanupの待ち時間には上限保証がなく、余裕を設けても60秒厳守や請求上限は保証できない。`finalization=unconfirmed`、上限超過、異常停止または復旧未確認をCLI成功にしない。元結果・後続復旧・公式費用未照合は変えない。

- **当時の未決定事項**：この記載時点では指定ChatGPTへの事故相談が未了だった。その後の[第36回相談・公式観測](#trial10-post-consultation-36)を参照。対象固定と終了・費用の未確認は残り、新規通話・録音・有料APIは保留のまま。

## ローカルUIのキーと予算（Linux PoC）

新しい画面で「AIを設定する」→「実API試験を設定」を開き、本人がパスワード欄へ入力して「入力したキーを保存」を選ぶ。モデル・音声・接続方式は「詳細設定」へ折り畳み、入力不足の説明から開ける。再起動後は「保存済みキーを今回使用」を選び、キー欄を空にする。「保存キーを削除」は待機・準備中・終了後に使え、準備中なら保持された今回の入力も破棄する。実行中は削除できない。直接キーを入力して保存せず使う従来の方法も残る。キーやSIPパスワードをチャットに貼らない。状態は保存済み／未保存／保存先を確認不能のみで、キー自体をWebSocket応答・画面・通常ログへ返さない。

保存先は`/home/user/_temp/DenwaMate/application-private/api-key`、リポジトリ・通常ログ・試験`runs`とは別の**永続アプリ私有データ**であり、後片付けの対象scratchではない。親ディレクトリと保存先はowner・権限を検査しsymlinkを拒否、保存ディレクトリ0700・通常ファイル0600・所有者一致・ハードリンク拒否。異常時は失敗し、危険な既存ファイルを置換・削除しない。保存先の排他leaseを所有サーバー終了まで保持し、別の同実装サーバーによる同時の保存・使用・削除を拒否する（協調的なプロセス間の制御であり同一ユーザー攻撃への防御ではない）。保存は原子的置換だが、同一ユーザーの他プロセス、管理者、swap、バックアップやストレージの残留からの保護や完全消去は保証しない。**平文で暗号化ではなく、製品用の資格情報保管ではない。** この環境には`kwallet-query`があるが、既存walletの利用可否・unlockは確認せず、秘匿情報の一覧/読取をしていない。Windows製品ではOS資格情報保護を別途設計・検証し、このLinux PoCの平文保存を流用しない。

画面の予算欄は過去5回の観測値と未知を区別し、照合や次のResponses見込みが不十分な間は実API開始をサーバー側でも拒否する。保存や架空connectorの非課金試験は可能。全過去・未確定・未反映・新規分込みの累積上限35ドルは追加35ドルではない。Liveの経過時間・累積usageによる停止要求は、通知遅延や終了処理・Responses完了遅れがあるため請求額の厳密保証ではない。本人に新しい単回許可を毎回求める意味ではない。

2026-11-12更新：[第24回の実画像相談D41](consultation-and-decisions.md#d41)により、[第23回D40](consultation-and-decisions.md#d40)の通常フォーム方式を訂正した。「AIを設定する」→「実API試験を設定」→「API利用額を照合する」から公式Usageを開き、本人が組織・単一project・UTC期間・取得時刻・公式額と、集計が過去5回・追加記録を含むことの確認方法を転記する。対象と包含を確認した明示チェックも必要。CSVは自動解析せず、自己申告は提供元による検証ではない。未知・混在する対象や、反映を確認できない額では進まない。過去5回の個別日時は台帳になく、画面には実際にある2026-11-10 00:00:00〜2026-11-11 16:39:38 UTCの広い境界だけを示す。この期間を含めるだけでは包含の証明にならず、各日時を捏造しない。追加試行は実際に保存された開始・終了だけを表示し、境界不明・終了不明・pending・観測矛盾を金額入力で消さない。

通常フォームではtoken数・委譲回数・遅延の推測を本人へ要求しない。開発側で根拠・適用価格を確認した同一組織/projectの計画を、価格と計画の取得からそれぞれ24時間以内かつ現在の観測を下回らない場合だけ適用する。存在しない、古い、観測や条件に合わない計画は「開発側の計画未確認」として金額不足と区別する。既存v1/v2台帳と、個別根拠・計画を含む従来APIも保持するが、境界のない追加試行を新しい集計方式で自動包含しない。実データに適格な計画や包含根拠があるかは別に検討し、架空の既定値を作らない。

開発側の初回登録は、同じローカル`/setup`の既存Host・Origin・socket tokenを使う`register-budget-plan`、または同controllerの`register_budget_plan`から行う。通常画面に専門入力を追加せず、管理者キーや新たな認証制度も設けない。同じOS利用者の自己申告であり提供元の証明ではない。要求する`settings`の正確な項目は`api_budget.PLAN_SUBMISSION_FIELDS`、固定条件は`api_budget.developer_plan_conditions()`を参照する。組織/project、シナリオと入力/回数の根拠、終了後の遅延秒・回数とその根拠、二つの公式モデル価格URL・適用条件・UTC取得時刻・価格確認を開発側が実際に確認して指定する。固定値や架空fixtureをそのまま実計画にしない。APIは登録時のrunner/音声/予算関連ソース、モデル・音声・backend・対象音声経路・経過とusageの条件・単回出力1024・単価と割増を結び、条件やsourceが変われば停止する。

第38回の費用方式では`finished`の公開結果を消さずに公式観測を保存し、その事実と次回開始の可否を別に扱う。過去の照合は履歴として保ち、`unconfirmed`を`closed`に変えない。期間・対象の包含と反映完了は別で、処理中・pending、範囲不一致、時刻や利用量の矛盾、保存失敗は拒否する。観測は提供元が検証した請求確定額ではない。

終了不明がある場合に上界方式を使う開発側計画には、各試行の`unconfirmed_bounds`が別途必要である。`api_budget.RISK_FIELDS`の試行ID・証拠参照・そのsource SHA-256・対象試行条件・UTC確認時刻と、Liveの最大秒数、Responsesの最大回数/入力/出力token、およびそれぞれの上界の根拠を保持する。実際に上界を裏付ける独立した根拠がなければ登録しない。60秒停止要求や1024 token/回だけではremote終了後の時間や総委譲の上限を示せず、旧仮定120秒・8回や固定余裕[非公開]も証拠の代用にはならない。証拠は開発側の申告であり、アプリが提供元の真偽を自動検証したものではない。未確認分は既に公式額に含まれる可能性も含め全上界を重ねて保守的に引当て、LiveとResponsesを別に表示する。別の[第41回の仮定付き計画](consultation-and-decisions.md)は上界の証明ではなく、保存済みの過去リスク仮定と観測された利用を保守的に保持する。いずれも証拠・料金・計画の期限や適用条件、対象とsource、観測された使用量に合わない場合は停止する。公式額＋各引当＋次回見込み＋余裕を同じadmission lock内で全過去・未確定・未反映・新規分込みの累積35 USDと比較し、請求上限を保証しない。

計画登録自体は本人の費用・対象確認、音声準備、キーの認証、または試験開始ではない。登録後は通常の公式集計を別途照合し、同じ対象・計画版・試行境界へ結び直す。新しい試行を開始したら旧計画は再使用せず、未反映の確認と次の計画が必要。登録失敗・保存失敗は古い計画を使えない状態にし、計画の再登録と必要な費用再照合で回復する。pendingや旧費用は消さない。同時開始の判定と試行意図は従来どおり同一lock内で保存する。

Dots用の計画を照合したあと、通常のAI設定を既定の着信方式のまま確認すると、方式が一致せず開始を停止する。この場合は料金再照合ではなく、「取消・試験停止」→「Dotsと会話して試す」で音声接続と手動確認→「4. 実AIの設定へ」の順に戻る。設定不一致の説明を費用未照合の説明から分離し、同じキー・モデルの再入力を繰り返させない。新規台帳への公開計画登録を使った実Firefox回帰で、この拒否、手動確認前の停止、通常ボタンによる復帰、明示開始までrunnerが起動しないことと単回実行を検査する。架空キー・額・計画・音声管理・差し替えrunnerのみで、実DotsやAPIは使わない。PC/390px実画像は`/home/user/_archive/DenwaMate/budget-bootstrap-2026-11-12/plan-recovery-{blocked,ready}-{desktop,390}.png`に保存した。

実測の検討（2026-11-11取得）：公式Usageの1 requestは入力1395 token、CSVの同モデル出力は850 tokenで、公式CSVの取得時点集計は[非公開]（うちLive [非公開]）。これは一度の観測・表示額であり、将来の入力・総委譲回数の上界や請求確定ではない。参考として、仮に入力1395・出力1024のResponsesが1回だけなら既存の割増式で[非公開]、Live 60秒の割増例[非公開]と合わせ[非公開]。ただしこれは遅延、未反映、次の入力量や総回数を含まない計算例で、次回計画・推奨値・請求上限ではない。60秒も1024も総額を強制しない。CSVの日次bucketは取得時点より後に終わり、過去5回の全反映や終了後処理を確定できず、自然会話の回数・入力・遅延引当を裏付ける根拠も不足するため、この観測だけでは実計画・実費照合を登録していない。

2026-11-12の後続：[第25回相談と独立Advisorの採否](consultation-and-decisions.md#d42)を踏まえ、次の一回に限る保守的な仮定を登録した。費用観測と計画の取得順は問わず、それぞれの24時間以内・同じ対象・現在のsource/設定・試行境界を確認する。新試行が観測後にある、未完了、終了や包含が未確認、対象・期間・観測が矛盾、保存に失敗した場合などは停止する。developer planでは、秒単位の試行終了と費用観測が同じ秒のとき前後を証明できないため停止する。古い費用を新しく取得したことにせず、CSVの日次bucket終端を請求確定時刻にも使わない。

公式CSVの取得時刻`2026-11-11T23:22:06Z`を期間終端・観測時刻として、観測額[非公開]を通常の公開照合へ適用した。登録した計画の見込みは次回Live [非公開]、Responses [非公開]、未反映引当[非公開]、従来余裕[非公開]で、観測額を含めて[非公開]。実費と仮定は別であり、請求確定額、実残高、serverによる回数cap、停止遅延の実測値や請求上限の保証ではない。当時の公開statusで試行5・pending 0・計画登録済み・費用判定`within_plan`を確認したが、これは音声準備や有料開始そのものではない。後続の[第6回](#trial6-silence)の費用は未照合であり、この旧判定を次回に流用しない。

### 第9回の再生候補診断（2026-11-12）

第9回は通話timer `00:00`の約8秒後に前準備でRuntimeErrorとなり、Live/Responses開始0、試行8/pending 0、音声は復旧した。原記録には候補数・error本文がなく、0件か複数か、相手の先行終話かは確定できない。画像上は終了後に通話パネルが消えたが、終話ボタンの操作eventはない。同条件の有料開始は繰り返さない。

**単回診断の実行前登録**：現在の対象画像とwindow/PID/開始tickを照合し、`python3 -B _dev/DenwaMate/tools/dots_output_diagnose.py --execute --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968`を最大一度だけ実行する。既存8767の公開`audio-prepare`とdesktop helperを使い、専用マイク・物理入力muteを確認する。発信後は同一processの録音/再生streamの件数・index・serial・接続先・状態を時刻付きで取得し、同一出力が一意で安定したときだけ公開scan/routeを照合する。会話や秘密は保存せず、画像判定はメモリ内だけで行う。Dots自身の専用mic streamは発生するが、こちらから音声は送らず、録音・adapter・Live/Responses・テストrunnerは起動しない。対象/分離不一致または接続後の複数候補では直ちに止め、観測loopの期限はtimerから8秒または開始から15秒とし、画像取得や終了処理の遅れは別にかかり得る。所有Dotsの実UI終話を試みてから音声を解除する。echo・遅延・挨拶反復の音声評価はこの無送音診断の対象外で、Dotsサービス自体の費用は不明。

- **単回結果**：06:57:51.448〜06:57:54.797Z、exit 2（複数候補のため停止）。06:57:52.264Zに開始し、06:57:53.707Zにtimer `00:00`を認識した。同時刻のsampleでは専用micを使う録音1件と、その同一processのplayback 3件（serial `39665`・`39671`・`39684`、前2件corked、最後はuncorked）を観測した。timer直後も3件のため、候補を選択せず06:57:54.311Zに実UI終話した。終話後の最初のsampleは録音0件・playback 4件で、後の別読取では録音0件・playback 1件（corked）だった。playbackがすべて消えたとは扱わない。
- 公開audio-releaseはidle、元の既定入出力・物理入力mute状態・専用source消滅を確認し、保存キー・試行8/pending 0を維持した。音声送信・録音とLive/Responses開始は0、結果は`_temp/DenwaMate/runs/dots-output-diagnose-20261112/result.json`に保存した。候補が一意でなかったため公開scan/routeや音声の往復は試していない。uncorkedが1件でも、それが通話対象で他が無関係とは証明できないため、分離条件は緩めない。今回の3件は第9回の8秒間の候補数や相手側終話を証明せず、前回の失敗原因は未確定のまま。次の障害は混在させず通話の出力を一意に識別する根拠であり、この観測だけでは既存待機・終話処理を変更しない。実会話・聞き取り・echo・遅延・受付も未検証である。

<a id="trial9-selection-blocked"></a>
### 第31回助言後の継続前停止（2026-11-12）

- [相談と独立Advisorの採否](consultation-and-decisions.md)を受け、上記の原診断を再利用した。timer時の3候補は通話前sampleに存在せず、終話直後のsampleでは3件とも残存し、唯一uncorkedだった候補も残った。この観測は通話との対応や、後刻の状態・通話専用性を証明しない。新しい診断や同じ有料操作は繰り返していない。
- 実画面で今回の目的・架空情報・異常時停止だけをDotsへ伝え、自由に話す準備返信を確認した。画像は`_temp/DenwaMate/runs/desktop-dots-automation/trial9-continuation-role-{draft,sent,response}-20261112.png`。対象window `0x100000d`、PID 2705517、開始tick 18801945、641×968を照合。公開状態は保存キーあり、試行8/pending 0、音声idle、`within_plan`、既定音声復旧だった。キー本文は読んでいない。
- 通話固有の出力対応を得られないため、`--execute`は実行せず、`continuation-001/result.json`に**通話・録音・APIいずれも未開始**の前準備停止を保存した。第9回の原結果と後続診断は変更していない。この記録は実操作・実会話の成功ではない。新たな実通話がないため、新しいDots UI終話や通話中routeの確認もない。
- helperの安全停止と、既存診断と同型の入力による選別候補の分類・監視述語を非課金で検査する。実機で候補を通話に結び付ける手段、実route後の連続監視、分離・echo・遅延・聴取の評価はなお未完成であり、述語の合成検査をそれらの実証にしない。第8回後の公式観測[非公開]、未反映想定[非公開]、次回の仮定見込みと実請求は別に扱い、厳密な請求上限も保証しない。Rust受付・音声内容・ASR・Dotsの文字返信・人の聴取は別々に扱い、今回はいずれも新たな受付成功の証拠がない。

### 第31回後：通話中選別を組み込む単回計画（2026-11-12）

- 前節は当時の停止記録であり、通話との合理的な対応を本試行中に得る方針を改めた。既存の通話前ChatGPT streamを記録し、実UIのtimer、専用micに新たに接続した録音のserialとprocess個体、通話前後の出力serial・接続先・状態を比較する。mic出現の近傍で新規作成または既存停止状態から活動に変わった出力が一つだけで安定した場合に限定して、公開scanと一致するその一本を専用sinkへrouteする。複数変化や不明な個体・接続先は拒否し、唯一uncorkedやPID単独では選ばない。これは合理的な時間的対応であってOSによる通話固有タグや聴取の証明ではない。選択後も入力・process・候補・状態・専用sinkの混入とUIを監視し、変化や既存の異常停止条件で取消・終話・所有設定の復旧へ進む。観測の間に起きて消えた変化やすべてのechoを検出できる保証はない。
- 実行前に現画像で対象と寸法を見直し、Dotsには架空の短い用件を自由に話すよう依頼した。入力と返信画像は`_temp/DenwaMate/runs/desktop-dots-automation/trial9-rebound-role-{draft,ready}-20261112.png`。対象window `0x100000d`、PID `2705517`、開始tick `18801945`、サイズ`641 968`を再照合した。公開状態の保存キー・試行8/pending 0・`within_plan`・音声復旧も確認したが、金額判定だけで分離や聴取を証明しない。キー本文は読まない。
- **実行前の単回recipe**：`python3 -B _dev/DenwaMate/tools/desktop_dots_trial.py --execute --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968 --run-dir /home/user/_temp/DenwaMate/runs/dots-live-trial9-rebound-20261112`。同じ診断や終了済みの有料操作を再演せず、新しい結果を保存する。専用入力と選択出力の分離・保存キー・予算条件が成立した場合だけ、既存の公開入口で`gpt-live-1`/`harema`とmanaged Responses `gpt-6-luna`を一回開始する。経過・累積usageは各60秒先着、無制限再接続なし、失敗時の自動再課金なし。通話自体のDots側費用は未確認。受付・音声・聴取・文字返信は別に判定する。
- **実結果**：上記recipeを08:14:50.186〜08:14:55.471Zに一度実行しexit 2。専用micの録音stream `40017`・ChatGPT子process `2706151`/開始tick `18802347`と画面timer `00:00`を確認した。通話前はChatGPT再生0、最初に録音を観測したsampleでは同processに新規再生`40006`・`40012`・`40025`の3件があり、前2件はcorked、最後はuncorkedだった。3件とも同じ時間幅で現れたため対象を一意に選べず`call-output-ambiguous`で停止した。`audio-scan`/`audio-route`/`audio-confirm`・専用monitor録音・Live/Responses開始は0。終話前の実画像で`00:02`と終話ボタンを確認してUI終話を操作し、その後は録音stream 0、画像上も通話パネルなし。終話直後のmetadataでは上記3再生は残り、4件目も出現したので、その後の用途や通話対象を推測しない。公開audio-releaseはidle、保存キーあり、試行8/pending 0、元の音声設定復旧を確認した。原結果・時系列は`_temp/DenwaMate/runs/dots-live-trial9-rebound-20261112/result.json`、終話後画像は`_temp/DenwaMate/runs/desktop-dots-automation/trial9-rebound-after-hangup-20261112.png`。過去の結果・録音は変更していない。
- 結果検査では記録された同型metadataから曖昧な選別を再計算し、route/録音/API未開始・UI終話event・復旧を検査する。仮の単一変化に対する公開routeと監視の回帰は実機での選別・分離成立ではない。今回、受付文字・Rustの候補/確認・専用音声も得ておらず、実聴取、echo・遅延や自然な会話・受付は未検証。音声・queue・文字の既存停止条件は万能なecho検出を保証しない。第8回後の公式[非公開]は06:03:42Z時点の観測、未反映[非公開]は仮定引当であり、次Live [非公開]・Responses [非公開]と余裕[非公開]は別の見込みで、請求確定・請求上限保証ではない。
- 停止結果を保存した後、選択できた場合の開始前条件を補強した。所有する2本のrecorder PIDがそれぞれ専用monitorに接続してデータを受け取っていることは開始前と通話中に、公開prepared状態に保持されたmanaged audio・料金計画条件が要求と一致することは開始直前に確かめる。今回の実操作では選別前に止まっており、この追加分の実route・録音・APIでの効果は未検証。結果を作り直すために通話を反復していない。
- 今回の短い通話について、分からないことは推測せず自由に感想を述べるよう文字で尋ねた。画像`trial9-rebound-feedback-draft-20261112.png`で入力、`trial9-rebound-feedback-final-20261112.png`で送信・既読を確認したが、08:18Z時点では新しい返信は表示されていない。以前の感想を今回の感想や実音声の聴取として扱わない。新しい通話は始めていない。

### 複数候補の複合観測による単回計画（2026-11-12）

- 上の停止は当時の実結果として保持する。前回の関数は新規3本をすべて「変化」と数え、2本が継続してcorkedでも一律に拒否した。本人の第一フェーズ優先と第31回の方針に合わせ、通話前のbaseline、UI timer、専用micの新しい録音、対象processと開始tick、録音出現付近の出力の生成または活動化、選んだ1本の持続を合わせて評価する。新規の他候補も、観測中ずっとcorkedかつID・接続先・状態が不変なら、それだけを理由に拒否しない。唯一uncorkedまたはPIDだけでは選ばない。競合する活動、途中消失や不明な状態、録音・個体変更は拒否する。
- 前回の原時系列を同じmetadata表現で再評価すると、専用録音の出現前に再生0、同一processの3本中2本は観測中ずっとcorkedで、1本だけが活動しUI timer後まで続いていた。この複合条件には合うが、終話直後にも活動した1本は残っており、**通話音声そのものと断定する証拠ではない**。今回の一時的な時間的対応を使う試験的判断であり、候補数のみや過去の観測を現在の対象識別の代用にしない。対象外の候補は試し録りしない。
- ルート直前に対象個体・録音・全候補と専用sinkが変わっていないか再確認し、公開scanで一致した1本だけを移す。移動後・確認後・準備前・開始直前と通話中に、専用sinkへ他の入力が混入しないこと、選択IDとprocess、録音元と他候補の状態を確認する。不一致、物理入力の分離喪失、echoの兆候、queue圧迫・遅延蓄積、挨拶反復や無活動などでは停止・終話・復旧する。観測間の短い変化や全echoの検知、対象性や聴取の保証ではない。
- **実行前の単回recipe**：現在の実画像・対象window `0x100000d`、PID `2705517`、開始tick `18801945`、`641 968`、Dotsの自由発話の準備、保存キーと現在の費用gate・音路復旧を直前に確認した場合だけ、`python3 -B _dev/DenwaMate/tools/desktop_dots_trial.py --execute --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968 --run-dir /home/user/_temp/DenwaMate/runs/dots-live-trial9-observed-20261112`を一度だけ使う。条件不成立ならAPI前に停止する。既存8回を含む30 USD、`gpt-live-1`/`harema`とmanaged Responses `gpt-6-luna`、経過とusage各60秒先着、1接続、未反映想定・余裕を維持する。旧結果を上書きせず、有料操作の自動反復はしない。Dots側の費用は不明。
- **単回結果**：08:30:45.400〜08:30:53.187Z、exit 2。事前の実画像で、上記の自由な用件と個人情報を使わない依頼を送信し、Dotsの準備返信を確認した（`trial9-observed-role-{draft,sent,ready}-20261112.png`）。実UI timer `00:00`と、専用micの録音`40243`・対象process `2706151`/開始tick `18802347`を観測。通話前の再生0から3本が出現し、2本corked・1本活動の状態が持続したため、活動候補`40251`を公開scan/route/confirmで専用sinkへ単独移動し、移動後の分離を確認した。これは音声の内容や通話固有性の証明ではない。
- 続く準備中、他の2候補が観測から消えたため`playback-candidates-changed`で停止し、APIのprepare/startは0。UIで終話を操作し、実画像`trial9-observed-after-hangup-20261112.png`には`0:05・通話が終了しました`と表示された。終話直後には選択候補が残り、別のcorked入力も専用sinkに現れた。**原結果**`_temp/DenwaMate/runs/dots-live-trial9-observed-20261112/result.json`ではaudio-releaseが2回失敗し、`audio_release_unconfirmed=true`・`audio_restored=false`のまま終了している。この原記録を成功へ書き換えていない。
- その後、物理入力・既定sinkは元へ戻り、ChatGPT録音0、専用sink上の入力0・monitor録音0となったことを確認してから、既存公開`audio-release`を一度だけ再試行し、`ok=true`・音声idleを取得した。現在の既定入出力・物理入力mute解除・専用source消滅、保存キー、試行8/pending 0を別途確認した。音声解除の実装は、同じ失敗時にすぐ再試行するのでなく、所有sinkのIDを再照合し、入力・録音が消えるまで最大3秒待ってから一度だけ再試行するよう修正した。消えない場合やIDが変わった場合は変更せず未確認とする。今回の単回試験は再実行していない。
- **音声・文字・Rust・感想の区別**：専用monitor名を指定した`caller.wav`・`return.wav`は各2秒、前者はpeak 6589・非ゼロ8734 sample、後者は全ゼロだった。両recorderの接続確認が完了する前の停止であり、数値は発話内容・通話相手・聴取・echo不在を証明しない。音声の実聴取はできていない。DenwaMate API未開始のため今回の受付文字・Rust受付状態は得られておらず、自然な受付・訂正・割込・遅延の評価もできない。Dotsの文字による事後感想は別途尋ね、音声やRustの観測と混同しない。
- 事後にDotsへ自由に感想を尋ねたところ、文字返信では自身の短い挨拶だけを挙げ、電話番の言葉や用件のやり取りは覚えておらず、音質・間・話しやすさの感想も言えないと述べた（`trial9-observed-feedback-{draft,sent,final}-20261112.png`）。これはDots側の事後文字申告であり、その挨拶が録音に含まれたという実聴取や文字起こしの証拠ではない。

### 停止中peerの消滅を反映した単回継続（2026-11-12）

- 上の原結果と後続の音声復旧は変更しない。原sampleのroute後にcorkedだった2本だけが消え、選択対象・録音・processが残ると、旧監視は`playback-candidates-changed`で停止することを再現した。選択済み対象・専用mic・所有process・専用sinkと唯一入力を照合したうえで、元から不変でcorkedだった未選択peerの消滅だけを許す。成功した観測だけを次の監視基準へ反映し、古い基準に戻さない。新規・再出現、他peerの活動/状態変更、選択対象・録音・processの変更やsink混入は拒否する。選別時のUI・録音・時系列に基づく複合判断と停止理由は変えていない。
- 影響回帰では原記録と同型のmetadataを使い、route・confirm・準備・watchの連続観測で段階的な消滅と再出現の拒否、異常時に基準を更新しないこと、活動化・新候補・選択変更・capture/process変更・sink混入を検査する。これらは通話音声の内容や自然な受付の証明ではない。
- **実行前の単回recipe**：実画面・現在のwindow/PID/開始tick/寸法、架空の短い用件を自由に話す依頼と準備返信、保存キー・試行8/pending 0・費用gate・音声復旧を確認した場合だけ、`python3 -B _dev/DenwaMate/tools/desktop_dots_trial.py --execute --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968 --run-dir /home/user/_temp/DenwaMate/runs/dots-live-trial9-resume-20261112`を一度だけ実行する。実行中も既存の分離監視と異常停止、Live/Responses各60秒先着・単回接続、終了・所有音声復旧を保持する。過去8回込みの30 USD、公式観測[非公開]、未反映想定[非公開]、次回仮定見込みと余裕を区別し、厳密な請求上限を保証しない。Dots側の費用は不明。条件が成立しなければ実行しない。
- **実行と復旧**：実画像で依頼・送信・準備返信を確認し（`_temp/DenwaMate/runs/desktop-dots-automation/trial9-resume-role-{draft,sent,ready}-20261112.png`）、公開状態は保存キー・試行8/pending 0・`within_plan`・音声idle、対象は上記window/PID/tick/寸法だった。recipeを08:41:50.770〜08:42:29.808Zに一度実行しexit 0。録音とtimerに時間的に対応した候補`40680`をroute/confirm後、停止中peer 2本の消滅を通過して2本の専用monitor録音を確認し、公開prepare/startへ進んだ。経過・usage各60秒を待たず、18秒の音声活動なしで`no-audio-activity-18s`停止、runnerは`interrupted`・30.77秒・usage 24秒、接続1回、`closed`・channel終了・所有PBX停止・費用記録を観測した。音声活動閾値は発話の理解や沈黙の原因を判定しない。UI終話の操作後、実画像に`0:36・通話が終了しました`を確認（`trial9-resume-after-hangup-20261112.png`）、公開audio-releaseはidle・元の音声設定へ復旧した。結果原本は`_temp/DenwaMate/runs/dots-live-trial9-resume-20261112/result.json`。
- **音声・ASR・受付・感想を分離**：専用monitorの`caller.wav`と`return.wav`は各30秒、peakはそれぞれ7142・27103、非ゼロsampleは34519・28745。これらは有音の数値であり、内容の聴取や相手の理解の証明ではない。実聴取は未実施。公開ASRはcaller「うむ用件で話すね」、assistant「はい、どうぞ。」という短い断片を記録したが、音声との照合はできていない。名前・用件・折返し先は全て未取得、Responsesへの委譲・Rust受付は観測されず、自然な受付・訂正・割込は未達。終了媒体の`output_expired_bytes=49600`も観測したが、音声未進展との因果は未確定。Dotsの事後文字返信は、自身の挨拶と「準備できてるよ。架空の用件で話すね」までは覚えているが、電話番の言葉や用件の会話は覚えておらず、音質・話しやすさは評価できないという申告だった（`trial9-resume-feedback-{draft,sent,final}-20261112.png`）。ASRや聴取結果と同一視しない。
- 実行後の公開状態は試行9/pending 0、保存キーあり、費用`unreflected_unknown`・`allowed=false`、音声idle。第8回後の[非公開]を第9回込みの実額と扱わず、今回の公式額・未反映額は未確認。費用の再照合と無進展・音路の原因検討をせずに有料再試行しない。旧原結果の`audio_restored=false`と、その後の別の復旧記録も保持する。

<a id="trial9-cost-and-evidence"></a>
### 第9回後の公式費用と保存済み会話証拠（2026-11-12）

- 親が公式Usageで一度取得したPersonal / Default project・全API source・2026-11-10〜11-12の日次明細CSVを、原本と旧CSVを上書きせず`_temp/DenwaMate/downloads/cost_2026-11-10_2026-11-12-after-trial9.csv`へ保存した。2978 bytes、SHA-256 `76c0c8a3660ffd5803d5a794af3f7939e12c212af86b4fb9187cfbd6d8ca2c2f`、原本と同一bytesを確認。取得完了は09:01:32.126Z、親による初読取は09:01:39.488969Z。CSVの日次bucket終端11/13 00:00Zは未来の集計枠であり取得・請求確定時刻ではない。CSVにはaccount識別子が含まれ、外部相談へ原本を送っていない。
- 明細合計は**[非公開]**。Liveは11/11の162秒/[非公開]と11/12の186秒/[非公開]で合計348秒/[非公開]。第8回後の同一対象CSVとの差は11/12のLive 24秒/[非公開]のみで、他の明細は同じ。公開第9回のusage 24秒に整合し、同日の54秒×3回と24秒も186秒に一致する。過去5回については本人の同一project確認と既存の広い時刻境界を用い、個別日時は作らない。追加4件の公開記録はすべてclosedで、第9回は08:41:57〜08:42:28Z、読取より前に終了。これは包含の合理的根拠であり、個別請求の確定や今後の未反映ゼロの証明ではない。
- 操作前の公開終了結果・statusを`_temp/DenwaMate/runs/trial9-cost-reconciliation-20261112/before-reset-public.json`へ保存・再読取し、通常8767 `/setup`の`reset`、`register-budget-plan`、`reconcile-budget`を09:13:02Zに実行した。各公開応答も同じディレクトリへ保存した。計画は現在のsourceと9回境界へ登録し、第25回の入力922000 token、本体8回・遅延8回・Live遅延120秒、実際の価格確認00:09:57Zを維持。集計の期間終端と観測時刻には初読取を秒に切り下げた09:01:39Zを使用し、取得をやり直したことにはしていない。保存キーの本文や私有台帳を直読・直書きせず、原結果・音声を保持した。
- 公開応答は試行9・pending 0・計画`registered`・費用`within_plan`・保存キーあり・setup/audio `idle`。観測額[非公開]、未反映の**想定引当[非公開]**、次回Live仮定[非公開]、Responses仮定[非公開]、余裕[非公開]の比較合計は[非公開]。`responses_usage=incomplete_or_unknown`・`monetary_cap_guaranteed=false`を保持する。これは請求確定や30ドルの厳密な上限保証ではなく、公開費用条件の成立だけをもって次の有料通話を開始しない。
- **過去2回の違い**：保存結果と停止理由には違いがあり、いずれも受付完了を証明しない。両回の録音には信号が記録されたが、聴取や文字との音声照合はできておらず、実入力への到達や理解を証明しない。会話と録音の詳細は私的な元記録に保持する。
- 第9回最後のinput/output overflow・staleは各0、forwardedは1208/1205だが無音frameを含み、可聴性や相手への到達を証明しない。`output_expired_bytes=49600`は挨拶中の早着peer queue等の累積破棄で、固定挨拶そのものの消失や今回返答途絶との因果は未確定。TTLや18秒停止を仮説だけで緩めない。**最大の不足は、電話番の返答がDotsの実入力まで届き理解可能だったか**の証拠であり、特定の故障箇所と同一視しない。録音・既存記録を再利用し、波形や時計の精密化、似たfixture、同じ有料試行を増やさない。
- 指定ChatGPTの[第32回相談](consultation-and-decisions.md#trial9-consultation-32)は親が送信済みで、最後に引き継がれた観測は回答生成中・完了未取得。依存する重要方式の選択は親が完了回答を取得してから行う。この費用照合と証拠整理では新しいDots通話・音声設定変更・Live/Responses開始を行っていない。自然会話・受付完了、聴取・訂正・割込は未実証。

<a id="dots-input-receipt"></a>
### 第32回後のDots入力確認：単回実行前（2026-11-12）

- [第32回完了回答](consultation-and-decisions.md#trial9-consultation-32)を採用する。Dotsへ目的・自由な反応・不明時は推測不要とだけ伝え、確認音声の本文は事前の文字に含めない。送信と準備返信は`_temp/DenwaMate/runs/desktop-dots-automation/dots-input-receipt-20261112-role-{draft,sent,ready}.png`で確認した。
- 現画像とwindow `0x100000d`・PID `2705517`・開始tick `18801945`・`641 968`を照合した。実行前recipeは作業ディレクトリ`/home/user`で`python3 -B _dev/DenwaMate/tools/dots_nonbilling_probe.py --execute --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968`を最大一度。既存の非課金connector・公開runner・LocalCaller/bridge/Rustと専用二経路を使い、旧`dots-nonbilling-path-20261112`は変更しない。DenwaMate Live/Responsesは開始しない。Dots側費用は不明。
- 実アプリのマイク選択は、専用入力の作成中に実画面の候補・選択・チェックを観察して記録し、同じDots会話画面へ戻してから続ける。実画面の選択を確認できなければ通話せず復旧する。通話後に録音のsource/index/serial/mute・対象processと既存の複合選別を照合し、選択出力・専用sink・他入力を継続監視する。終話後、仮想入力を外す前に元のアプリ設定「既定」を復旧する。
- 正常経路のRust挨拶が終了した後も選択callerに活動が観測されなければ、同一WAVを専用return sinkへ最大一度直送する。callerに何らかの活動がある場合は内容を推測して直送しない。安全異常・分離喪失・queue圧迫・遅延・echo・無活動・経過上限では停止し、危険なまま直送しない。callerの活動は意味対応や実聴取を証明せず、無活動も相手内部の無反応の証明ではない。原音と結果を残し、実観測・事後の文字申告・自然な受付を区別する。
- **単回の原結果**：09:38:52.754〜09:38:57.852Z、exit 2。専用source作成中の実画面`dots-input-receipt-20261112-image-001.png`には`DenwaMate_Dots_microphone`が表示され、選択後の`image-002.png`の欄にはその名前が途中まで表示された。ただし長い選択名によって欄がy=276からy=342へ移動し、旧座標で再展開しようとしてチェック確認に失敗した。原resultの`app-microphone-not-selectable`は自動確認器の停止理由であり、候補が表示・選択できなかったという意味ではない。設定の実通話への適用は未確認。通話開始・録音・LocalCaller試験開始・本経路送出・直送・DenwaMate有料API開始はすべて0で、反応比較は未評価。原結果`_temp/DenwaMate/runs/dots-input-receipt-20261112/result.json`は変更しない。
- **復旧の時系列**：原結果では音声`idle`・`audio_restored=true`だが、アプリの元選択の自動復旧は失敗し`cleanup_errors=["app-mic-restore"]`・`app_mic_restored=false`だった。専用入力解除後の画面は選択デバイス使用不可を示し、表示だけの「既定」にはチェックがなかった（`dots-input-receipt-20261112-recovery-menu.png`）。その後、実UIで「既定」を選び直し、チェックを実画像`dots-input-receipt-20261112-recovery-confirm.png`で確認した。既定入出力・物理入力mute・専用source消滅・Dots録音0も再確認し、別記録`app-mic-recovery.json`に保存した。これは原結果の自動復旧成功への書換えではない。
- **後続の局所修正と限界**：選択欄の移動を実画像から検出し、復旧時も元の項目を画面上の実位置で探してチェックまで確かめるようにした。原画像と復旧画像を使う小回帰で、移動後の欄・2種類のメニュー位置・チェックあり/なしを区別した。修正後の再通話や音声送出は行っておらず、選択後の実UI自動操作・通話中stream・本経路と直送比較・聞き取りは未検証。登録された結果検査の「原結果にcleanup errorなし」は事実と異なるため満たせない。原結果と別復旧の双方を報告する。
- **継続の実行前recipe**：原結果と既存画像を変更せず、専用の未使用run-dirと画像prefixを使う。2026-11-12 09:50Zの実画面`dots-input-receipt-continuation-20261112-preflight.png`は音声設定の「既定」を示し、window `0x100000d`・PID `2705517`・開始tick `18801945`・`641 968`を再照合した。Dotsへの目的・自由な反応・不明時は推測しないという指示と準備応答は先の画像を再利用する。作業ディレクトリ`/home/user`で`python3 -B _dev/DenwaMate/tools/dots_nonbilling_probe.py --execute --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968 --run-dir /home/user/_temp/DenwaMate/runs/dots-input-receipt-continuation-20261112`を最大一度実行する。安全停止・対象限定・最大二送出・所有復旧の条件は上記のまま。DenwaMateの有料APIは開始せず、Dots側費用は不明。
- **継続の実結果**：09:52:15.787〜09:52:34.084Z、exit 2。専用入力の候補を選び、実画像`dots-input-receipt-continuation-20261112-image-003.png`でチェックを確認した。しかしホーム画面の文言が保存画像の「今日は何が気になりますか？」から「準備ができたらどうぞ。」へ変わり、古い文言を比較するナビゲーションが会話へ戻る前に停止した（`image-005.png`、`image-021.png`）。実通話、LocalCaller試験、音声送出、直送、DenwaMate有料APIはいずれも0回で、通話中の録音streamと音声到達は未評価。自動復旧は成功し、`image-029.png`でアプリの「既定」のチェックを確認、PC音声`idle`・`audio_restored=true`・Dots録音0・`cleanup_errors=[]`。原結果と別復旧記録のSHA-256は実行前後で変わっていない。新結果は`_temp/DenwaMate/runs/dots-input-receipt-continuation-20261112/result.json`に保全した。
- **この結果に直結する修正**：ホームの変動する挨拶文に代えて、実画像で確認した固定のChat/Work切替欄とホーム入力欄を併せて照合する。既存のサイドバー・通話ボタン確認は維持する。新旧の実ホーム画像では一致し、設定・会話・サイドバー画像では一致しないことを確認した。これは次回に向けた局所修正であり、本実行は再演していない。Dotsが実音声を聞いたことや自然な受付の証明にはならない。
- **固定UI判定後の実行前recipe**：2026-11-12 09:58Zの実画像`dots-input-receipt-homefix-20261112-preflight.png`で音声設定の元の「既定」欄を確認。window `0x100000d`・PID `2705517`・開始tick `18801945`・`641 968`を再照合し、専用run-dirは未使用。目的・自由な反応・不明時に推測不要の指示と準備応答は上記の画像を再利用する。作業ディレクトリ`/home/user`で、次の正確なコマンドを最大一度実行する：`python3 -B _dev/DenwaMate/tools/dots_nonbilling_probe.py --execute --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968 --run-dir /home/user/_temp/DenwaMate/runs/dots-input-receipt-homefix-20261112`。安全停止・対象限定・最大二送出・所有復旧は維持し、DenwaMate有料APIを開始しない。Dots側費用は不明。
- **固定UI判定後の実結果**：上記コマンドは一度だけ実行し、exit 2。原結果`_temp/DenwaMate/runs/dots-input-receipt-homefix-20261112/result.json`の開始・終了は09:59:11.688〜09:59:32.027Zで20.339秒、CLI全体の所要時間は別途測定していない。専用マイク候補のチェックを実画像`dots-input-receipt-homefix-20261112-image-003.png`で確認し、固定UI判定を越えて同じ会話へ戻り、Dots開始とtimer `00:01`を観測した（`image-016.png`）。通話後の録音streamはindex/serial `45734`、source index `45642`、PID `2706151`、mute/corkedともfalseだった。ただし原結果は作成した専用sourceの**期待indexを保存しておらず**、このsource indexとの一致を原結果だけでは証明できない。通話画像のマイク図柄には斜線があるが、それが操作ボタンか状態表示かは未判別で、アプリ内部で音声が有効だった証拠にもならない。
- **停止と診断**：`isolated-route`で`RuntimeError`となり、出力route・LocalCaller試験・本経路PCM・直送は始まらなかった。原結果には例外メッセージが保存されていないため、停止原因を一意には断定できない。保存された同一表現のstream観測では、候補`45699`は活動中、`45723`と`45729`はcorkedのまま選別前に消失していた。今回の保存観測を既存`select_changed_stream`へ渡し、録音source `45642`が期待mic indexだったと**仮定**すると`RuntimeError: playback-candidates-changed`を再現した（0.073秒、実通話なし）。期待indexが異なった場合はそれ以前の録音source確認で停止しうる。この条件付き診断を実行時の確定原因やDotsの能力問題に読み替えない。安全異常下で直送しておらず、実入力への音声到達、本経路・直送の比較、自然な会話や聴取は未評価。
- **事後復旧の別記録**：`image-018.png`の終話操作後、元のアプリ選択「既定」のチェックを`image-026.png`で確認。原結果は`app_mic_restored=true`、音声`idle`、`audio_restored=true`、`cleanup_errors=[]`。別途の現状態metadata確認でも元の既定入出力、物理入力muteなし、`dm_dots_` source/sink各0、ChatGPT録音0を確認した。物理micやPC全体の録音はしていない。DenwaMate有料API開始は0、Dots側費用は不明。前2回の原結果と事後復旧記録は上書きせず、実行前後のSHA-256も一致した。次の必要事項は、期待mic indexと実録音の対応を結果に残し、選別前の非活動候補消失を安全に扱えるかを既存監視と矛盾なく検討すること。今回の単回通話は再実行しない。
- **第33回後の局所変更**：[相談結果](consultation-and-decisions.md#trial9-consultation-33)を採用し、初期選別・route直前の2回・通話中のpeer変化判定を揃えた。未選択peerは観測履歴を保持したまま常に不変corkedの場合のみ消失を許し、再出現・競合活動・対象やcapture/processの変更・専用sink混入は拒否する。保存homefix sampleの実測sourceを仮の期待値として、消失の継続と危険な変更の拒否を既存`--check-stream-selection`で検査する。原実行の期待値・停止原因を補完したことにはしない。
- **第33回後の実行前recipe**：2026-11-12 10:20Zの実画像`_temp/DenwaMate/runs/desktop-dots-automation/dots-input-receipt-aligned-20261112-preflight.png`で元のマイク欄「既定」を確認。window `0x100000d`・PID `2705517`・開始tick `18801945`・`641 968`と音声復旧状態を再照合し、新規run-dirの未使用を確認した。先の目的・自由な反応・不明時は推測不要という指示と準備応答を再利用する。作業ディレクトリ`/home/user`で次を最大一度：`python3 -B _dev/DenwaMate/tools/dots_nonbilling_probe.py --execute --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968 --run-dir /home/user/_temp/DenwaMate/runs/dots-input-receipt-aligned-20261112`。専用mic画面選択・OS capture照合・出力分離が成立した場合だけ本経路PCMを一回、無活動時のみ同PCMを専用returnへ一回直送し、異常時は直送せず終話・所有復旧する。DenwaMate有料APIは開始せず、Dots側費用は不明。
- **第33回後の単回実結果**：原結果`_temp/DenwaMate/runs/dots-input-receipt-aligned-20261112/result.json`は10:21:28.789〜10:22:08.217Z、exit 2。`image-003.png`で専用マイクにチェック、準備したmic index `45986`と通話中capture source `45986`の一致、同一processの通話出力1本と専用sinkへのrouteを確認した。実際にも不変corkedの未選択2本が選別前に消えた後、初期選別・route・通話中監視を通過した。ローカル試験開始1回、Rust挨拶終了とreturnへの`output_forwarded=214`を観測したが、`input_overflow=1`で安全停止した。直送0回、DenwaMate有料API開始0回。runnerの`closed`・channel終了・所有PBX停止とUI終話操作を記録し、`image-030.png`で元のマイク「既定」のチェックを確認した。発話の内容対応・実聴取・本経路と直送の比較・自然受付は未評価であり、PCM転送や音量を受信成功としない。
- **実行後の局所補強**：capture照合後に新たな未選択peerが現れる場合も拒否するよう判定を補強した（選択対象自体の時間相関した新規作成は引き続き許す）。実行時の保存sampleを補強後の純粋関数へ再投入すると同じ対象を選択し、新しい通話や音声操作は行っていない。実通話そのものはこの追加ガード前の候補で行った。
- **原失敗と事後回復を分離**：自動cleanupは`audio-release`と`test-server`を失敗と記録し、原結果の`audio_restored=false`は変更しない。アプリの元選択と既定入出力・物理入力muteは復旧していたが、所有caller sinkが残存していた。port `18767`に待受がなく所有PBXも停止済みだったため、同portをbindして既存`ExternalAudio.recover()`でjournalの個体を照合し、使用中の他streamがないことを確認して残った所有sinkを回収した。最初のport bindは`TIME_WAIT`で失敗し音声変更はなく、`SO_REUSEADDR`でbind後に回収した。事後記録`audio-recovery.json`では10:23:19.993Zに`idle`・journal消滅・`audio_restored=true`、現在の音声状態も復旧を確認。原journalは`audio-journal-before-recovery.json`に保全し、原resultのSHA-256は事後記録と一致する。これは原操作のcleanup成功への書換えではない。`test-server`失敗の内部理由は未特定で、終了後のport待受なし・所有PBX停止の観測と区別する。
- **入力滞留の非課金再現と修正**：実音声を使わないloopback AudioSocket peerと20msごとの合成PCMで、修正前は11秒間に入力551 frame・転送537・`input_overflow=6`・`input_stale=0`、送信間隔平均20.483msだった。同じ入力・経路の修正後は入力551・転送549・overflow/stale各0、平均20.009msだった。出力がない間の固定4ms `recv`待ちが送信期限を繰り返し越え、20ms入力より消費が遅れる再現可能な経路である。期限までの残り時間で`recv`を短くし、送信時は従来の4ms timeoutに戻す。キュー上限8、古いframeの破棄と停止基準は変更しない。決定的な時計・PCMを使う既存公開runnerの回帰では、受信待ちの0.1ms超過を加えた修正前の12秒相当でoverflow 7を再現し、修正後は順序・鮮度・通常callerの送信間隔も検査する。これは一つの原因候補の再現と改善であり、元の実通話で同じ遅延が生じたことや、別の送信待ち・スケジューリング圧迫がないことの証明ではない。
- **終了失敗の局所補強と限界**：原resultは最初の`audio-release`拒否を記録し、保存journalには最終的に所有caller sinkのみが残っていたが、拒否したstreamや例外詳細は記録されていない。既存releaseは個体・使用状況を確認し、静穏にならなければ回収を保留するため、単に待機時間や安全基準を変更しない。`run_server`は`setup.close()`の例外後も`finally`でlistenerのshutdownを呼ぶが、旧probeはその例外時にserver threadのjoinを飛ばす。またsetup socketのclose例外ではserver shutdownと結果保存まで飛ばすことをmockで再現した。例外を失敗として残しつつshutdown後のjoinを必ず試み、未終了も`test-server`として記録し、setup socket失敗後も残りの所有資源回収と結果保存を続ける。これらは元の`audio-release`/`test-server`の発生原因を特定したものではなく、原結果・事後回復記録は変更していない。実通話・追加API・音声設定操作は行わず、Dotsへの意味ある受信と自然受付は未検証。
- **期限追従修正後の実行前recipe**：2026-11-12 10:51Zの実画像`_temp/DenwaMate/runs/desktop-dots-automation/dots-input-receipt-paced-20261112-final-preflight.png`で元のマイク欄「既定」を確認し、window `0x100000d`・PID `2705517`・開始tick `18801945`・`641 968`を再照合した。公開状態は保存キーあり、試行9/pending 0、音声idleで、既定入出力・物理入力mute・専用source/sink・Dots録音の復旧を確認した。キー本文は読んでいない。Dotsには目的・自由な反応・不明時は推測不要を改めて伝え、送信と準備返信を`dots-input-receipt-paced-20261112-role-{sent,ready}.png`で確認した。音声の本文や固定回答は文字で先出ししていない。旧結果を変更せず、新規run-dirを使用し、作業ディレクトリ`/home/user`で次を最大一度実行する：`python3 -B _dev/DenwaMate/tools/dots_nonbilling_probe.py --execute --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968 --run-dir /home/user/_temp/DenwaMate/runs/dots-input-receipt-paced-20261112`。専用micの画面選択・OS captureとprocessの照合・出力の複合識別と専用sinkへの分離が成立した場合に限り本経路で既存PCMを一回送り、無活動時のみ同PCMを専用returnへ最大一回直送する。分離不能・混入・echo・遅延・反復・queue異常では直送せず停止・終話し、アプリと所有音声を復旧する。DenwaMate有料APIは開始せず、Dots側費用は不明。固定PCMや有音を実聴取・自然受付の成功とはしない。
- **上記の原結果と局所修正**：10:52:02.508〜10:52:21.005Z、exit 2。専用micにチェックした後、設定画面からホームではなく既にDots会話へ直接戻ったにもかかわらず、ホームだけを待つ`return_to_dots`が`dots-conversation-not-confirmed`で通話前に停止した。実画像`dots-input-receipt-paced-20261112-image-006.png`でDots会話と電話ボタンを確認し、旧判定がこの実画像を拒否することを非操作で再現した。Dots通話・LocalCaller試験・PCM本経路送出・直送・DenwaMate有料API開始はいずれも0。原結果`_temp/DenwaMate/runs/dots-input-receipt-paced-20261112/result.json`は保存し、元のアプリmic「既定」・PC音声・所有deviceの復旧、`cleanup_errors=[]`を確認した。設定から直接戻った場合は実画像のDots固定タイトルと電話ボタンを併せて照合し、従来のホーム経由も維持する局所修正を行う。電話ボタンだけでは会話相手を判断しない。これは元の音声滞留の原因や実受信の証明ではない。
- **画面復帰修正後の継続recipe**：原結果のDots通話・送出は0であり、原結果を上書きせず、引き続き合計一通話・本経路一送出と不応答時のみ直送一送出の上限を守る。2026-11-12 10:56Zの実画像`dots-input-receipt-pacedfix-20261112-preflight.png`、同じwindow/PID/開始tick/寸法、保存キーあり・試行9/pending 0・音声idle、既定音声と所有deviceの復旧、未使用run-dirを確認した。直前のDotsへの目的・自由な反応・不明時は推測不要の送信と準備返信は`dots-input-receipt-paced-20261112-role-{sent,ready}.png`および上記の実会話画面で確認済み。作業ディレクトリ`/home/user`で次を最大一度：`python3 -B _dev/DenwaMate/tools/dots_nonbilling_probe.py --execute --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968 --run-dir /home/user/_temp/DenwaMate/runs/dots-input-receipt-pacedfix-20261112`。専用mic・capture/source/serial/mute・process・選択出力・専用sinkの分離、異常時停止と復旧、DenwaMate有料API開始0、Dots側費用不明は前recipeのまま。
- **継続の原結果**：`_temp/DenwaMate/runs/dots-input-receipt-pacedfix-20261112/result.json`は10:56:36.169〜10:57:20.605Z（結果内の時刻差44.436秒）、native exit 2。`image-003.png`の専用mic選択、期待source index/serial `47096`と録音source `47096`、録音index/serial `47188`・mute/corked false、process `2706151`、時間的に対応した出力index/serial `47153`と専用sinkへのroute/confirmを観測した。実UI timerと一回のDots開始・終話も記録し、終話後の実画像には`0:23・通話が終了しました`が表示された。公開非課金runner・LocalCaller/bridge/Rust経由の挨拶完了と`output_forwarded=214`、入力834 frame、input/outputのoverflow/stale各0を観測した。修正後のこの一回で以前のoverflowは観測されなかったが、元の実通話の真因や実音声全体の改善を確定しない。
- **内容と比較の限界**：挨拶後の専用callerに活動があったため、既存の安全条件どおり直送は0回、結果は`caller-activity-content-unassessed`。信号・転送数は内容対応や聴取の証明ではない。Dotsへ本文を先出しせず、直近通話で聞こえたこと・自分の発話・感想を自由に尋ねた（`dots-input-receipt-pacedfix-20261112-feedback-{draft,sent,observed}.png`）。事後の文字回答では、認識記録に「キャリブレート」の反復や「通過」「買った」「います」等の断片があり、意味がつながらず推測できないと伝えて再度お願いしかけたところで記録が終わったと述べた。一方、元音声が実際にそうだったか断定できず、音そのものや間を振り返れず音質・遅延は分からないとも述べた。既存PCMの文は「お電話ありがとうございます。」であり、この事後申告から本経路での内容対応は確認できない。直送自体は未実施なので「双方不成立」とも断定しない。文字申告は録音の実聴取ではなく、自然な会話・受付、訂正・割込の評価も未実施。
- **自動解除失敗と事後復旧**：原結果には`app_mic_restored=true`だが`audio_restored=false`、`cleanup_errors=["audio-release","test-server"]`が残る。`image-029.png`でアプリmic「既定」のチェック、runnerの`closed`・channel終了・所有PBX停止、adapter exit 0を確認した。解除後に既定入出力と物理micのmuteは元に戻り、Dots録音0・port 18767待受なし・所有PBX不在だった一方、所有caller sinkとmonitorだけが残った。原journalを`audio-journal-before-recovery.json`へ保全し、portを確保した上で同じjournalのmodule/device/serialと他のsink-input・source-output不在を照合し、既存`ExternalAudio.recover()`で所有資源を回収した。別記録`audio-recovery.json`は10:58:20.835Zに`idle`・journal消滅・`audio_restored=true`を記録し、原resultのSHA-256と対応する。公開8767は保存キーあり・試行9/pending 0・音声idleのまま。原結果の失敗は変更せず、自動解除失敗の内部原因も確定していない。DenwaMate有料API開始0、Dots側費用は不明。
- **現実装で再現した別の解除不備**：所有moduleのunload自体は完了したが応答だけ失われると、旧実装はjournalにそのmoduleを残し、後続のreleaseでもmodule不在を所有確認失敗として扱い続けた。記録済みmodule ID・specと、作成時に結び付けたdeviceの名前・index・serialを再照合し、それらの不在と関連stream不在を確認できた場合だけjournalから当該entryを除く。IDやdeviceの再利用、serialの変更、不完全な所有記録、対象deviceを使用中の他streamなどは回収せず未確認のままにする。待機延長や他アプリの終了は行わない。
- 非音声fixtureでは、消滅した選択streamの解除後、unload応答喪失による初回の`audio-release`失敗を保持したまま、probeの後続shutdownから実際の`TrialSetup.close`・`ExternalAudio.release`と復旧判定を通した。残った他streamは移動せず、journalと所有deviceの消滅、既定・muteを検査する。再利用や不明な所有者は回収を拒否する。これは上記pacedfixの拒否理由が応答喪失だったという証拠ではなく、原journalに残ったcaller sinkは別途実在していた。修正後の実通話・実PC音声設定・Dotsの聴取や自然受付は検証していない。
- **第34回後の直送条件**：[指定相談の完了回答](consultation-and-decisions.md#trial9-consultation-34)に従い、本経路は再演せず、内容対応未確認という理由で一通話・専用returnへの一送出だけを比較する。実画像`dots-direct-role-{draft,sent,ready}-20261112.png`で、確認音声の本文や固定台詞を先出しせず自由な反応を求め、準備返信を確認した。`dots-direct-preflight-20261112.png`で元のmic「既定」、window `0x100000d`・PID `2705517`・開始tick `18801945`・`641 968`を照合した。既定音声、所有deviceと18767の空き、新規run-dir、既存WAVのSHA-256 `088413610fab93e2ea3f8110ef2925d20c00e3bf07c5892144af172b783f164d`・mono PCM16/8 kHz・34193 framesを確認した。作業ディレクトリ`/home/user`で登録済み`python3 -B _dev/DenwaMate/tools/dots_nonbilling_probe.py --execute --direct-only --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968 --run-dir /home/user/_temp/DenwaMate/runs/dots-input-receipt-direct-20261112`を一度実行した。
- **直送の原結果**：11:48:06.273〜11:48:39.143Z、exit 2。専用mic index/serial `48197`と通話録音source `48197`・録音serial `48289`・mute/corked false、通話に時間的に対応した出力serial `48254`と専用caller sinkへのrouteを確認した。専用return serial `48186`には直接再生process `3444900`とstream serial `48570`を観測し、直送回数1・終了code 0。通話中の実画像`image-016.png`のmicボタンには斜線が見えるが、それが現在状態を示すか操作の意味を示すかは未確認であり、OS側のmute falseだけからアプリ内の入力状態を断定しない。実UIに終話`0:15`が表示された。DenwaMate有料API・LocalCaller試験開始は0で、自然受付や実聴取の証拠ではない。Dots側費用は不明。
- **今回の原解除失敗と別途復旧**：原`result.json`は`audio-release`失敗・`audio_recovery.attempted=false/status=refused`・`final_audio_phase=unconfirmed`・`audio_restored=false`を記録した。同時にserver shutdownは成功し、アプリmicは「既定」に戻った（`image-029.png`）。その場の救済照合が拒否した具体的理由や、過去を含む通常解除失敗の真因は確定できない。非所有資源を強制回収せずjournalを残し、終了したserverのportを別の所有者として正当に確保した後、残ったcaller module/device/serial一致と他stream不在を再照合した。既存recoverを一度だけ使った別記録`audio-recovery.json`では11:50:06.566Z、`idle`・journal消滅・`audio_restored=true`。原結果SHA-256 `c1c6f5fb09711d2ec3ed5369ff1e30263208631db083ebaea02e28f0bcf911df`と原journalのcopyを保持し、事後復旧を元の自動解除成功に書き換えていない。
- **終了後handoffの局所修正**：通常解除が失敗した場合、同一setup所有者・journal・module/device/serialとstreamを照合する従来の救済をまず維持する。照合段階で拒否され、実際の`recover()`が未実行だった場合だけ、対象の音声objectを同じ所有者から切り離して暗黙の解除再試行を防ぎ、server終了とthread停止後に元のloopback portを排他的に確保する。同じobjectとjournalを既存ガードで再照合して`recover()`を最大一回呼ぶ。server終了後も古いWebSocket handlerが残り得るため、後続復旧中はsetupの公開音声参照を戻さない。先行の`recover()`が実行済みなら失敗・未確認でも後続で呼び直さず、port競合、所有・serial不一致、他stream使用やserver終了未確認も強制回収せず保留する。`audio_release`、終了前の`audio_recovery`、`test_server_shutdown`、`audio_recovery_after_shutdown`、終了前の`audio_phase_before_shutdown`、最終`final_audio_phase`・`audio_restored`を分けて残し、通常解除の失敗を成功に書き換えない。非音声fixtureでは、終了前の照合拒否後にportを確保し、所有module/monitorの回収と元のdefault/mute復旧、非所有の再生・録音stream、serial不一致、先行recover失敗、port競合、server終了失敗時の保留を検査する。これは原失敗の原因を特定した証拠でも、修正後の実機自動復旧・内容到達・自然会話の成功でもない。
- **内容比較の限界**：直送後、本文を示さず自由な感想を尋ねた実画像`dots-direct-feedback-{draft,sent,final}-20261112.png`で、Dotsは自身の発話を挙げた一方、「キャリブレート」の反復や「とうきょう」「います」などの断片を認識したと文字で申告し、元音声・音質・間は評価できないと述べた。申告された断片は確認音声の文に対応しておらず、直送の内容到達も未確認。以前の断片が同じ会話に残っているため事後文字申告への影響も排除できない。異なる通話の比較であり、経路だけを原因と断定しない。録音・活動・事後申告を実聴取や自然な受付の成功にはしない。

### Dots設定と既存代替の確認（2026-11-12、第9回再開より前）

- 現在のDotsを含むデスクトップアプリで対象window・PID・開始tickを再照合し、アカウントメニュー→「設定」→「音声」を直接開いて上から下まで確認した。この画面にはマイク・言語・音声チャットの声とショートカット・音声入力等があるが、**通話再生だけの出力先選択は見当たらなかった**。通話中画面は開いていないので、他画面を含む不在や内部実装の制約までは断定しない。実際に見た画面で指定の`python3 -B _dev/DenwaMate/tools/desktop_dots.py --window 0x100000d --pid 2705517 --start-ticks 18801945 --capture output-settings-20261112.png`を一度実行し、生成画像を直接確認した。画像は`/home/user/_temp/DenwaMate/runs/desktop-dots-automation/output-settings-20261112.png`、下端は同じ場所の`settings-navigation-voice-bottom-20261112.png`。
- 現在の画面には「音声チャットと音声入力に使用」する**マイクの選択欄**があり、一覧には「既定（デフォルト）」と物理入力候補が表示された。既定にチェックがある状態を`settings-navigation-microphone-menu-20261112.png`で確認し、別の選択はしていない。以前の「アプリ内にマイク選択がない」という前提と現画面は食い違う。ただし一覧の表示だけでは、仮想入力が選べること、設定が実際のDots通話に適用されること、通話再生出力の識別は証明できない。メニューを閉じ元の会話へ戻した（`settings-registered-restored-20261112.png`）。音声設定・既定デバイスは変更しておらず、その後の既定入出力は物理analog、既定入力muteなし、ChatGPT録音streamは0だった。
- 既存Firefox 154.0・geckodriver 0.37.1は存在するが、それ自体は自然な発信者ではない。既存`web/app.js`のAudioWorkletは交代用ブラウザ端点で、合成tone・固定発話か明示マイク入力を扱う。`LocalCaller`の`phone-free`は固定音声、`external-pcm`と`external_pcm_bridge.py`は明示された専用二経路を8 kHz・mono PCMで双方向に運ぶ境界であり、発話内容を生成する相手ではない。物理マイクも固定音声も自然なAI対話の代替として使っていない。
- 別プロジェクトの既存`llama-server`が127.0.0.1:8080で待受中とsocket・process名・実行体のmetadataから分かったが、モデル、利用権限、音声認識・合成を含む双方向能力は未確認。引数・環境・モデル・キーは読まず、接続やAPI要求もしていない。通常PATHの`piper`・`espeak`・`espeak-ng`・`whisper`・`vosk-transcriber`等の実行体と、今回の`python3`の主要な音声モデルmoduleは見つからなかった（`espeak-ng-data`は存在）。この限定調査だけでPC内の全資源の不在は断定しない。**既存資源だけで実行可能な自然音声の相手と専用双方向経路は、まだ確認できていない。**
- 次は、既存相手候補の利用可否とリアルタイム音声入出力を秘密に触れず確認し、実在する場合だけ専用経路と既存`external-pcm`境界への最小接続を検討する。Dotsについては通話固有の出力識別と通話中の監視が引き続き未実装で、`call_output_binding_available()`は`False`のまま。新方式の採用・実行前には指定ChatGPTへの相談が必要であり、今回採用していない。新規通話・録音・API・同条件の診断は起動せず、過去結果・保存キー・費用を変更せず、他processに操作を加えていない。自然会話・受付・聴取は未検証。

<a id="trial8-cost-and-path"></a>
### 第8回後の費用と非課金音路の単回計画（2026-11-12）

- 取得済み公式CSVは2978 bytes、`_temp/DenwaMate/downloads/cost_2026-11-10_2026-11-12-after-trial8.csv`へ同一bytesで新規保存した。SHA-256 `2a14d14c2dea1d15d865d0ad20ba8c51867e9a4707ec1ecc0b6a05ce489a1d31`。取得完了06:03:32.170Z、元ファイル読取06:03:42.831404Z。Personal / Default project・全API source・11/10〜11/12の合計は[非公開]、第7回後との差[非公開]、Live合計324秒、11/12のLiveは162秒/[非公開]。日次bucketの未来終端を取得時刻としていない。旧CSV・原結果・音声は保持する。
- 公開終了結果を`_temp/DenwaMate/runs/trial8-cost-reconciliation-20261112/before-reset-public.json`に保存後、公開`reset`・`register-budget-plan`・`reconcile-budget`を順に実行。価格は実際の00:09:57Z、集計期間終端と観測時刻は秒精度の06:03:42Z、試行8/pending 0、現在のsourceを使用。公開状態はキー保存済み・setup/audio idle、計画registered、費用within_plan、請求上限保証なし。台帳直読直書きやキー本文の読取はしていない。
- 公式観測[非公開]、未反映の想定引当[非公開]、次Live見込み[非公開]、次Responses見込み[非公開]、余裕[非公開]の比較合計[非公開]。公式残高や確定請求ではなく、未反映ゼロや8回・120秒の実測上限を意味しない。費用だけでは音路の安全性も次の有料通話も許可しない。
- **実行前登録**：実Dotsの現在画面・個体と専用入出力を確認した上で、`python3 -B _dev/DenwaMate/tools/dots_nonbilling_probe.py --execute --window 0x100000d --pid 2705517 --start-ticks 18801945 --size 641 968`を最大一度だけ実行する。新規loopback port 18767の既存`run_server`へ既存`LoopbackLiveServer` connectorと架空キーを注入し、専用`LocalCaller`、実Asterisk/Rust、既存`external_pcm_bridge.py`を使用する。通常8767の`start-test`は有料であり使わない。Rustの既存4.274125秒挨拶だけを一回流し、架空connectorの連続toneは抑止する。Dotsの返答は固定しない。対象限定meterのみ記録し、物理mic・PC全体をcaptureしない。個体/経路の不一致、queue圧迫、遅延蓄積、検出されたechoで停止し、所有した通話・adapter・meter・音声設定を回収する。非課金はDenwaMate Live/Responsesについての表現で、Dotsサービス自体の費用は未確認。到達波形は理解・聴取・自然会話の成功ではない。
- **単回結果**：現画面で試験目的・架空情報・異常時停止だけを伝え、Dotsの「挨拶が聞こえたら、短く自然に返事する」という文字準備返信を確認した。実画像`nonbilling-dots-{draft,sent,response}-20261112.png`を保持。登録commandは06:18:47〜06:19:06Z頃に一度だけ実行しexit 2。対象専用入力・唯一の出力routeを照合し、実画面で通話timer `00:00`、Rustの`greeting_done`を観測した。実際の終話画像・指示と結果は`_temp/DenwaMate/runs/desktop-dots-automation/dots-nonbilling-path-20261112-image-*.png`と`_temp/DenwaMate/runs/dots-nonbilling-path-20261112/result.json`に残した。`greeting_done`自体は相手の聴取を意味しない。
- 専用return録音と既存挨拶の**最も一致した160 sampleの一箇所**は相関0.994472。挨拶後のloopback入力は196 frame、peak 9340、専用caller録音とloopbackの最も一致した160 sample一箇所は相関0.9862だった。独立に全offsetを探索した前者は後続のオフライン比較、後者は単回resultの値。これは短い波形の到達を支持するが挨拶全体や返答の内容、発話者の意図、聞き取り、echoの有無を証明しない。未聴取・原因未確定を維持する。
- `input_overflow=1`を検出して`bounded-audio-queue-pressure`で中止したため、正常完走とは扱わない。中止判断後に相関計算を先に行ってからcancelしていたため即時停止にはなっていなかった。この実行後、後処理の相関計算をcancel・終話・回収の後に移し、同条件の実通話は再実行しない。入力pressureの原因は特定していない。閉鎖・対象channel/PBX回収、adapter exit 0、Dots終話、音声idle・既定デバイス復旧、ChatGPT録音0、元8767の試行8/pending 0・保存キー・公式照合を確認した。終了後の実画面`desktop-dots-automation/nonbilling-dots-restored-20261112.png`には「0:16・通話が終了しました」と表示された。追加Live/Responses API開始は0。

独立点検で、補助HTTP `/status`の取得失敗がWebSocketの取消と終了待ちを妨げる経路、および非課金probeの終話画像取得失敗時に所有Dotsの復旧を試みない経路を確認した。HTTP観測は補助扱いとし、取得不能でも既知のactive phaseに対する取消・終了待ち・音声回収を続ける。終了結果のHTTP取得不能は取消未確認とは分けて残す。Dots終話処理は既存helperと共有し、UI終話後も録音が残る場合はPID・開始tick・実行ファイルを再照合した所有個体だけに既存SIGTERM fallbackを使い、録音消滅を待つ。個体不一致にはsignalを送らない。修正前の2経路を非課金mockで再現し、既存`--check-images`に回帰を追加した。これは失敗時回収の修正であり、上記単回操作のexit 2・overflow・復旧の原記録や音声は変更せず、実通話・有料APIも再実行していない。

### 無活動検出の暫定修正（2026-11-12）

第8回ではcaller/return両方のlastが固定されたまま、return側がcaller側以上だったため従来の二つの無応答分岐はどちらも該当しなかった。`desktop_dots_trial.py`は両meterを独立に追い、どちらかの新しい活動で一般無活動時計を更新する。開始から双方無活動、片側未開始、挨拶状態未設定でも12秒で既存eventへ警告、18秒で停止理由を記録して停止する。12/18秒は**今回の実験用暫定条件**であり、最適・安全な自然会話の間隔や「無進展確定」を証明しない。終了済み/終了中runnerへの不要cancelを避け、経過60秒とusage 60秒の先着停止、異常停止、録音失敗時の回収は保持する。

meterの`last`はpeak 500以上のchunkを**読み取ったmonotonic時刻**であり、音声取得時刻や発話終端ではない。`parec`/PipeWireで約2秒のbufferingが観測時刻に影響し得ることを残す。実際のbuffer長・発話終端や精密な応答時間は未測定。非課金の既存`--check-images`ではScoutの固定時刻例と第8回実record、12/18秒の境界、短い間・片側更新・初期無音・終了済み・録音所有回収をassertする。後続の有料実会話での効果はまだ観測していない。


<a id="trial6-cost-observation"></a>
### 第6回を含む新しい公式費用観測（2026-11-12）

後続の取得では、動作するPlatform Homeから通常のUsage画面へ移動し、`Personal`の`Default project`、全API source、明細項目別、2026-11-10〜2026-11-12の日次コストCSVを出力した。本人の既存の「同じプロジェクト」という回答を保持し、別projectやCredit remainingから試験費用を推測していない。新しいCSVは`/home/user/_temp/DenwaMate/downloads/cost_2026-11-10_2026-11-12.csv`へ1844 bytesの原本として新規保存し、以前のCSVは上書きしていない。

- 取得時点の合計は **[非公開]**。以前の[非公開]に、11/12の`gpt-live-1`・54秒・**[非公開]**の行が加わった。公開記録の第6回（02:13:49Z〜02:14:50Z、usage 54秒、closed）と一致し、他の追加DenwaMate有料試行は行っていない。Live合計216秒/[非公開]、既存Lunaの各行は変更なし。
- ダウンロード要求は03:41:27Zに送られ、完了後にCSVを読み取り、保存・再読取を確認した実時刻は **2026-11-12T03:43:59Z**。この独立した取得完了確認時刻を公開照合の`observed_at`と期間終端に使った。11/12の行の日次bucket終端`2026-11-13T00:00:00`は未来の集計枠であり、観測・請求確定時刻にしていない。対象・期間・追加54秒の一致を包含根拠として転記したが、最終請求や将来の未反映額がゼロという証明ではない。
- 第25回採用済みの保守的な単回計画を、実行source・試行6の現在境界で、公開`register-budget-plan`へ **03:44:17Z**に再登録した。価格取得は既存の **00:09:57Z**を24時間内で再利用し、新しく取得したことにしていない。入力922000・出力1024・本体8回・遅延8回・Live遅延120秒・各60秒の仮定と、標準価格に対する既存の割増を維持した。計画登録と公式費用照合は別操作であり、台帳ファイルの直読・直書きはしていない。
- その後、通常8767 WebUIの「API利用額を照合する」から新しい公式額・同一対象・UTC期間・取得時刻・包含根拠・公開記録境界を送信した。公開応答は`within_plan`、試行6、pending 0、キー保存済み、setup/audioとも`idle`。費用条件上の次回開始は許容されたが、音声準備・接続・自然会話が成立したという意味ではない。
- 観測額[非公開]に対し、未反映の**想定引当[非公開]**、次回Live **[非公開]**・Responses **[非公開]**、従来余裕 **[非公開]**を分けた。比較用合計は **[非公開]**で、全過去6回込みの$30に対する仮定上の判断である。公開`remaining_usd`の表示値も、この想定式による値であって公式残予算・請求残高ではない。`responses_usage`は`incomplete_or_unknown`のままで、未知を0にせず、`monetary_cap_guaranteed=false`を保持する。

この費用更新中はLive/Responses、Dots通話、PCM adapterを起動していない。次の有料試行前には、[実アプリ操作](#desktop-dots-control)を再利用してDotsの実接続・最初の有音交換を確かめる。同じ無発話の60秒試行を繰り返すだけでは、自然な双方向受付の検証にはならない。過去の「第6回費用未照合」はその時点の履歴であり、この取得時点観測と区別する。

<a id="trial7-cost-observation"></a>
### 第7回を含む公式費用観測と再照合（2026-11-12）

- 第7回終了後に取得済みの公式CSV（2979 bytes）を使い、`Personal`の`Default project`、全API source、2026-11-10〜11-12の日次明細を確認した。原データの独立した読取完了は **2026-11-12T04:48:16Z**。後の再読取を新しい公式観測とはしない。原本と同じbytesの新規保存先は`/home/user/_temp/DenwaMate/downloads/cost_2026-11-10_2026-11-12-observed-044816Z.csv`（SHA-256 `0d94a72b33bea5ddc5876399fc95f8c4bde36543f9588ae794c2c440c63c40e5`）。第6回の1844-byte CSVや原結果は上書きしていない。
- この観測時点の全行合計は **[非公開]**。第6回までの[非公開]との差は[非公開]。11/12の日次Liveは108秒/[非公開]で、公開記録の第6・7回各54秒と一致する。同日のResponsesは入力の通常138・cache write 2346・cached 5138、計7622 token、出力563 token、計[非公開]で、第7回公開usageの入力7622・出力563とも一致した。11/11の日次Live 162秒/[非公開]と以前のResponses明細も保持される。日次集計の一致は個別請求の確定や未反映ゼロの証明ではない。
- 公開照合に使った期間は`2026-11-10T00:00:00Z`から上記の読取完了時刻まで。CSV上の11/12日次bucket終端`2026-11-13T00:00:00`は観測時点より未来であり、取得時刻や請求確定時刻ではない。最初の照合に転送ファイルの秒`04:48:11Z`を使った後、独立した読取完了を確認し、同じCSV・額・計画のまま`04:48:16Z`へ公開再照合して訂正した。再読取時刻を取得時刻として偽っていない。
- 費用操作前の公開状態は試行7・pending 0・費用`unreflected_unknown`・setup `finished`・音声`idle`。公開結果と終了時statusを`/home/user/_temp/DenwaMate/runs/dots-feedback-cost-20261112/before-budget-reset-public-result.json`へ保存・再読取してから、通常`reset`でsetupを`idle`にした。resetはserver内の一時的な結果表示を消すが、保存した公開結果、第7回の原結果・音声・独立点検の修正は変更していない。台帳を直接読み書きせず、公開`register-budget-plan`で現在の7回境界へ登録し、公開`reconcile-budget`で集計を転記した。
- 計画は第25回の仮定を維持し、価格確認は実際の`2026-11-12T00:09:57Z`を再利用。入力922000 token・本体8回・遅延8回・Live遅延120秒、出力1024 token/回を仮定する。観測額[非公開]、未反映の**想定引当[非公開]**、次回Live見込み[非公開]、Responses見込み[非公開]、余裕[非公開]の比較合計は **[非公開]**。未反映引当は実費でも完全な請求上限でもなく、8回や120秒は強制capでも実測値でもない。
- 別の公開status読取（05:01:01Z）は試行7・pending 0・直近2件closed・計画`registered`・費用`within_plan`・保存キーあり・setup/audio `idle`。既定入出力・物理入力mute=false・専用sourceとChatGPT録音streamがないことも既存の読取検査で確認した。`responses_usage=incomplete_or_unknown`と`monetary_cap_guaranteed=false`を維持する。`within_plan`は費用仮定の判定であり最終請求・本PoC合格・次の試行開始ではない。今回、音声設定の変更や新しいDots通話・有料API開始はしていない。

転記額が既知のLive秒数からの標準価格参考額を下回る場合は矛盾として停止する。既存の公式標準価格を基に長文・Fast・地域・cache writeの高い方を上乗せし、本人照合額＋遅延想定の引当＋次回Live/Responses見込み＋既存の[非公開]余裕を30ドルと比較する。想定は実費ではなく、単回出力1024 tokenも総委譲回数や請求額の上限ではない。適用料金・過去の反映が不明、24時間超、新しい試行の追加、保存失敗は停止・再照合対象。別サーバー間の最終判定と意図の保存は同じlock内で行う。終了未確認や再起動後に残ったactive意図をUIから自動解除する機能は未実装で、process・公式費用の確認と開発者による復旧対応が必要。ファイル編集や環境変数設定を本人に要求しない。

架空の公式額・根拠・既存計画・キーと差し替えrunnerによる実Firefox公開操作で、根拠なしの拒否、計画未確認の停止、未保存の変更の再照合、専門欄を開かない照合と単回開始、開始後の停止を確認した。PC/390px画像は`/home/user/_archive/DenwaMate/budget-simple-2026-11-12/`の`budget-first-{desktop,390}.png`・`budget-no-plan-{desktop,390}.png`・`budget-form-desktop.png`・`budget-form-390.png`・`budget-plan-desktop.png`・`budget-plan-390.png`。旧方式の画像は`/home/user/_archive/DenwaMate/budget-setup-2026-11-12/`に保持する。実請求や実キーではなく、実API・実Dots会話や初見の実ユーザー理解の検証ではない。

逐次台帳はキーや試験`runs`とは別の`/home/user/_temp/DenwaMate/budget-private/`に置く必要なアプリ私有データであり、scratchとして削除しない。有料開始前に未完了の試行意図を原子的に記録し、終了時に観測Live累積秒・終了状態・Responses token内訳を追記する。中断や保存失敗で未完了が残れば次の有料開始を拒否する。別serverとの同時開始も台帳lockと未完了記録で拒否する。架空connectorの非課金操作は実費台帳に混ぜない。Responses IDは重複照合の一方向hashのみで、キー・会話本文・応答本文を保存しない。破損/安全でない保存先は「確認できません」と表示して停止する。[詳細と限界](consultation-and-decisions.md#d37)

<a id="dots-ui-setup"></a>
## Dots音声試験の準備と解除

2026-11-12追記：本人からKubuntuのPC操作とDotsの開始・終話の自動化が明示許可された。以下に残る本人手動の記述はそれ以前の操作手順であり、現在の固定制約ではない。[実アプリ操作の確認](#desktop-dots-control)では、許可された担当者が対象画面を確認して操作する。実音声の安全条件・費用判定は引き続き別に満たす。

「Dotsと会話して試す」の「音声接続を準備」は、本人のPC共通設定変更許可に基づき、専用二sinkと返答virtual sourceを用意し、従来の既定入力・出力と物理入力のmute状態を記録する。既存の物理入力は一時muteし、`DenwaMate_Dots_microphone`を既定入力にする。**他の通話にも影響する。** 物理マイク音声の取得やPC全体音声の一括取得はしない。設定やdeviceの識別・状態を確認できない場合は進まない。APIキー・費用照合・実AI接続・Dots発信は準備だけでは行わない。

本人がDotsを手動開始した後、「対象の音声を探す」。専用仮想マイクを使う入力streamと同じ実行ファイル・プロセスに属する出力streamだけを候補とし、実行ファイル、PID、stream名を表示する。プロセス開始時刻も照合し、実在しない架空名やブラウザ名からDotsを推測しない。本人は実際のDotsだけで、他のタブやアプリと混ざらない対象だと確認して選ぶ。アプリが入出力を別プロセスで扱う場合やmetadataが足りない場合は候補にできない。記憶された物理入力、識別不能や混在を確認した場合は進まない。候補がなければ専用経路を解除し、Dots通話も本人が終了する。[第6回](#trial6-silence)には対象候補の選択・経路設定を観測したが、音声の到達や聴取は別途未確認である。

準備と本人の手動確認後も、実AIは別の設定・明示開始と既存の費用gateが必要。call bindingができた後に既存adapterが接続する。adapter接続や無音frameは双方向到達、Dots側選択、本人の聴取を意味しない。合成音による架空試験は実Dots会話ではない。終話・取消・失敗・時間切れの結果では対象channel、session、所有PBX、adapterと音声資源の確認を別々に見る。Dots通話は本人が終了する。

streamの元sinkと固有識別、作成要求・所有module、既定入力とmuteの変更意図は当該portの`runs/dots-audio-<port>.json`に変更前から保持する。再起動時は同じportを確保してから照合する。変更前の未使用で完全な準備だけは同一資源として引き継げるが、変更済み・不完全・使用中の状態は復旧対象とし、勝手に再接続しない。準備を引き継いだ画面は「準備を引き継ぐ」を押して所有を取得する。作成応答が不明な資源も種類・全引数・開始前inventoryと照合する。キー・音声・会話はjournalに保存しない。

journalの更新は同じディレクトリの一時ファイルへ完全に書き込み、fsyncして原子的に置換する。更新中断で以前の復旧記録をtruncateしない。観測済みの専用sink/sourceとmonitorは`object.serial`を含むidentityも記録し、引継ぎ・回収時に照合する。同名・同module IDでも再作成されたdeviceは回収しない。準備から回収完了まで同じrunsディレクトリの排他leaseを保持し、別portの重複準備を変更前に拒否する。process終了でleaseが解放されても、別portの未回収journalがあれば新規準備を拒否し、元のportの復旧を優先する。runnerのthread起動に失敗した場合も、所有音声の復旧を試み、復旧できない資源は未確認として残す。これらは協調する同実装serverの制御であり、本人の他アプリの設定操作を排他するものではない。

解除では元の出力routeと既定入力を照合して戻してから、所有deviceを回収する。本人が途中で変更した設定や同名で再作成されたdeviceを上書きせず、復旧未確認として残す。使用中の物理入力を勝手にunmuteせず、仮想入力やmonitorの利用者も切断しない。回収未確認ならDots通話など対象の利用を本人が終了した後、「準備を解除・試験を停止」で再試行する。反響、遅延蓄積、同じ挨拶の繰り返しがあれば停止し、Dotsも終了する。

Dotsが先に通話を終えて対象の出力streamが消滅した場合は、完全なinventoryで保存済みの`object.serial`が存在しないことを確認してroute記録を回収する。同じindexを再利用した別streamは移動しない。同じserialのstreamが生存し名称などが変わった場合や、inventoryを取得できない場合は消滅扱いにせず、未確認を保持する。

回収時は二sinkの再生streamだけでなく、付随する各monitorの録音streamも確認する。別クライアントが使用中なら、その入力を切断・別deviceへ移動させず資源と未確認記録を残す。本人がDots通話などの専用device利用を終了した後、「準備を解除・試験を停止」で回収だけを再試行できる。実行中の画面更新は通話を停止・再開せず、元の設定接続の権限も新画面へ引き継がない。終了後に未確認になった資源は、新画面から解除を再試行できる。

<a id="desktop-dots-control"></a>
## Kubuntu実アプリの開始・終話操作（2026-11-12）

本人の「PC操作でDots開始、終話まで」「自動テストを目指している」「Kubuntu側PCは自由に動かしていい」という指示により、開始・終話を毎回本人へ依頼する制約を更新した。音声設定は第26回の専用仮想入力・物理入力の一時mute・所有設定の復旧を再利用し、新しい課金接続や音声取得範囲は追加していない。

- 対象アプリは実行ファイル`/usr/lib/chatgpt/ChatGPT`。既存の`chatgpt.desktop`は`chatgpt %U`を起動する。実環境にはX11とXTestの共有ライブラリ、`xprop`、`xwininfo`、`spectacle`があり、追加パッケージなしで対象ウィンドウを操作できた。AT-SPIはアプリの外枠だけを返し、実会話のボタンは取得できなかったため、現行の実画像を確認したうえで限定的なX11操作を使った。
- `tools/desktop_dots.py`は、対象windowのPID・process開始tick・実行ファイル・WM_CLASS・表示状態・実測サイズを照合する薄い操作アダプター。現在の実画像を読んで決めた相対座標以外には使用しない。対象やサイズが変われば停止し、再画像で確認する。異なる画面への座標推測、盲目的な連打、汎用の無人GUI runnerを提供したものではない。撮影先は`_temp/DenwaMate/runs/desktop-dots-automation/`に限定し、既存画像を上書きしない。
- 先行した解除失敗では、本人の終話回答後もChatGPTの`RecordStream`が物理入力を参照していた。所有journalには元のmute=falseが残り、安全チェックが使用中入力のunmuteを拒否していた。実画面の閉じるボタンを操作するとウィンドウは非表示になったが録音streamは残ったため、観測済みPID・開始tick・実行ファイルを再照合した当該アプリだけへSIGTERMを送り、録音stream消滅を確認した。その後、通常の公開音声解除で元の既定入出力・mute=false・専用source 0を確認した。ウィンドウ非表示を終話や音声回収の証拠としない。
- その後、通常UIで専用マイクを先に準備して物理入力をmuteし、既存launcherでアプリを起動した。現行画面のDots通話ボタンをPC操作で1回押した（03:16:38.866Z）。開始前のChatGPT録音streamは0、開始後は1となり、実source indexが現在の専用virtual micと一致した。画面にはDotsの通話パネルが表示されたが、「発信中」の表示だけから相手の接続完了や理解を推定しない。
- 現行画像で確認した赤い終話ボタンをPC操作で1回押した（03:18:07.836Z）。ChatGPT録音streamが0になり、実画面には「1:28・通話が終了しました」の履歴が追加され、後続画像では通話パネルも消えた。本人の開始・終話操作は不要だった。これは約89秒のDots GUI操作確認で、Live/Responsesの60秒試験を実施したものではない。Dotsサービス自体の費用は不明。
- 終了後は通常UIの音声解除を行い、公開状態`idle`を確認した。第6回の記録・保存キーは保持され、試行6・pending 0・費用`unreflected_unknown`のまま。DenwaMateの有料APIやadapterは追加起動していない。

画像は同専用ディレクトリの`before-recovery.png`、`file-menu.png`、`relaunched-before-call.png`、`dots-navigation-tooltip.png`、`automatic-call-start.png`、`call-connected-and-mic-tooltip.png`、`automatic-call-ended.png`、`call-end-settled.png`。ファイル名は撮影時の用途であり、接続完了の証明ではない。担当者が画像自体を読み、実状態と比較した。新しい一般ユーザー向け画面デザインの相談や、指定ChatGPTへの第27回相談を行ったという主張ではない。

今回確かめたのは対象アプリのPC操作による開始・終話と音声設定復旧であり、自然な双方向会話・受付3項目・本人の聴取品質・実機PoCは未達。第6回の公式費用照合と、実会話の最初の有音・返答の確認を続ける。以前の一回の音量診断は再実行せず、native terminal未観測という制約も保持する。

<a id="dots-readiness-20261112"></a>
### テキスト準備と通話タイマー・専用返答の観測（2026-11-12）

[第27回と独立Advisor](consultation-and-decisions.md#dots-readiness-advice)を受け、Dots自身の接続状態を確かめてからAPI試験へ進む切り分けを行った。前の音量診断のnative terminalを埋めるための再実行ではない。今回もDenwaMateのLive/Responses・LocalCaller・PCM adapterは起動していない。通常8767の`start-test`だけで実Dotsの非課金結合になるとはしていない。

- `desktop_dots.py --paste-text`で、現在の実入力欄へ単行・非秘密の準備依頼を貼り付けた。貼付と送信は分離し、実画像で本文と送信先を確認して04:01:51.422Zに一度送信した。内容は「これから一度発信し、つながったら『こちらは相談の電話です。聞こえますか』と声で話し、文字では『準備できた』と返す」という依頼。04:02:16Zの実画像で「準備できた」の返信を確認した。これは文字での応答であり、音声や役割遵守の証明ではない。
- 貼付では既存のKlipper公開setterとXTestの現keymapを使い、window/PID/開始tick/サイズ/activeを照合し、押したキーを`finally`で解放する。クリップボードは今回のテスト文で置換し、既存の内容・履歴は読まない。元のクリップボード内容は復元していない。秘密を安全に貼付できる機能ではなく、テスト文以外には使わない。
- 通常UIで専用入力を準備し、物理入力mute=true、開始前ChatGPT録音0を確認して04:03:01.541Zに一回発信。15.147秒のmetadata観測では、録音streamが現在の専用virtual micに一致した。15秒後の撮影はactive window不一致で拒否されたため、対象PID/開始tick/windowを維持して再focusし、04:03:33Zの実画像で「発信中」ではなく`00:31`の通話タイマーを確認した。表示変化は接続状態の手掛かりであり、それだけで聴取・会話成立としない。
- マイクbuttonの実tooltipは「マイクをミュート」であり、斜線iconだけからミュート中とは推定せず、buttonの状態を変更しなかった。公開音声探索で、専用入力を使うChatGPT processと同一個体の唯一候補`Playback`を選び、通常UIの対象限定routeで専用caller sinkへ移した。
- 現在の入力・出力・専用sink/source、出力先に他のstreamがないことを照合した後、既存の4.274125秒の挨拶を専用returnへ**一度だけ**送った。専用caller monitorだけを14.5秒で打ち切って取得し、実サンプル14秒のWAVを`/home/user/_temp/DenwaMate/runs/dots-readiness-20261112/dots-first-response.wav`へ保存した。5秒以降のpeakは10079、非ゼロsampleは60640。`timeout`の実terminalは予定した124で、取得・変換は完了した。全PC音声・物理micは取得していない。この音はLocalCaller/adapterへ送っておらず、発話内容・理解・自然さや本経路到達を数値から主張しない。サンプルはローカルpreviewへ提示したが、本人が聞いたとの回答はまだない。
- 04:05:46.133Zに現在画像の終話buttonを一回押し、ChatGPT録音stream0を確認した。15秒は接続観測枠で、撮影focus回復・経路識別・音声取得・実画面確認を含む通話全体は約164.6秒、履歴は`2:44`だった。短い15秒の通話が完了したとも、Liveの60秒試行を行ったとも報告しない。Dotsサービス自体の費用は不明。
- 最初の通常音声解除は`unconfirmed`となり、既定入出力と物理mute=falseは戻ったが専用caller monitorだけが残った。録音0・ChatGPT playback0と所有journalの残moduleを実測してから、同じ通常解除を再度行い`idle`を確認した。台帳やjournalを消して復旧扱いにはしていない。現在も保存キー・試行6・pending0・費用`within_plan`を保持する。

実画像は`desktop-dots-automation/`の`readiness-text-before-send.png`、`readiness-text-posted.png`、`readiness-text-response.png`、`readiness-call-start.png`、`readiness-after-15s.png`、`readiness-microphone-tooltip.png`、`readiness-after-greeting.png`、`readiness-ended-and-restored.png`。開始前画像に以前になかった7秒の終了履歴と別の会話が現れたが、当該操作の実行者・音声はrootが観測していないため、今回の自動操作や有料試行の結果に加えない。終了後のDotsの文章による一般的な助言も、実音声聴取の確認には代用しない。

今回増えた事実は、明示した文字準備依頼への返信、通話タイマー、専用返答経路の有音と回収である。自然な一往復、聞き取り・訂正・割込、Rust受付、実LocalCaller/adapterでのDots到達は引き続き未達。既存合成tone検査を繰り返してこれらの証明にはしない。

<a id="trial7-public-automation"></a>
### 第7回：公開入口を一巡する実会話試験（2026-11-12）

後続の独立助言と採否は[第27回後の実試行判断](consultation-and-decisions.md#trial7-method-advice)。`tools/desktop_dots_trial.py`を追加し、現在の実画面を確認した担当者が、既存8767の公開controllerと既存desktop helperを一巡できるようにした。本体runner・connector・媒体実装や保存キーの取得方式は差し替えていない。通常の保存キー指定は`key=""`・`use_saved_key=true`であり、このscriptはキー本文を読まない。

- これは現在の第7回用の限定operator補助であり、一般ユーザー向けinstaller・汎用無人runner・無制限の自動試行機能ではない。現在window/PID/開始tick/寸法、担当者が読んだ参照画像、費用判定、試行6/pending0を前提にする。通話/終話buttonは参照画像の局所比較と対象個体照合、通話timerは既存Tesseractの数字認識で補助し、不一致なら盲clickしない。画像判定は音声理解の証明ではない。
- 04:25:47Zに実画面で発信者役の依頼を送り、「準備できた」の返信を確認した。架空の見積相談、山田みさき→山本への一度の訂正、折返し辞退、短い復唱確認・割込を依頼したが、指示を送ったことと実際の遵守は別である。
- 最初の自動一巡は04:26:46.345Z〜04:26:49.967Z、native exit 2。timerは見えたが、呼出直後の音声候補が複数だったためAPI start 0で停止し、自動終話・復旧した。費用記録は6件のまま。実測済みの短命Playbackの遷移を踏まえ、同PID/binaryの唯一出力が0.7秒安定するまで最大8秒だけ待つ局所修正を加えた。旧結果は`/home/user/_temp/DenwaMate/runs/dots-live-trial7-20261112/result.json`の原本のまま保持する。
- 操作の再登録ではexecution変更が拒否されたため、元の宣言済みcommandを保ち、API start 0・終話復旧済み・公開試行6/pending0の前準備に限って一度だけ続行する形に修正した。結果は同run下の`continuation-001/result.json`へ新規保存し、旧結果や画像は上書きしない。既に有料startを要求した回、未確認終了、二度目の続行は拒否する。ホストの失敗履歴・累積枠や条件は消していない。
- 修正後の同じnative commandは04:31:17.166Z〜04:32:26.371Zに実行しexit 0。公開start要求は一回、API開始要求は04:31:24.997Z、接続一回、`session.started`は接続試行から2.735秒、runner経過60.086秒・usage 54秒、`elapsed-limit`・`closed`・対象channel終了・所有PBX回収・budget記録を確認した。Dots履歴は`1:06`で、準備を含むDots通話時間とAPIの停止枠を混同しない。
- 専用入力→実LocalCaller→Asterisk/Rust→Live、および返答→既存bridge→専用returnを使用した。終了時の外部frameは入力2755・出力2700、overflow/staleは両方向0。AI音声packet最大2741、公開文字fragment受信124。これらだけでは自然さを判定しないが、今回は下記の内容対応する音声文字も観測できた。別の直接return挨拶は注入せず、本経路の挨拶を使った。

公開delta文字を時刻・speaker順に結合した主な経過（ASR表示であり、人の逐語聴取確認ではない）：

| session相対時刻 | 側 | 観測した内容 |
| --- | --- | --- |
| 8.0〜17.2秒 | caller | 「今のちょっと言葉がつかみにくかったんだけど、もう一度だけゆっくりお願いできるかな？…」 |
| 17.2〜27.8秒 | AI | 「はい、聞こえています。…お名前とご用件、折り返し先についてお聞かせいただけますか？」 |
| 31.4〜32.8秒 | caller | 「見積りの相談です」 |
| 33.6〜36.2秒 | AI | 「はい。見積もりのご相談ですね。」 |
| 41.4〜49.6秒 | AI | 用件の確認と氏名をまとめて質問 |
| 49.8〜50.8秒 | caller | 「山田美咲です」 |
| 51.0〜53.2秒 | AI | 「はい、山田美咲さんですね。」 |

この表示時刻差をそのまま実際の聴感遅延・割込成功率としない。callerの最初の聞き取り懸念、長い複合質問、会話途中の間を実音声と照合する必要がある。Rustは`[会話内容非公開]`・`[会話内容非公開]`・`[会話内容非公開]`。delegation 2、Responses created/completed各4、function complete 2、evidence match/Rust accepted/proposal applied各2を観測し、氏名訂正・折返し辞退・最終確認・受付完了はまだ実証できなかった。

専用caller/returnだけを各60秒の`caller.wav`・`return.wav`として同`continuation-001/`へ保存した。比較用`duplex.wav`は左caller・右return、正確な左右同期は未検証であり、精密な遅延測定用ではない。音声はローカルpreviewへ提示したが、本人の自然さ・聞き取り評価は未取得。全PC音声や物理micを録音したものではない。

終了境界では、wrapperが取得した`phase=running/state=ended`の直後にrunnerが`finished`へ進み、既に終わった回へのcancelが正しく拒否された。結果原本には`early_stop=audio-identity-or-isolation-changed`と`failure_class=RuntimeError`が残るが、これは終了処理で消えるdeviceを進行中の経路変化と判定した収集側の競合であり、APIが再接続したりclosedが失われたことではない。元の観測を改変せず、以降のwrapperは`ending/ended`で観測meterを止めて終了結果を待ち、終了済みcancel応答も拒否の事実を残して収集するよう修正した。公開文字が短いdeltaであることに合わせ、反復・echo判定の前に話者ごとの文字を結合する局所修正も行った。これらの後続修正は非課金の局所検査で確認し、同じ有料試行を再実行していない。

独立点検では、録音thread起動失敗、2本目の録音生成失敗、1本目のWAV保存失敗で、spawn済み録音の回収が漏れる経路を非課金で再現した。constructor失敗時のchild停止・回収、生成直後の個別所有登録、1本の失敗でも残りを停止して未確認分は再試行対象に保持する処理へ修正した。既存`--check-images`に3経路の回帰を含める。これは失敗時の所有回収の是正であり、第7回の実行・音声・結果原本や費用記録は変更せず、API・Dots通話も再実行していない。

その回の実UI終話・録音0・専用meter終了後、通常の公開audio-releaseで`idle`、元の既定入出力・物理mute=false・専用source0を確認した。試行直後は保存キー保持、試行7・pending0、費用`unreflected_unknown`で次の有料開始を停止した。第6回までの観測[非公開]を第7回込みの現在実額として流用せず、後に[新CSVで再照合](#trial7-cost-observation)した。本経路の意味ある往復が初めて観測できたことと、自然な受付PoC全体の完成は別である。

<a id="trial7-dots-feedback"></a>
### 第7回後のDotsへの感想確認（2026-11-12）

- 終話済みの実デスクトップ画面を確認し、対象window/PID/開始tick・表示サイズを照合してから、前回の聞き取り・間・長い質問や不自然さの感想と、次の自然な進め方を質問した。目的、架空情報、経過／累積usage各60秒先着と反響・遅延時の停止、開始・終話と費用判断はこちらが担当し今は通話しないことだけを伝え、台詞や順番は指定していない。キー・実番号・account ID・raw台帳は送っていない。
- 実入力欄に貼った全文を画像で確認して04:56:09Zに一度送信し、04:56:55Zの実画面で返信を確認した。`/home/user/_temp/DenwaMate/runs/desktop-dots-automation/`の`trial7-feedback-before-20261112.png`、`trial7-feedback-draft-20261112.png`、`trial7-feedback-after-send-20261112.png`、`trial7-feedback-response-20261112.png`を保持する。文字相談だけであり、同じ有料試行や通話を再実行したものではない。
- Dotsは、名前・用件・折返し先をまとめて尋ねたこと、その後の用件確認で自分が名前を答え、応答が噛み合わなかったと述べた。一方、音声の聞きやすさ・実際の間や遅延は文字記録から評価できず、訂正受付・折返し辞退・最終復唱・割込の成立も確認できないと明言した。次は架空の用件を台詞を決めず自然に話し、電話番が必要な項目を一つずつ尋ね、必要に応じて聞き返し・訂正し最後に内容確認する流れが話しやすそうだと提案した。
- 回答と公開ASRを照合すると、長い複合質問と見積・氏名の発話は記録されているが、二度目の質問は用件確認に続けて氏名も尋ねているため（会話内容非公開）はDotsの解釈として扱う。またDotsは（会話内容非公開）と述べたが、公開ASR全124 fragmentでは最後のcallerは（会話内容非公開）で、その後のAI復唱までであり、姓の訂正は表示されていない。直前の旧依頼に訂正指示があったことによる混同の可能性やASR欠落は残り、今回の文字返信だけで訂正発話・受付成功を確定しない。実音声の聴取照合も未実施。
- [採否と理由](consultation-and-decisions.md#trial7-dots-feedback-decision)：発信者側を自由にし、電話番の短い問いかけを次の検証仮説とする。次の自由な会話の成立・自然さ、氏名訂正・折返し辞退・最終確認・短い受付完了、本人による聴取は未検証であり、Dotsのテキスト上の提案を実音声の体験証明にはしない。次paidはこの作業では開始していない。

<a id="trial8-preflight-blocked"></a>
### 第8回の準備：指定相談の未完了で有料開始せず（2026-11-12）

- 当時、第7回の実結果とDotsの感想を踏まえた重要UXの新規相談は、この作業セッションの指定ブラウザが`browser.disconnected`で、送信も回答取得もできなかった。古い相談やDotsの返信を代用しない。[相談未完了と保留](consultation-and-decisions.md#trial8-consultation-blocked)を参照。当時voice指示は変更せず、起動中serverの再起動・公開も行っていない。後続の親セッションで[第28回の実相談](consultation-and-decisions.md#trial8-advice)を完了した。
- 当時のDots対象をwindow/PID/開始tick・641×968で照合し、05:10:59Zの実画像`/home/user/_temp/DenwaMate/runs/desktop-dots-automation/trial8-preflight-20261112.png`を確認した。表示は第7回後のやりとりで、前の依頼には「今は新しい通話を始めない」が含まれる。当時、新しい発信者役の依頼・準備返信確認・Dots発信はしていない。この画像や旧返信を次回の開始許可や音声理解の証明とはしない。
- 既存helperを試行7と試行8それぞれの開始前件数6/7に限定して適応した。7/pending 0、保存キーあり、setup/audio `idle`、費用`within_plan`と既定音声の復旧を公開状態・対象限定の非内容検査で確認し、05:12:37Zに`--record-blocked-consultation`で`/home/user/_temp/DenwaMate/runs/dots-live-trial8-20261112/result.json`を新規保存した。これは未開始と復旧の記録であり、試行結果や実音声ではない。第7回の原本と音声は変更していない。
- 当時、有料の`--execute`は呼んでいない。前準備記録からの後続では指定相談、voice変更と公開、対象再確認、Dotsの自由発話依頼・返信と開始前guardを確認したうえで、下記の単回試験へ進んだ。
- 当時の自然さ、聞き取り、応答速度、訂正・割込、短い受付完了はいずれも未検証。第7回の文字やpacket、およびこの未開始記録を実聴取や受付成功に読み替えない。

<a id="trial8-free-conversation"></a>
### 第8回：自由な役依頼と単回結果（2026-11-12）

- 第28回の[採否とLive指示](consultation-and-decisions.md#trial8-advice)を反映した。実画面で初めての取引先として架空の短い用件を自由に相談する目的と、架空情報・60秒先着・異常停止だけを伝え、台詞・順序・訂正回数・定型返信は指定しなかった。05:31:58Zに送信し、実画像でDotsの「初めて電話する取引先として、架空の情報で自然に相談する」という準備返信を確認した。入力、送信、返信の画像は`/home/user/_temp/DenwaMate/runs/desktop-dots-automation/`の`trial8-role-draft-20261112.png`、`trial8-role-sent-20261112.png`、`trial8-role-response-20261112.png`。
- 8767のUID、boot ID、開始tick、argv、listener、公開idle・保存キー・音声idle・pending 0を確認し、所有server PID 2680035だけを通常終了してPID 2740070へ更新。旧argvの`--adopt-prepared-desktop`は音声idleでは起動条件を満たさないため新serverには付けず、旧metadataは`current-ui-2026-11-12-before-trial8.json`に保持した。8765/8766は停止していない。キー本文・旧process秘密・raw台帳は読んでいない。
- source変更で既存計画が`plan_unconfirmed`となったため、公開`register-budget-plan`で05:33:40Zに7回境界へ再登録し、公開`reconcile-budget`で以前確認した同一CSVの観測時刻04:48:16Z・[非公開]を再照合した。新規公式取得を主張しない。入力922000・出力1024、本体8回・遅延8回・Live遅延120秒、未反映想定[非公開]、次Live [非公開]・Responses [非公開]、余裕[非公開]の比較合計[非公開]は計画仮定であり、実測遅延・実装上限・請求確定ではない。`responses_usage=incomplete_or_unknown`、厳密な金額上限保証なしを維持した。
- 実行直前にwindow `0x100000d`、PID 2705517、開始tick 18801945、641×968、音声復旧、試行7/pending 0/`within_plan`を確認。原前準備resultは残し、既存helperを一度だけ実行して`/home/user/_temp/DenwaMate/runs/dots-live-trial8-20261112/continuation-001/result.json`と専用`caller.wav`・`return.wav`を保存した。対象限定音路、接続1回、経過60.082秒・usage 54秒、`closed`、対象channel終話・所有PBX停止・予算記録、Dots UI終話、音声idleと元の既定入力・出力／物理入力mute解除を確認した。録音は聴取していない。
- 観測を分ける。通話中の公開AI packetは最大2747、入出力転送frameは2755/2729、overflow/staleは0だったが、packet/frameや有音値は発話・理解・聴取の証明ではない。終了時のAI packet 0は終了時点の値で、通話中の最大値を否定しない。Live文字にはcallerの挨拶と（会話内容非公開）等が断片的に残り、assistantの文字は確認できなかった。Rust stateは氏名・用件・折返し全て未取得、delegation/受付更新0。ASRは音声原本そのものではなく、情報を補完しない。
- 当時のmeterでは、peak 500以上の最後のchunk**読取時刻**が返答側で約0.010秒遅く、既存helperの無応答判定はこの値を比較するため、今回その判定では停止せず経過上限で終了した。[後の保存音声分析](#trial8-offline-analysis)で、この値はbuffered読取の時刻であり実際の有音終端の順序を示さないことが分かった。返答やechoのどちらなのかは未聴取で不明。無応答検出の限界として残し、原因を推測してcodec・voice・queue TTL等を変更しない。
- 終話後に台詞を誘導せず感想を尋ね、入力・送信・返信を実画像`trial8-feedback-draft-20261112.png`、`trial8-feedback-sent-20261112.png`、`trial8-feedback-response-20261112.png`で確認した。Dotsは自分の挨拶と「準備できてるよ」、相手側の短い「う」までしか記録上確認できず、用件相談は確認できないと述べ、聞き取り・間・話しやすさは評価不能とした。これはDotsの記憶・感想であり、音声聴取やRust結果の代用ではない。
- 公開終了状態は試行8/pending 0、費用`unreflected_unknown`・`allowed=false`、保存キーあり、音声idle。第8回後の公式費用・未反映額は不明で、古い[非公開]を新たな合計に使わず、次の有料試行前に公式照合する。自然な2〜3往復、氏名・用件・折返しの保持、訂正・割込・最終確認・受付完了と聴取は未達または未検証。未完を理由に反復課金はしない。

<a id="trial8-offline-analysis"></a>
### 第8回：保存済み二音路の非課金分析（2026-11-12）

- **聴取不能**：この分析者には実音声を直接聴く能力がなく、両WAVは再生・外部送信していない。よって発話内容、誰が話したか、聞き取り、実際の間・重なり・自然さを聴取したとは記録しない。以下の数値やASRを聴取の代わりにしない。独立Advisorの[提案の採否](consultation-and-decisions.md#trial8-offline-advisor)も別記する。
- **録音と基準**：原本は上記`continuation-001/`の`caller.wav`、`return.wav`と`result.json`のみ。callerは選択されたDots出力を受ける専用caller sinkのmonitor、returnはDotsの専用micに向かうreturn sinkのmonitorであり、いずれも相手の耳や内部受信を直接記録したものではない。WAVはいずれもPCM signed 16-bit little-endian、mono、8000 Hz、464000 sample＝58.000秒。開始時からの無音を削除・正規化・再標本化せず、WAV秒は各ファイル先頭を0とする。
- **時刻の限界**：両meterは順次起動されたが、保存結果に各WAVの最初のsampleの絶対時刻・共通clock・相互offsetはない。最初の32000 bytesは両方とも最初の観測時にはまだなく、UTC 05:34:05.025の観測時にはある。以後の保存観測でも多くが32000 bytes＝2秒単位で増え、helperの`first/last`はpeak閾値を超えたchunkをPythonが読み取ったmonotonic時刻である。したがって両者の最後の読取時刻差0.009518秒を、有音終端・伝播遅延・方向の差とは扱えない。sampleの先頭時刻、buffering、録音開始順、途中の変換やclockずれは未確定。公開ASRの`start_ms/end_ms`もWAVの秒・UTCへ対応付けられない。
- **音のある区間は発話区間ではない**：20 ms単位で絶対peakが500以上のframeを抽出し、間の非該当frameが最大0.20秒なら結合した。callerのグループはWAV秒で2.94–3.08、3.32–3.96、4.38–5.20、5.72–6.14、7.06–8.00、8.26–9.32、returnは3.98–8.14。閾値未満の音やグループ内の隙間は残るため、発話・無発話・重複の判定ではない。非ゼロsampleはcaller 2.447125–9.459125秒、return 3.997375–8.128625秒にのみ存在し、それぞれの終端から58秒までは**保存PCMが完全にゼロ**だった。これは録音点の観測であり、相手が黙ったこと、録音・経路が正常だったこと、実際の会話の終端を証明しない。
- **公開ASRとRustは別観測**：保存された15 fragmentは全てcallerで、連結すると（会話内容非公開）。時刻値は1000–5800 ms、assistant fragmentは0。最初のfragmentを含むsnapshotはUTC 05:34:08.772、15個全てを含む最初のsnapshotは05:34:13.237で、snapshotは発声時刻ではない。ASRの欠落や誤認識を排除できず、文章を補完しない。別の公開Rust stateは氏名・用件・折返しすべて（会話内容非公開）、各revision 0、delegation/Responses/受付提案の各観測数0。文字と音量frame、最大2747 packetは自然な往復や受付成功を証明しない。
- **限定的な波形比較と反復**：ファイル秒を仮に重ねた候補と同一ファイル内の候補から0.7秒のtemplateを選び、無音を残したまま表の探索範囲に収まる全sample offsetで平均除去Pearson相関の絶対値最大を求めた。target側の平均除去RMSが200未満のwindowは除外し、最大点は直接積和で照合した。範囲はデータ観察後に選んだ限定的なもの。相関の符号付き最大値は次の通り。lagは`target開始秒 − template開始秒`という**ファイル内座標差**であり、実際の音路遅延ではない。

  | templateとWAV秒 | targetの探索WAV秒 | 最大r | lag秒 |
  | --- | --- | ---: | ---: |
  | caller 4.4–5.1 | return 3.0–6.2 | 0.16136 | -0.824625 |
  | return 5.0–5.7 | caller 4.0–7.0 | 0.08920 | 1.001000 |
  | return 7.0–7.7 | caller 6.0–9.3 | 0.14457 | -0.893625 |
  | caller 8.5–9.2 | caller 2.4–6.5 | 0.15681 | -3.184125 |
  | return 5.0–5.7 | return 6.0–8.2 | 0.23739 | 1.823250 |

  上記二つの同一ファイル比較は限られた時間的反復候補であり、後半の完全ゼロとともに、保存PCM上の反復を調べたもの。何万offsetからの最大値は周期性・偶然でも生じ、しきい値や選択に依存する。これらの値から同一発話やechoの有無を決めない。圧縮、変調、再標本化、未知の時間ずれや重なりで相関が低くてもechoは否定できず、仮に高くても録音点の類似は発生箇所・因果・受話側の聴こえの証明ではない。全区間の全反復や低レベルの音を検出する検査でもない。
- **再現と保全**：Python標準ライブラリのみを使う`/home/user/_temp/DenwaMate/runs/trial8-analysis-20261112/analyze.py`と同じ場所の`analysis.json`に方法・数値を保存。`python3 -B _temp/DenwaMate/runs/trial8-analysis-20261112/analyze.py --check`は元3ファイルのSHA-256、形式、元データの非ゼロ範囲・ASR/Rust観測、相関最大点の直接計算と保存結果の再計算一致を検査する。原音と原結果は読取のみ、別音声fixture・PC全体音声・有料通話・キー/台帳読取は追加していない。
- **判断**：第8回runnerはelapsed-limit 60.082秒、usage 54秒、接続1回、closed・終話・PBX回収・予算記録と音声復旧を記録した。60秒という設定と観測60.082秒は別で、停止処理や計時基準をこの結果だけで特定せず、厳密な60.000秒以内を保証しない。第8回を含む公式費用は未照合・未反映不明。echo/分離と会話未達の原因を仮説で修正せず、その懸念が残る間は実回線を再開しない。費用照合だけでも音路の安全性は証明されない。

<a id="trial6-silence"></a>
## 第6回の無発話と有音境界（2026-11-12）

rootが通常画面から`2026-11-12T02:13:49.456Z`に一回だけ開始した。本人がDotsを手動開始し、専用mic入力と同じprocessの出力候補1件を本人が「Dotsだけ」と確認した後にrouteした。公開結果は`elapsed-limit`、60.084秒、累積usage 54秒、接続1回、`closed`、対象channel終話・所有PBX停止・予算記録はいずれも確認済み。本人によるとDotsは無発話で、AI出力packet・会話文字・functionは0、受付3項目も未取得。これは接続・停止・回収の観測であり、自然な双方向会話の成功ではない。

公開`/status`のexternal callerは認可前192、入力転送2719、出力転送2663 frame、両方向overflow/stale 0。Rustはcaptured 2719、AI転送2718、`greeting_done=true`、`output_expired_bytes=54400`。フレームは無音でも数えられる。`greeting_done`は最後の固定挨拶AudioSocket書込み完了で、相手への有音到達や聴取ではない。54400は挨拶中に到着した**別のpeer出力queue**の期限切れ累積であり、固定挨拶の欠落を示さない。AI packet 0との対応や期限切れ内容・有音も公開値からは復元できない。

終了後、本人がDotsを終了し、通常画面から音声を解除した。rootのOS観測では元の物理既定入力・出力、物理入力のmute false、専用source 0だった。今回の読取でも公開setupは`finished`、音声`idle`・adapter `stopped`、キーは保存状態のみ、費用`allowed=false`・`unreflected_unknown`。過去5回の公式CSV観測[非公開]は第6回より前であり、第6回の公式実費・合計・未反映額は未知。pending 0や54秒を請求確定・未反映0にせず、**有料の次試行は公式費用と包含を再照合するまで停止**する。保存キー本文、旧8765/8766、過去の記録に触れない。

### 素材と経路から言えること

- 現在の`fixtures/greeting.wav`はSHA-256 `088413610fab93e2ea3f8110ef2925d20c00e3bf07c5892144af172b783f164d`、eSpeak NG 1.52.0 `-v ja -s 245`とffmpeg 8.0.1で生成された「お電話ありがとうございます。」という既存試験素材。今回ファイルを再生成・変更せず測定するとPCM16LE mono/8000 Hz、34193 sample、4.274125秒、非ゼロ27720 sample、peak 26795（-1.748 dBFS）、全体RMS 3285.121（-19.978 dBFS）。素材全体がゼロという仮説は反証できる。現在のファイル値であり、第6回の転送波形の保存や聴取の証明ではない。
- `poc_server.py`はこのWAVをRustへ渡し、`src/main.rs`はPCM16 mono/8 kHzを検査する。認可と最初の入力frame後に、固定挨拶をpeer出力queueとは別に320-byte/20 ms AudioSocket frameで送る。無音frameも最初の入力条件を満たす。`LocalCaller`が受けた返答をqueueへ入れ、`external_pcm_bridge.py`は8 kHz・mono・s16leの`pacat`で専用return sinkへ渡す。return monitorがremap source＝専用micになり、Dots側へはそこから入る。反対方向はDots出力→専用caller sinkのmonitor→adapter→LocalCaller→Asterisk/Rust→Live入力。固定挨拶とLive生成音声は同一の発話経路ではない。
- 形式はsource上では対応し、素材自体の極端な無音・形式不正を支持しないが、Asterisk/PipeWire/Dots内部の実変換や音量低下は未観測。実試行中のreturn sink・monitor・mic・Dots streamのmute/volumeは保存されておらず、ゼロ音量・再生muteは支持も反証もできない。終了後に物理入力のmuteがfalseだったことは、通話中の専用経路のmute状態ではない。
- Liveは`session.start`送信と`session.started`受信後に入力を許可するが、初回自発発話を保証するコードではない。双方が最初の発話を待った可能性は残る一方、Dotsへの固定挨拶が有音で届いた証拠がないため相互待機と断定しない。根拠なくTTLを延ばしたり、未対応の`response.create`を加えたりしない。

### 次の一回のAPI非課金・専用経路診断手順（未実施）

以下は後続担当者用で、今回のunitでは再準備・PC変更・Dots発信・adapter/API起動を行っていない。既存の外部caller公開値はframe数だけで音量meterがなく、実機の第一有音境界を遡及できないため、既存素材を専用return sinkへ**直接一回**投入して、専用経路だけを非内容のpeakで調べる。これはLocalCallerやadapterを通る再生ではなく、それらの欠落を否定できない。既存の架空connector・公開caller回帰とは別で、固定素材の到達も自然会話の証明ではない。DenwaMateのLive/Responses接続や保存キーは使わない。Dotsサービス自体の料金は別途不明。

1. 後続担当者が通常の所有手順で専用経路を準備する場合、他通話への影響を明示し、本人に次の**一操作だけ**としてDotsの手動開始を依頼する。自動発信しない。通常画面で入力・出力のprocess/開始時刻とstream個体を照合し、本人がDotsだけで混在なしと確認した対象のみroute・手動確認する。対象が不明・物理入力を記憶・混在なら停止して所有資源を解除する。公開audio snapshotの現在の専用device名と所有journal・`pactl` metadataの`object.serial`/ownerを照合する。snapshot自体はserial/ownerを返さない。古い第6回の名前を再利用しない。
2. 開発担当者が`pactl`のmetadataで現在の専用caller/return sink、各monitor、micおよび選択したDots入出力streamのmute/volumeと対象routeを確認する。ゼロ・mute・同一性不明なら値と時刻を記録して停止し、勝手に解除・音量変更しない。物理micや全PC音声を開かない。以下の`P`は当該snapshotのcaller/return/micに共通する`dm_dots_`＋32桁hexのprefixだけに置き換える。設定・個体・混在を確認できなければ実行しない。
3. `/home/user`で下の一回だけを担当者が実行する。三つの指定sourceから最長15秒のPCMをメモリ内で数値化し、peak dBFS・相対PTSとffmpegの非内容統計・終了状態を記録する。`-inf`はその区間のゼロであり、meter未起動や空出力とは区別する。各`start_utc`と投入時刻を併記するが、PTSとbufferingのため厳密な同時刻・サンプル一致は主張しない。PCM、会話本文、キーをファイルに書かない。実機診断はこの文書作成時には未検証。

```bash
# 開発担当者のみ。Pを現行snapshotから取得した共通prefixに置換。
P='dm_dots_REPLACE_WITH_32_HEX'
[[ $P =~ ^dm_dots_[0-9a-f]{32}$ ]] || { echo 'prefix未確認'; exit 1; }
cd /home/user || exit 1
mkdir -p _temp/DenwaMate/runs/trial6-diagnosis || exit 1
D=$(mktemp -d _temp/DenwaMate/runs/trial6-diagnosis/meter.XXXXXXXX) || exit 1

meter() (
  echo "start_utc=$(date -u +%FT%TZ)"
  timeout --kill-after=2s 15s parec --record --device="$1" --rate=8000 --channels=1 \
    --format=s16le --raw --latency-msec=20 --process-time-msec=20 |
    ffmpeg -nostdin -hide_banner -nostats -f s16le -ar 8000 -ac 1 -i pipe:0 \
    -af 'astats=metadata=1:reset=1,ametadata=mode=print:key=lavfi.astats.Overall.Peak_level' \
    -f null -
  rc=("${PIPESTATUS[@]}")
  echo "parec_timeout=${rc[0]} ffmpeg=${rc[1]}"
  [[ ${rc[0]} == 124 && ${rc[1]} == 0 ]]
)
meter "${P}_return.monitor" >"$D/return.txt" 2>&1 & a=$!
meter "${P}_mic"            >"$D/mic.txt" 2>&1 & b=$!
meter "${P}_caller.monitor" >"$D/caller.txt" 2>&1 & c=$!
ready=0
for ((i=0; i<50; i++)); do
  if grep -q 'pts_time:' "$D/return.txt" && grep -q 'pts_time:' "$D/mic.txt" && \
     grep -q 'pts_time:' "$D/caller.txt"; then ready=1; break; fi
  sleep .1
done
if (( ready )); then
  (
    echo "injection_utc=$(date -u +%FT%TZ)" >&2
    python3 -B -c 'import hashlib,sys,wave; p="_dev/DenwaMate/fixtures/greeting.wav"; assert hashlib.sha256(open(p,"rb").read()).hexdigest()=="088413610fab93e2ea3f8110ef2925d20c00e3bf07c5892144af172b783f164d"; w=wave.open(p,"rb"); assert (w.getnchannels(),w.getsampwidth(),w.getframerate())==(1,2,8000); sys.stdout.buffer.write(w.readframes(w.getnframes())); w.close()' |
      timeout --kill-after=2s 8s pacat --playback --device="${P}_return" --rate=8000 \
        --channels=1 --format=s16le --raw --latency-msec=20 --process-time-msec=20
    rc=("${PIPESTATUS[@]}")
    echo "fixture=${rc[0]} pacat=${rc[1]}" >&2
    [[ ${rc[0]} == 0 && ${rc[1]} == 0 ]]
  ) 2>"$D/injection.txt"
  injected=$?
else
  echo 'meter未準備: 投入せず停止' >"$D/injection.txt"
  injected=1
fi
failed=$injected
for p in "$a" "$b" "$c"; do wait "$p" || failed=1; done
echo "診断ログ: $D; result=$failed"
exit "$failed"
```

4. 三meterにPTSとpeakがあり、各`parec_timeout=124 ffmpeg=0`、`fixture=0 pacat=0`であることを確かめる。途中終了・空出力・timeout以外の終了・投入失敗は**測定失敗**で、無音ではない。専用return monitorが有音なのにmicが同時期ゼロならremap/micまでを疑い、return自体がゼロなら投入stream・sink/mute/volumeを先に調べる。両方有音でもDotsが入力を受けた・理解した証明ではない。caller monitorが有音なら選択済み出力に音が出た可能性があるが、Dotsの応答や内容は数値だけでは特定できない。どちらもゼロなら、Dotsの内部受信・初回発話待ち・音量のどれかを断定しない。別streamや別音源が混ざっていれば診断無効。
5. 異常・echo・遅延蓄積・挨拶反復や識別喪失では停止する。三meterの終了を待ち、本人がDotsを終了後、通常の「準備を解除・試験を停止」で所有route・既定・muteを復旧し、元の状態と専用source回収を別々に照合する。途中中断でも各`timeout`は有限だが、meterが残っていれば消えるまで解除せず、回収未確認を成功にしない。非内容の診断ログのみを上記専用directoryに残し、実音声の再生・会話成功を記録しない。

### 専用経路の単回診断結果（2026-11-12）

上記の「未実施」は手順作成時点の状態であり、後に本人が同じDotsを手動開始し、rootがroute・手動確認した状態で一回実測した。`2026-11-12T02:54:06Z`直前、公開snapshot、所有journalとOS metadataを照合し、専用deviceのserial・所有module、PID 685867の実行体と開始値、出力serial 20605→専用caller、入力serial 20597←専用mic、既定入力、物理入力の一時mute、専用経路の混在なしを確認した。専用sink・monitor・Dots入出力・remapはmuteなし・音量100%、専用micはmuteなし・94%だった。設定は変更していない。

文書のBashから`P`と測定directoryの親だけを置換したscriptを一回実行し、`02:54:10Z`に既存挨拶をreturnへ直接投入した。終了は`result=0`、`fixture=0 pacat=0`。三meterは各234区間・PTS 0〜14.912秒、各`parec_timeout=124 ffmpeg=0`であり、測定失敗や未起動をゼロと扱っていない。return monitorの最大peakは-1.65961 dBFS、有音PTS 3.264〜7.360秒、micは-3.228487 dBFS、有音PTS 3.264〜7.360秒、caller monitorは-10.308734 dBFS、有音PTS 4.544〜10.112秒だった。PTSは各meterの相対時刻でありbufferingがあるため厳密な同時刻やsample一致は意味しない。終了後、`parec`・`pacat`・`ffmpeg`の残存は観測されず、専用経路上の利用者は元のDots入出力と内部remapのみだった。

これは専用return monitorとmicで有音、選択出力側のcaller monitorでも有音を観測したという非内容測定である。Dotsが受信・理解したこと、callerの音が返答であること、自然な会話、LocalCallerやadapterを通る本番経路の成功は証明しない。PCMや会話本文は保存せず、非内容ログは`_temp/DenwaMate/runs/trial6-diagnosis/dots-live-20261112/`に保持した。DenwaMateの有料API・adapterは開始せず、Dotsサービス自体の費用および第6回の公式費用は不明のまま。次の本人操作はDots通話の終了一つで、その後の通常解除と音声設定復旧の確認はrootが行う。

<a id="foolproof-ui"></a>
## 初めて使う人向けの操作導線（開発中）

[第22回の実画像相談D38](consultation-and-decisions.md#d38)に従い、最初の画面は現在状態と次の一操作を示す。「電話をつなぐ」「AIを設定する」「試す」「受付を始める」は目的別の入口であり、すべてが実行可能な製品機能ではない。電話・キー・マイクなしの「非課金で試す」を先頭に置き、電話未接続と常用受付未対応を明記する。受付中と単なる画面の待機を同一視しない。

目的の説明を開く操作、通信なしの設定確認、実API開始、非課金試験を分ける。入力不足には不足項目と詳細設定への入口を、有料開始停止には費用照合が必要で再入力だけでは解除できないことを示す。処理中は二重開始を禁止し、通常の終話と中断を別々に維持する。通話中は会話・用件・交代と停止を前面にし、技術情報・時系列は削除せず折り畳む。交代失敗時の旧AIの扱いと凍結の契約は変えない。

画像は `/home/user/_archive/DenwaMate/foolproof-ui-2026-11-11/` に保存する。`before-desktop.png` / `before-narrow.png` が相談した基準画像、`after-first-desktop.png` / `after-first-narrow.png` / `after-first-320.png` が初期操作後の実Firefox画像、`after-call-desktop.png` / `after-call-narrow.png` が公開runnerの架空会話・受付画面。rootが実画像を読み、初期390pxでは非課金開始が最初の1000px内に入る改善を比較する。画像は秘密のない私有fixtureから取得し、旧閲覧画面を置換しない。

独立点検後は、交代結果を技術情報へ隠さず主通話欄に表示し、準備失敗時のAI維持と交代後の媒体切断・AI非自動復帰を区別する。`after-handoff-failure-desktop.png` / `after-handoff-failure-narrow.png` と `after-human-disconnect-desktop.png` / `after-human-disconnect-narrow.png` は同じ公開操作で取得した架空データの実画像。公開回帰はDOMの文字だけでなく`checkVisibility()`と主状態・次の対処、切断後のAI非再開を確認する。実通話や聴取の証明ではない。

```sh
python3 -B _dev/DenwaMate/tools/check_foolproof_ui.py --capture-dir _archive/DenwaMate/foolproof-ui-2026-11-11
python3 _dev/DenwaMate/tools/check_incoming.py IncomingAcceptanceTests.test_ui_setup_public_runner_same_call
python3 _dev/DenwaMate/tools/check_documents.py
```

最初の局所チェックは公開目的リンクとWebDriverの実入力、入力不足、未知費用の有料停止、初期実幅1360/390/320、画面連打の単回開始、架空受付・訂正/辞退、交代準備失敗時のAI維持、準備後の交代、終話と起動失敗の対処を検査する。二つ目の正式公開入口にもこの初回操作検査を組み込み、従来の架空connector・会話・Rust受付・単回runner・交代/凍結/消去/終了/回収のassertionを保持する。同じ公開case内で撮影を有効にし、撮影だけのために別の模擬operationを反復しない。局所修正時は最初のコマンドを使い、最終統合候補では二つ目→文書の正式順で一巡する。実際の成功/失敗・時間・Reviewはhostの観測に従う。実Dots会話、実AIの理解、実機、聴取、実ユーザーの初見理解は別途未検証。

## 起動して触る

`/home/user`から、既存の閲覧用8765/8766を避けて空きを確認した別portで起動する。既存の私有Asterisk/Rust runtime、Python 3.14.4、既存`websockets` 15.0.1を使用する。システム設定は変更しない。

```sh
python3 _dev/DenwaMate/tools/poc_server.py --port 8767 --mock-transport websocket
```

例の8767が空いている場合のURLは <http://127.0.0.1:8767/> 。`websocket`がCLIの既定で、通話ごとの非課金mockへ実WebSocketをliteral loopbackで接続する。`--mock-transport memory`は従来の注入・回帰用のメモリ内transportであり、どちらもOpenAIに接続しない。`/status`と画面に区別を表示し、終話結果はその通話の選択を保持する。待機・終話時の「次回」は現在の起動設定を示す。サーバーは127.0.0.1のみ。WebAudioはlocalhost/HTTPS等の安全なコンテキストが必要で、LAN公開は想定しない。停止は起動端末のCtrl-C。ページ内の「試験停止」は自分の模擬通話を止め、サーバー自体は次の試験用に残す。操作中の停止も別制御接続で要求できる。

1. 「模擬着信を開始」で実AsteriskへローカルSIP INVITEを送る。入力取得と固定挨拶の送出を並行し、mockの`session.started`前に取得した入力は短く有界保持する。開始後は画面上で約4.3秒の挨拶送出完了を待たずに入力をLive mockへ送る。相手への到達と聴取は別であり、取得前の入力は保全できない。
2. 人側が未準備のまま「人相当へ模擬交代」を押すと失敗を明示し、元の模擬AI媒体を維持する。
3. 「架空の受付例を投入」「氏名の訂正を試す」で確認済み/訂正・確認待ち/辞退を試せる。音声認識・自然言語理解ではなく、別途投入する架空テキストイベントである。
4. 「合成音声を準備」でマイク許可なしにAudioWorkletを起動。「人相当へ模擬交代」で準備、キュー破棄応答、旧AIゲート停止、媒体切替を行い、双方向媒体とWorkletの再生処理の報告後に結果を出す。
5. 「ブラウザ音声解除」でAudioContextと音声WebSocketを閉じる。交代後の人側断は表示し、AIへ自動復帰しない。「終話」でBYE/200確認と媒体端点解放を行う。
6. 試験通話は120秒を超えると自動終話する。画面切断自体では通話を即時切断しないが、この上限は残る。受付イベントは最大60件のメモリ内表示で、DBへ保存しない。

「試験素材」を「日本語合成発話」にして同じ操作を行うと、架空の名乗り/用件/訂正/番号辞退、固定の模擬受付案内、人相当の挨拶の合成音声を流せる。受付文字は引き続き別ボタンで投入する。音声が認識された結果ではない。終話後はBYE200・終了理由・取得済みの架空受付状態と時系列を、次の試験開始までメモリ内で確認できる。「模擬交代：媒体切替PASS」は媒体の切替観測だけで、実ヘッドセットや聴取品質の合格ではない。画面の接続先はPython consoleで、Rust/Asteriskの稼働は別欄で示す。音量0はこのブラウザの出力が無音になる意味で、入力媒体の送信停止とは違う。

合成音声は着信前にも準備できる。着信前は現在の素材選択、通話中はその通話の素材に合わせる。準備後に素材を変更した場合は古い合成端点を解放するので、もう一度準備する。取得待ちの古いfixtureが届いても端点を復活させない。任意マイクを素材変更だけで自動取得・合成音声へ切替することはない。終話時はその通話の音声を解放するが、同じ終了状態の再通知では次の通話用に準備した音声を解放しない。

<a id="live-transcript-ui"></a>
## Live入口の会話文字と消去

Liveの単回incoming試験では開始後に設定が畳まれ、「通話の操作」の状態直下にAI区間の会話文字を表示する。発信者は認識途中の入力文字、AIは生成途中の発話文字で、右の受付イベントはRustの受付状態。文字は完結したturnではなく、セッション相対の近似時刻も再生時刻ではない。生成文字は相手への送出・聴取を証明しない。空白や同文の繰り返しは削らず、表示上は隣接する同じ話者の断片をまとめるが、各断片の到着順とAI区間識別は独立に保持する。

最大100断片のメモリ窓から、ゲート前に受信したAI区間だけを表示する。人側へ交代した後や停止後の遅着は件数で区別し、人間応対履歴にしない。交代後のAI自動復帰はない。終話後は同じ着信の文字を終了結果と一緒に読めるが、ページの再読込ではサーバー側の単回メモリを再表示するだけで、次の試験やサーバー再起動をまたぐ履歴DBではない。上限から押し出された断片は復元できない。

「会話文字を消去」は同一通話ID/接続世代を照合し、実行中のPython保持窓・受付監査とRustの発信者断片/受付証拠、終了後のFrozenConsole保持窓に作用する。現在の受付項目・重複防止IDと診断件数は残り、消去後に新しく受信する断片は表示される。保留中の受付提案は拒否し、新たな証拠が必要になる。ブラウザの更新や終話snapshot作成で消去した本文は復活しないが、既に別クライアントへ配信したコピーの回収、メモリ物理消去、外部事業者側の消去は保証しない。消去はローカル同一Originのtoken付き設定操作で、業務向け認証ではない。

非課金の実Firefox公開入口fixtureでは、架空の分割・空白・重複・交互話者、Rust状態との独立、交代/遅着、実行中と終話後の消去・再読込、次の試験との分離を確認する。画像は`/home/user/_archive/DenwaMate/transcript-ui-2026-11-11/public-live-fixture.png`。これは第3回の実内容ではなく、認識精度・自然さ・受付成功・人の聴取の証明でもない。[第17回の採否](consultation-and-decisions.md#d32)

任意の「マイクを準備」は本人の明示操作とブラウザ許可が必要。ヘッドホンと低音量から試す。マイクはローカル模擬発信者に流れ、クラウド・音声ファイル・文字起こしには渡さない。今回の自動試験ではマイクを使用していない。実ヘッドセットの可聴性・音質・エコー・遅延は未検証である。

## 実装した経路

```text
合成SIP/RTP発信者 (PCMU/8k)
        ⇅
実Asterisk 22.5.2（応答・AudioSocket）
        ⇅ PCM16 mono/8k, TCP AudioSocket
Rust bridge（固定挨拶・有界queue・媒体clock・準備ゲート・宛先切替）
        ⇅ PCM16 mono/8k, loopback UDP
OpenAILiveAdapter → 実WebSocket（literal loopback）→ 非課金Live契約mock server
またはブラウザ端点（Python console） ⇅ epoch付きPCM, WebSocket ⇅ WebAudio/AudioWorklet
```

従来のトーンは発信者530 Hz、模擬AI660 Hz、ブラウザ合成人側900 Hz。追加の発話シナリオはchecked-inのPCM16/8k固定合成音声を同じ経路へ流す。ブラウザの入力を8 kHzへ間引き、出力をAudioContextのsampleRateへ簡易保持で変換する実験実装で、品質用の高性能リサンプラーではない。入力は5フレーム、送出は8フレームを上限とし、永続録音はない。交代のepoch変更時にサーバーとWorklet双方の待機PCMを捨て、応答を待つ。音声は20 ms/160サンプル単位。

Rustは入力受信、peer出力受信、媒体送出を分離し、peer返信を待ってstate lockを保持しない。取得後は挨拶中から20msごとに入力を順序どおりpeerへ送り、`session.started`後はLiveへ並行送信する。準備前に取得した入力はpeerの最大25フレームqueueと送信担当が保持する最大1フレームに限定し、開始まで最大500ms待つ。短いRust scheduling queueも最大25フレーム（通常0.5秒）で、高水位、最古の滞留、最大待ち、overflowと交代・停止時破棄を`MEDIA`で区別する。peer側も高水位・最大待ち・overflow故障・gate破棄を別計数する。継続的な滞留は待ち時間として残し、高速再送で隠さない。溢れた新規frameや送信前の待ちが500msを超えた入力は計数して経路をfault/gateする。起動が失敗して通話を作れなかった場合も、破棄数・待ち時間・原因を公開時系列へ残す。遅延した`session.started`時には実Asterisk公開入口でも入力を保持してから順序どおり送ることを検査する。

固定挨拶中のAI出力は電話へ流さず、最大32,000 bytesと最古到着から300ms、通話世代の範囲で待機させる。期限切れはqueue全体を破棄し、同じqueueの新しめの断片も巻き込まれることがある。期限切れbytes、交代破棄bytes、上限超過のdatagram片数は別々に計上する。取得前の宛先未確定音声も破棄bytesを計数する。挨拶後の短い残片は60ms待って無音を補い送出する。ローカル破棄はモデルの文脈からの削除ではない。会話修復用の公式`session.instructions.append`境界を用意するが、受理ackは発話・再生・再開許可ではない。primary WSに音声完了、turn ID、cancel、output音声時刻を創作しない。出力劣化時の会話品質は未検証。挨拶送出状態は最後のAudioSocket書込み完了であり、相手RTP到達・聴取と分ける。

追加の境界診断では、6,400-byte PCMを単一UDPで渡すと旧4,096-byte受信bufferにより2,304 bytesが無通知で消える問題を発見した。Rustはlegal UDP全体を受けてから明示queue上限を適用し、Live deltaはPython側で最大4,096-byteの偶数PCM datagramへ順序を保って分割するよう修正した。大きいdeltaの全送信中ずっとroute lockを保持しない。Rustで6,400 bytesが媒体frameへ完全に戻ることと、UDP最大サイズを超える70,400-byte Live PCMが分割・完全送出されることを回帰検査する。queueに収まりきらない場合の破棄方針は変更せず計上する。巨大deltaの通話品質を合格にした意味ではない。

独立点検では、宛先取得前に80-sampleの早着deltaを捨てると、そのframe位相が残り、取得後の6,400-byte出力まで無通知で全量破棄される境界も再現した。過去の破棄音声の位相を送出条件から除き、宛先取得後のdeltaはRustの再分割queueへ渡す。既存のpacket化検査で修正前の0/6,400 bytesを確認し、修正後は早着分を再生せず6,400/70,400 bytesをそれぞれ順序どおり完全送出し、gate後は送出しないことを検査する。これはローカルLive契約mockの境界試験で、実API・実通話の証明ではない。

成功表示は操作受付ではなく媒体パケットとWorklet処理の報告に依存する。入力キューから届いた無音PCMも有効な媒体として数えるが、入力欠落を補う無音は数えない。ただしブラウザ報告は人間が聞いた証拠ではなく、任意クライアントに対する本番用認証・証明でもない。実AIの停止・課金終了も未検証。準備後に切替や媒体確認が失敗した場合は旧AI停止を維持して失敗表示し、勝手にAIへ復帰しない。

操作の応答待ち中も別のHTTP状態照会で起動中などの状態を更新し、起動処理中の「試験停止」を利用できる。開始要求がサーバーへ届く前に停止要求だけが先行しないよう、停止の有効化は実際の通話状態を基準にする。今回の画像再取得時には状態再通知で音声解除表示が消える経路を検出し、解除済み表示を保持するよう修正した。

RustはEXPECT_BYE意図がないEOF/AudioSocket終了を異常として返す。制御側はその意図とSIP BYE/200を組み合わせ、正常終話、試験停止、媒体障害、終了未確認を分ける。AsteriskのBYE時のAudioSocket警告・dialplan非zeroログは残るが、それ単独を正常とも障害とも断定しない。

## 検証レシピと観測

```sh
python3 _dev/DenwaMate/tools/check_documents.py
python3 _dev/DenwaMate/tools/check_poc.py
python3 _dev/DenwaMate/tools/check_voice_contract.py
python3 _dev/DenwaMate/tools/check_console.py
python3 _dev/DenwaMate/tools/check_browser.py
```

- `check_poc.py`：統合検査入口。Rust単体試験、実Asteriskの直接模擬着信と、架空ローカルregistrarの登録・認証・再登録後の着信/媒体/交代/BYEに加え、下記の契約/操作/ブラウザ/診断意味の検査を順に呼び、どれかが失敗すると非zeroで終了する。今回の登録正式レシピは文書検査と、captureを無効化した対象incoming Firefoxケースの組である。下記の個別診断はその正式結果と区別する。
- `check_voice_contract.py`：現行GPT-Liveの開始順序、PCMU/8k、入力/出力ゲート、断片・時刻・空白、累積利用量、終了未確認（タイムアウトと最終通知前のWebSocket切断）、旧Realtimeイベント拒否、実ローカルWebSocket契約。OpenAIに接続しない。
- `check_console.py`：公開操作WebSocketと実Asterisk/実ローカルLive mock WSを一貫させ、挨拶中の3種類の先行入力markerを各20フレーム照合し、順序・個々の間隔・RTP送信→WS到達・取得→初回WS入力・初回AI RTP・queue滞留/破棄を測る。挨拶の複数anchorの重複、逆方向混入、入力停止後の独立出力、前通話の遅着分離、準備失敗時の模擬AI継続、遅着文字/利用量/終了、交代と停止の競合、正常BYE・Rust喪失・mock障害の区別も検査する。RTP→WSは発信側を起点とする別の指標であり、取得→WSと混同しない。ブラウザ相当の合成プロトコル端点で、人の聴取やAudioWorkletの証明ではない。
- 同入口の実Live mock WebSocket検査：早着80 sample・6,400/70,400-byte PCMの完全送出、gate後の同じWS上の音声破棄/AI区間テキスト/累積usage/closed、前通話由来の遅着媒体と次通話の分離、正常close・最終通知前切断・不正イベント・起動拒否とUDP起動失敗の回収、公開通話中の切断fault、実TCP背圧中のgate/peer stop、有界queue超過の計上とfaultを検査する。既存のメモリtransportによる前通話遅着・交代/停止競合も残す。
- `check_browser.py`：既存Firefox 154.0/geckodriver 0.37.1を私有の一時プロファイルで起動し、実DOMのクリック、実AudioWorkletの入出力、WebSocket・Rust・Asterisk・SIP/RTPまで900 Hzが通ることを検査する。準備失敗、訂正/辞退、音声断時にAIへ戻らないこと、終話/試験停止、AudioContext解放も検査。BiDiで実CSS viewportを390px/320pxへ設定し`innerWidth`一致・横あふれ・主要操作領域を確認する。外側window幅だけで狭幅合格にしない。
- 同じブラウザ内の`check_speech_scenario.py`：着信前の発話準備、準備済み素材の変更とトーンへの復帰、終話後の次通話用準備を検査する。公開UIから日本語発話の一貫シナリオを動かし、挨拶/受付固定発話のSIP側到達、発信者発話のWorkletでのgain前再生処理、ブラウザ発話のSIP側到達を5個の非無音/別時点の波形anchorで照合する。二重交代拒否、終話後の結果/時系列/音声解除も検査。マイク許可は回避せず合成モードをクリックし、音量0で出力peakが0であることも確認する。人が聞いた証拠ではない。
- `check_readiness.py`：検出可能な前提を機器互換性・通話・許可へ読み替えないことだけを検査する。[実機前診断と試験準備](hardware-trials.md)

最初のブラウザ診断はexit0、9.112秒、入力22/出力16/Worklet再生14フレーム、epochリセット2回だった。その後、挨拶中の試験停止を追加した診断で、AudioSocket未接続のRust待機が解放されず失敗した。accept待機もSTOPに応答するよう修正し、同じ公開UIチェックを再実行してexit0、10.056秒、入力20/出力15/Worklet再生14、epochリセット2回を観測した。この値は合成診断の観測で、SLAや実機合格ではない。正式チェック結果はhostが現候補へ結合する記録を基準とし、この文書の診断記述で代用しない。

画像は実Firefoxのviewport capture。再取得するには正式検証前に`python3 _dev/DenwaMate/tools/check_browser.py --capture`。通常の正式レシピでは画像を書き換えない。

![desktopの実PoC画面](images/poc-desktop.png)

![狭幅viewportの実PoC画面](images/poc-narrow.png)

![320pxの実PoC画面](images/poc-320.png)

![日本語発話シナリオの終了結果](images/poc-speech-ended.png)

旧画像2枚の指定ChatGPT相談は親で完了し、[D19](consultation-and-decisions.md#d19)・[D20](consultation-and-decisions.md#d20)・[D21](consultation-and-decisions.md#d21)に採否と原画像SHAを区別して記録した。上の画像はD21後の実Firefox captureで著者も直接検討した。最初の画像では交代時のqueue破棄が「上限」と誤表示されていたため、期限切れ・上限・交代/停止を区別して修正し再取得した。新しい実装を旧画像だけでChatGPTが再評価したとは言わず、最終製品UIの承認や実機合格とも区別する。

## 日本語合成発話fixtureと観測の範囲

`fixtures/speech/manifest.json`に本文・かな読み・eSpeak NG 1.52.0 / ffmpeg 8.0.1、PCM形式、長さ、SHA-256を保存する。caller 3.94秒、prompt 2.70秒、operator 2.60秒の架空発話で、製品音声の採用や聴取品質の証明ではない。再生成は既存ローカルTTSがある場合だけ`python3 _dev/DenwaMate/tools/make_speech_fixtures.py`。通常の試験はchecked-in fixtureを読み、再生成しない。中間物は私有runs内で消去する。

発話シナリオを追加したブラウザ診断はexit0、22.279秒。prompt→SIPとbrowser→SIPの波形anchor相関は約0.9999、caller→Workletのgain前source featuresは0.9997以上、gain後の出力peakは音量0で0だった。これは波形の到達・形式変換・再生処理の観測で、テキストの認識・意味理解・聞き取りやすさの証明ではない。特徴量は固定合成発話モードだけ、最大600フレームのメモリ内診断で、マイクモードでは作成しない。ユーザーの生音声を保存/文字起こしする機能は追加していない。

一貫試験では、前の起動停止試験で要求された中断がエラー表示として残る問題も見つけ、要求された停止は障害でなく制御の終了結果として扱うよう修正した。追加した発話fixtureの準備がreceipt不整合/読み取り失敗になる場合も、起動中のままにせず障害状態へ戻し、一時workspaceを回収する検査を追加した。実WebSocketの最終通知前切断は既存fallbackで終了未確認を保持できることを追加契約試験で確認し、既存実装を不必要に変えていない。

## GPT-Live交換境界

公式資料を2026-11-10に取得し、2026-11-11のtransport準備時にLive部分を再照合：

- <https://developers.openai.com/api/docs/guides/voice-websockets?api=live>
- <https://developers.openai.com/api/docs/guides/live-conversations>
- <https://developers.openai.com/api/reference/resources/live> のConnect（固定WSS URL、Bearer Auth）。同ガイドに併載されるRealtimeのquery modelや`session.created`は採用しない。

`voice_ai.py`は`MockVoiceAI`と`OpenAILiveAdapter`にstart/append_audio/receive/stop_audio/closeの境界を用意する。既定の通話では実WebSocketの非課金loopback serverが同じLive契約mockを所有し、独立時計で分割・結合・遅延した出力deltaを生成する。Live wireでは`session.start`→`session.started`後に`session.input_audio.append`、返りは`session.output_audio.delta`を扱い、旧Realtimeの`session.created`等と混同しない。PCMU/8kをstartupで指定し、ローカルPCM16/8kとG.711変換する。文字断片の空白・start_ms/end_ms・元AI区間を保持し、有人区間の文字へ読み替えない。`usage.seconds`は累積snapshotとして保持し加算しない。ローカル音声停止と`session.close`→`session.closed`の最終化を分ける。

入力送信は25個の有界queueと専用senderへ渡し、state/route lockの中でWebSocketの同期sendを待たない。入力queue超過は件数を増やしてfault/gateする。mock出力queue超過も計上し、実WS側は接続を中止してfaultにする。`websockets.sync`の通常sendは`sendall`に書込み期限を設けないため、このローカル経路では専用writerと0.5秒の期限を設け、期限超過・停止時の詰まりはsocket shutdownで中止する。gateは待機入力を捨て直ちに旧出力を閉じ、終了処理はsender/receiverの停止後に別threadで行う。正常なWebSocket close自体を`session.closed`とみなさず、最終通知がなければ`finalization-unconfirmed`。各通話のmock server、接続、producer、sender、receiver、finalizerを終了時や起動失敗時に回収する。これは局所PoCの背圧対策で、実APIの品質・本番可用性の証明ではない。

今回の診断では、修正前に送信を保留するとgateが250ms以内に完了しない状態を再現した。また実WS上の必須値欠落イベントでreceiverだけが例外終了し、routeがactiveのままになる不整合を確認し、fault/gateするよう修正した。修正後の実WebSocket背圧診断ではgate 0.001秒、peer stop 0.701秒で戻り、未通知の終了成功を主張しなかった。実Firefox発話シナリオの画像再取得診断は23.228秒、挨拶相関0.9999、prompt側5 anchorは0.9739以上、Worklet側0.9997以上、browser側0.9999だった。固定合成波形とローカル条件の観測であり、SLA・認識・聴取品質ではない。画面画像は正式検査前に再取得・直接点検し、最終画面の媒体表示と終話結果の区別を確認した。D20の交換可能transport方針を具体化したもので新方式相談は行っていない。

### 実API transportのコード準備 — 今回は接続しない

D20のP4で許可されたコード準備として`OpenAILiveAdapter.connect_authorized()`を追加した。既定の`allow_network=False`ではsocketを開く前に拒否し、キーは明示引数だけを受ける。環境変数・設定ファイル・ブラウザ・CLIからキーを探索しない。`connect_local()`は引き続きliteral loopbackの非課金mock URL以外を拒否する。実API用の接続先は`wss://api.openai.com/v1/live/sessions`に固定し、queryへmodelやキーを入れず、Bearer header・標準TLS証明書/hostname検証・proxy無効・接続期限5秒で組み立てる。再接続・retryはしない。ライブラリのhandshake DEBUGログと生の接続例外へキーを出さない最小処理を行うが、本格的な秘密管理・運用監査を済ませた意味ではない。

この関数は接続transportを用意するだけで、`session.start`を勝手に送らない。既存の有界writerを`live_transport.py`へ共通化し、local WS側も同じクラスを使う。`start()`後も`session.started`まで音声入力を許可せず、PCMU/8k・`store:false`・client delegation・音声gate・usage累積・`session.closed`待ちの既存契約を保つ。mockの既定model/voiceは変えず、試験runnerは本人の明示値を渡す。製品voiceの採用や固定挨拶の方針は変えていない。`store:false`はクラウド側の全データ非保持を保証しない。

**今回は実APIへ一度も接続していない。** 組立検査はconnectorをfakeへ置き換え、架空キーでURL/header/TLS設定・既定拒否・開始順序・最終化・キーを含まない例外・retryなしを検査する。actual TLS handshake、認証成功、モデルの日本語応答、費用は未検証。local WSの実媒体試験とfake connectorの組立試験は別の証拠である。

当時のConsole/WebUIは非課金mockのみだった。後続の本人訂正と第12回相談により、同じlocal画面に[明示単回設定](#api-setup)を追加した。programmaticなbooleanだけは本人の許可を得た証拠ではない。コード準備をもって実行許可済み・予算内保証・本番dialer完成とはしない。実AIによる日本語受付・自然会話・復唱・実AI交代は未達のまま保持する。

### 明示条件による単回Live試験の準備

`python3 _dev/DenwaMate/tools/live_trial.py`は既定dry-runでsocketを開かない。別途本人が許可する場合だけ`--live`、本人指定`--model`・`--voice`・`--max-elapsed`・`--max-usage-seconds`・`--budget-condition`と、`--key-stdin`または本人所有の0600相当の`--key-file`をすべて明示する。キーをargvへ値として載せず、環境変数やファイルの自動探索も行わない。入力はchecked-in架空caller合成音声だけで、録音・発信・マイク取得や自動再試行/再接続はない。最大経過時間内に媒体送信を止める余裕を取り、期限にはsocketを中止するwatchdogを設ける。終了処理自体は期限を超え得るため実経過時間も返す。usageは累積通知を受けた時点で止めるため通知遅延や超過があり得る。結果は音声bytes数と累積usage、停止理由、`session.closed`確認/未確認を分ける。時間/usage停止は金額上限保証ではなく、指定予算条件を機械的に課金上限として強制する機能もない。試験前に本人が現在の価格・条件を確認する必要がある。

当時のrunner全体はfake connectorと実loopback WSでのみ検査し、条件欠落・不正な権限のkey fileは接続前に拒否、時間/usageによる停止、`session.close`と最終通知の有無を区別した。**この非課金検査では実API接続0回、課金0回**。後述の本人許可済み接続要求一回とは別の記録である。実API認証、モデル/voiceの有効性、認識・会話品質、実費は未検証。fixtureモードは送受信の契約試験で、音声bytes数だけを双方向媒体の証拠にしない。WebUIの既定はmockで、後続の設定パネルは明示許可が必要。

指定key fileが通常ファイルでない場合も、読み取り前に拒否する。FIFOでは旧実装がファイル種別の検査前のopenで待ち続けることを再現し、非blockingで開いてから種別・所有者・権限を検査するよう修正した。無送信のFIFO fixtureを使う回帰で、接続なし・writer待ちなしの拒否を確認する。通常の保護key fileと明示stdinの動作は変えない。

### 単回runnerから実Asterisk/Rustの合成通話を試す

`live_trial.py --media sip`は、同じrunnerの接続前検査を通った後だけ、既存の媒体engineを使う別のCLIモードである。既定の`--media fixture`は従来どおりファイル入力と出力bytes観測。次のdry-runは両モードともキーを読まず、外部socket・ローカルSIP・Asterisk/Rustの起動も行わない。

```sh
python3 _dev/DenwaMate/tools/live_trial.py --media sip
```

将来本人が許可する実行では、前節の`--live`と全必須条件に加え`--media sip`を明示する。電話側はchecked-inの架空caller音声を送る**loopback SIPだけ**で、HGW・携帯・実番号・実マイクを使用する設定はない。model/voiceは本人の明示値を同じadapterの`session.start`へ渡す。接続前のローカル準備が時間枠を使い切った場合は、Liveを接続しない。run/終了処理の実経過時間も結果へ残す。

```text
合成caller → loopback SIP/RTP → 実Asterisk ⇄ Rust AudioSocket
                                                ⇅ bounded PCM/UDP
                           LiveMediaPeer ⇄ OpenAILiveAdapter ⇄ 接続先
                                         （今回の検査は実local WSのみ）
```

`LiveMediaPeer`は以前の`MockPeer`の有界queue・並行入力・可変長出力・gateと非同期最終化を共有するtransport非依存の名前である。旧`MockPeer`名は既存mock注入試験の互換aliasとして残す。CLI専用`TrialConsole`は同じ通話起動・準備・切替・BYE・回収を再利用し、`run_server`では拒否される。後続のUI設定はこのSIP engineではなくincomingの単回runnerに接続する。汎用transportにmock固有の`dropped`属性がなければ、破棄数は未観測として扱い、架空の0を作らない。

任意の`--handoff-after`は、指定秒数を過ぎかつ固定挨拶の送出後に人相当への交代を一度要求する。`--synthetic-human`を明示した場合だけ、900Hz信号を送受信する合成人相当の端点を準備する。これはAudioWorklet・ヘッドセット・人の聴取ではない。未準備なら元AI経路を維持し、準備後の確定境界では旧AI入力/出力を止め人相当媒体へ切り替える。CLI結果の`processed_not_played`は合成PCMの処理件数であり可聴再生の証明ではない。有人区間の録音・文字起こしは追加しない。

最大時間、累積usage到達、Ctrl-C/SIGTERM、中断、起動失敗でも、接続は一度だけで自動再試行しない。停止時は旧Live媒体を先にgateし、SIP BYE・Asterisk/Rust・合成人相当端点を回収する。Live session最終化とSIP BYE確認は結果で分け、`session.closed`なしは未確認。正常終了コードは試験の停止/回収の結果で、認識・会話品質の合格ではない。停止契機の`reason`とは別に`call_end_reason`が`end-unconfirmed`または`media-fault`なら、Live側が最終化済みでもCLIは失敗を返す。独立点検でSIP BYE失敗がexit 0になる状態を再現し、同じ公開入口の回帰試験で修正前の失敗と修正後の成功、端点・process/thread回収を確認する。`connector_kind`は実行要求と注入試験を区別し、`real_ai_quality`は未評価のまま。出力波形や文字断片・キーをCLI結果へ保存しない。

`check_trial_media.py`は`live_trial.main`の同じ公開実行経路へlocal WS connectorと架空キーを注入する。実Asterisk/Rust/SIPの両方向の合成日本語波形、挨拶中の等速入力、旧AI遮断後の人相当媒体、未準備時のAI維持、時間/usage停止、起動拒否/中断、最終通知欠落を検査し、`check_poc.py`が失敗を伝播する。局所診断ではcaller→WS/AI→RTPの5anchor相関が各約0.9999、入力間隔19.23〜22.66msだった。実APIや人の聴取の観測ではない。試験側で停止後にもactiveを要求してしまうassertを修正し、操作中と回収中を区別した。ローカルcompile失敗時も、接続前に作った人側端点を解放する。

### 合成caller生成から分離した受入入口

単回runnerの後続として、合成SIP caller生成/BYEから分離した[実AMI/AudioSocket着信入口](hardware-trials.md#incoming)を追加した。`incoming_trial.py`単体はmock限定で、既存`live_trial.py --media incoming`は従来の全Live明示条件と単回/時間/usage/最終化境界を保って同じ受入処理を使う。同一着信への[非課金ブラウザ接続と受付更新](#incoming-reception)に加え、[Live runnerからの専用ブラウザ接続](#incoming-live-browser)も追加した。実Mobile/実APIを検査した意味ではなく、通常mock hostの境界は保持する。

PJSIP入口の明示profileは登録先・client URI・SIP/RTP待受/照合先を指定でき、旧profileはloopbackのまま。実行を選ぶと指定先へ登録するため、実HGW対象・設定・操作許可なしに実行しない。検査は異なるloopbackアドレスのローカルfixtureのみで、実HGW互換や実AI・Windows・HFP・人の聴取の証明ではない。[入力と未実装の境界](hardware-trials.md#incoming)

<a id="incoming-reception"></a>
### 同じ着信の受付更新とブラウザ交代

`incoming_trial.py --accept --technology Local --browser-port 8765`は明示した127.0.0.1上に単回incoming専用画面を開く。PJSIPも同じ入口であり、別の合成通話は起こさない。callerは別途必要で、来なければtimeout。従来の`run_server`は非mock engineを引き続き直接拒否し、この専用hostも注入Live connectorを拒否する。専用hostでは後述の設定パネルからLiveを開始できない。ブラウザ側は合成音声のほか任意の明示マイク操作を残すが、今回のFirefox検査はマイクなし・音量0である。

`OpenAILiveAdapter`のResponses modeは外側の`delegation_id`と、内側の`response.output_item.done`に含まれる完成`function_call`だけを扱う。`propose_reception_update`のfield/operation/value/revision/evidenceを検査し、実際に保持された一意なcaller断片の文字範囲と照合してRustへ渡す。Rustは通話ID・接続世代・AI区間・delegation/tool IDと根拠・revisionを関連付け、同じ呼出を再適用しない。変更の正は従来の`Field`で、Python/UIはRust snapshotを表示する。候補・訂正は確認待ち、訂正はrevisionを進め、確認は現在候補と狭い肯定表現のcaller断片が必要。辞退後もcaller自発申告は可能。曖昧、根拠不一致、古revision、未知function、不正argsを確認成功にしない。この定型照合は誤認識や日本語の意味を証明するものではなく、有効な表現を保守的に未確認とする場合がある。

Rustは各項目の最後に採用したcaller断片の到着sequenceも保持し、同じ項目の次の変更にはそれより新しい根拠を必要とする。現在revisionを付け直しても、辞退前の番号や訂正前の確認は再利用できない。新しい自発申告・確認は受け付け、一つの断片で別の項目を更新することは妨げない。これはローカル到着順の境界であり、発話時刻や意味の正しさを保証しない。

判定時の関連ID・文字範囲・Rustの結果は同じAI区間のメモリ内`reception_audit`にも写す。提案結果を返すときに読んだ実Rust snapshotを保持し、status参照・終了処理と直列化する。画面を開かないCLIでも、Rust異常終了前に返却した受付結果は未取得へ戻さない。遠端終話でRustが先に正常終了した場合は、そのプロセスが出した終端snapshotを優先する。異常強制終了時には未観測の最終変更までは取得できないことがあり、DBや完全な監査記録の保証ではない。

結果は対応`call_id`の`response.item.create`で返し、同じresponseの完成後に`response.create`でbackendを続ける。これは音声のcancel・turn確定・再生完了ではない。別delegationは分けて扱い、同一delegationでresponseが重なって所属を一意にできない場合はそのdelegationを隔離して更新・続行しない。args deltaや空の`response.completed.output`から完成呼出を作らず、交代確定/終話ではRust受付を凍結する。遅着は旧AI診断へ残し、Live usage/closeと別にbackend usageを記録する。

mockのbackend名はローカルfixtureの識別子で実モデルではない。将来の実試験でResponsesを使う場合は`live_trial.py --media incoming`の既存全条件に加えて、本人が選ぶ`--backend-model`と明示`--allow-backend-charges`が必要。backendはvoiceとは別の利用量・課金になり得る。本人の値・予算・追加課金許可を作らず、既定dry-run・再接続なし・金額保証なしを維持する。これらを指定しない従来のclient/speech-onlyでは構造化受付は未接続と結果に表示する。

`check_incoming.py`はLocal/PJSIPそれぞれで、実WS mockから完成functionを送り、空outputだけでは更新されないこと、候補/訂正/確認/辞退、重複と根拠欠落、受付表示、同じcall IDでの実Firefox双方向波形、gate後の旧function、終話結果と回収を確認する。これは固定された架空台本の検査であり実AIの自然な受付・実機・人の聴取を証明しない。[第7回相談と採否](consultation-and-decisions.md#d23)

同差分の独立点検で、古い根拠へ現在revisionを付けると辞退・訂正後の確認を上書きできる点と、status未参照のCLIでRust異常終了時に返却済み受付が失われる点を特定した。既存Rust検査と同じ公開incoming入口の実Local/loopback WS回帰で、修正前の失敗と修正後の成功を確認した。旧根拠は拒否、新しい申告・確認は適用し、異常終了は引き続きexit 1とする。AMIの観測順により`media-fault`または`end-unconfirmed`となり得るが、受付結果の保持を正常終話の証明にはしない。実API・実機・聴取の未達、既存画面とD23の採用方式は変更していない。

受付引用は受信したcaller原文の最大100断片を連結した検索viewで照合し、項目ごとのRust根拠境界より後の一意な候補だけを複数sequence/文字offsetでRustへ渡す。別話者によるsequenceの隙間は跨がず、Rustでも断片・範囲・原文・revisionを検査する。確認と辞退は単なるdelta境界を発話終端と扱わず、項目の直前根拠または話者境界からの連続範囲を保守的に検査する。現在の候補明示を含まない「はい」は確認しない。提案先着・未到着根拠は最大16件、各1秒まで保留し、後続文字・音声の受信を止めない。期限・revision変更・交代時は未適用で結果を返し、全保留結果の前に`response.create`を送らない。受信順は意味理解や相手が聞いたことの証拠ではない。[第8回相談・旧画像と採否](consultation-and-decisions.md#d24)

![同じLocal着信の受付と合成音声交代を示す実Firefox画面](images/poc-incoming.png)

この画像は`DENWAMATE_CAPTURE_INCOMING=1 python3 -B _dev/DenwaMate/tools/check_incoming.py IncomingAcceptanceTests.test_incoming_responses_and_firefox_worklet_share_local_and_pjsip_call`で正式検証前に取得する。音量0、合成Worklet、Rustの受付状態を表示した実画面であり、指定ChatGPTにこの新画像を送ったとは主張しない。

<a id="incoming-live-browser"></a>
### 明示Live incoming入口と同じブラウザ人側の接続

`live_trial.py --media incoming`は、本人の全Live条件を検査した後だけ、明示`--incoming-browser-port`を同じ単回受入へ渡す。既定dry-runではブラウザ/PBX/socketを起動せずキー/profileを読まない。キー・モデル・backend・課金許可・API開始設定はbackendだけに置き、ブラウザは127.0.0.1専用hostで準備・交代・対象終話を扱う。別通話の起動はできない。

上記はCLIから開始済みの専用hostの説明である。後続の[ローカル設定パネル](#api-setup)では本人がブラウザに直接キーを入力し、一時的にbackendへ渡す。

AI adapterと人側`BrowserPeer`のfactoryを分離し、`run_authorized`から共通runnerへ渡す。通常の`run_server`とmock incoming hostは非mock engine/注入Live connectorを引き続き拒否する。専用hostの操作と音声接続は内部call ID・接続世代・ownerを照合する。正常AIでの準備失敗は元AIを維持し、交代確定後は旧AIへ自動復帰しない。旧AIのgate/非同期最終化と実AudioWorklet人側媒体を分ける。本格的な認証・プライバシー設計の完了ではない。

画面は「Live入口・ローカル試験connector（非課金）」と「Live入口・実API接続要求（課金あり得る）」を区別。Localはローカル模擬着信のまま、交代媒体観測・`session.closed`と聴取未確認も別記する。第10回画像相談に従い、Live入口で人側modeが`speech`/`synthetic`の間だけ、大きな状態と進捗段階を「人側応対（模擬音声）」と補足。`microphone`は「人側応対」、通常mockは「模擬人間応対」のまま。このラベル補正自体は通話状態を変えない。後述の設定パネルは明示した単回の許可を別に受ける。

公開`live_trial.main`へ架空キー/local WS connectorを注入し、同じ実Local着信の受付更新→準備失敗時のAI維持→実Firefox/AudioWorklet合成発話準備→交代→対象終話→結果保持を検査する。別call/旧世代/旧owner/ブラウザのstartは拒否し、無関係なLocal channelは終話要求後も保持。`SyntheticHuman`への置換ではないが、音量0・マイク未使用の合成波形検査であり、実AI理解・API認証・聴取の証明ではない。

![Live公開入口をlocal connectorで検査した同一着信のブラウザ交代](images/poc-incoming-live-local.png)

取得recipe：`DENWAMATE_CAPTURE_INCOMING_LIVE=1 python3 -B _dev/DenwaMate/tools/check_incoming.py IncomingAcceptanceTests.test_live_public_incoming_local_ws_and_firefox_worklet_share_one_call`。元画像の初回局所検査は13.404秒で成功し、直接点検後にrootが第10回として実添付・送信し回答完了を観測した。再取得前の元bytesは`/home/user/_archive/DenwaMate/ux-consulted-2026-11-11/poc-incoming-live-local-d26.png`へ保管、SHA-256 `ac676876a592c86d7ca4ae82af12c5c28616f13340067b4f73f5a79027d9cbb9`と照合。現在の画像は上記の1ラベル補正後であり、指定ChatGPTへ追加送信・再評価していない。[第9回技術・第10回画像相談の採否D26](consultation-and-decisions.md#d26)

表示補正の検査は同じLive公開入口/Firefoxケースと既存mock Local・PJSIPケースを使い、動作assertionは保持する。Liveケース内のmode別表示点検はrendererに渡す値の分岐だけで、実マイクを取得しない。通話状態機械・AI transport・交代・module配置は無変更のため、直近の正式統合338.185秒/独立コードReview PASSはその通話処理の証拠として再利用し、今回の表示変更は文書/影響ブラウザケースで別に検査する。一般利用者の誤読低減や聴取・自然受付の効果は未検証。

第11回相談では、過去一回の波形待ち中の`console.call=None`だけを限定診断する。現在は後続成功があるが原因未解決であり、正常終話の参照解除と通話中の意図しない終了を同一視しない。既存Live公開ケースの試験側で段階・finish要求理由・call同一性・AMI/endpoint・AI状態と所有processの終了状態をnative出力へ残し、runtime/待ち時間/assertionは変えない。新旧画像は不変入力として両capture変数=0で検査し、同じ画像相談や成功件数の増量はしない。[第11回の採否と限界D26](consultation-and-decisions.md#d26)、[実環境に必要な本人条件](hardware-trials.md#trial-conditions)を区別する。

<a id="api-setup"></a>
### ローカル画面からのAI接続・単回試験設定

第12回の実画像相談と本人の訂正に基づく。既定は模擬で、画面を開いただけでは外部AIに接続しない。上記READMEのローカルconsoleを起動し、数値loopbackの`http://127.0.0.1:8765/`で「AI接続・試験設定」を開く。これは現在の技術PoCの起動手順であり、Windows一括導入や完成した一般利用者向けonboardingではない。

本人が将来の実試験を許可する場合だけ、次の順に操作する。現行のモデル・音声・backend仕様と価格は事前に公式情報で確認し、未確認値を既定にしない。

1. 「実API試験を設定」を選び、本人がキー、Live model/voice、受付backendを入力する。Responsesを選ぶ場合はbackend modelも入力する。「追加backendなし」は構造化受付なしであり、受付成功の表示ではない。
2. 着信の相手に従来の待受か「電話なしの日本語音声試験」を明示選択する。後者は私有Asterisk Local channelと既存の架空日本語録音だけを使い、外線・任意宛先・電話機・マイクを使わない。LiveとResponses合計500円以内で計画した上で、経過秒・累積usage秒の停止条件と、仕様/価格確認、Live課金許可を明示する。Responsesは別途の課金許可も必要。時間やusageは通知遅延等があり、500円を厳密に強制するものではない。
3. 「設定を確認（通信なし）」を押す。形式/必須項目と別backend許可だけを検査し、認証・モデル可用性・価格・接続成功は検証しない。キー欄は送信時に空になる。
4. 内容が正しく本人が許可する時だけ「今回1回だけ実API試験を開始」を押す。既存`live_trial.run`→`incoming_trial.run_authorized`が単回実行する。録音は挨拶後に3.94秒を等速で一回送り、後は無音で待つ。再送・自動再発信しない。固定録音は回答を聞いて変化しないため、適応的な自然会話の試験にはならない。従来CLIと待受の既定は変えず、HGW/Mobileや実番号の接続手順でもない。
5. 電話なし試験では「返答を再生（マイクなし）」を明示操作し、途中から届く相手側音声を再生できる。これは再生専用の有界経路であり、マイク送信や人への交代ではない。音量0では音は出ず、媒体と再生処理を観測しても人の聴取は未確認。同じ画面で受付状態、人側準備・交代・対象終話を操作できる。`client`では構造化受付なし。模擬backendの文字は実音声認識と混同しない。
6. 「取消・試験停止」は準備の破棄、または実行中runnerへの停止要求。終了理由、対象channel終話、`session.closed`、PBX回収を別々に確認し、「終了結果を確認して戻る」を選ぶ。無着信や発信不成立ではLive connectorを起動せず`not-started`と表示し、AIの正常終了とは区別する。成立後は無音やbackend作業中も課金され得る。未確認を成功としない。

Live開始待ちの間も、実着信相手の取得済み音声には500msの短い保持制限がある。Rustの許可時点で古い入力やoverflowがあればAIへ流さず`incoming-fault`として回収する。AI sessionだけ正常終了しても着信受付成功とはしない。電話なしの私有相手役は準備中にPCMを送らず、挨拶が始まってから無音、挨拶後に固定録音を送る。実着信をこのfixtureのように待たせられるという意味ではなく、遅い実API接続での受付成立は未検証である。

入力値はローカルのWebSocketを介して必要なbackendメモリで一時保持し、URL・CLI引数・保存ファイル・localStorage・応答・通常ログ・状態/再描画へキーを戻さない。取消、設定画面の接続断、停止/終了で保持参照を破棄するが、言語runtime等の完全なメモリ消去は保証しない。設定の確認/開始は同一接続の一時token、127.0.0.1の接続元と正確なHost/Originを要求し、None Originを許さない。旧mock接続が開始後にLive制御権を引き継がないようにもする。これは同一マシンの悪意あるプロセスまで防ぐ本番認証・secret管理ではない。別タブ・再送・再読込は進行中の新規起動を作らず、表示・通話の正はrunnerである。

注入connectorを持つhostは入力model名に関係なく「テスト用設定・実API開始不可」を示し、実API開始を拒否する。試験用の明示非課金ボタンだけで同じrunnerを起動する。注入前の実API用hostでは逆に非課金開始を拒否する。設定確認時に保持したconnectorと現在の能力が変わった場合も開始を拒否する。

![架空値で通信なし確認を行ったAI接続・試験設定](images/poc-api-setup-local.png)

第13回に送った画像は上記の旧画面であり、[相談の採否](consultation-and-decisions.md#d28)に記録した。下は架空値・キー空欄の実Firefox画像。後続の第15回でrootがこの実bytesを指定ChatGPTへ送り、回答完了・UI変更不要の評価を取得した。[第15回の入力・採否と限界D30](consultation-and-decisions.md#d30)。チェック欄はテスト操作で本人の課金許可ではない。

![電話なし試験と非課金connectorを示す実Firefox画面](images/poc-api-setup-phone-free.png)

新画像取得は正式検査と分け、`DENWAMATE_CAPTURE_PHONE_FREE=1 DENWAMATE_CAPTURE_INCOMING=0 DENWAMATE_CAPTURE_INCOMING_LIVE=0 python3 -B _dev/DenwaMate/tools/check_incoming.py IncomingAcceptanceTests.test_ui_setup_public_runner_same_call`で行う。正式の既存Live FirefoxケースにはUIから私有callerを生成し同一受付/返答再生/交代/対象終話へ進む検査を含む。手動AMI発信はそのUIケースに使わない。別backend許可・不正Host/Origin/token・単回性・停止/回収、発信失敗・timeoutと未接続最終状態も検査する。ローカル架空接続の観測であり、実API互換・実料金・自然受付・聴取・実機の証明ではない。

相談済み元画像は`/home/user/_archive/DenwaMate/ux-consulted-2026-11-11/poc-api-phone-free-d15.png`に同じbytesで保管し、SHA-256 `fff432c41118d63f77995c379f117eaa940c0ae500b828945cd6ce527931a0b4`を照合した。第15回の文書反映時には再撮影・画像再送・UI変更を行わなかった。後続の接続診断表示は[D31](consultation-and-decisions.md#d31)に分ける。UX評価PASSはcode Review・実AI理解・実機・人の聴取の合格とは別である。

修正後の前候補は、正式文書検査exit 0（0.063秒）、既存公開ブラウザ2ケースexit 0（native経過69.193秒）、Rust 18検査成功という引継ぎを保持する。公開ケースは非課金local connector/実Local・PJSIP/合成Firefox媒体の範囲であり、実APIへ接続していない。500ms制限の回帰修正はReviewerによる`SELF_RECHECKED`・未解決findingsなしで、独立PASSとは記載しない。D30の文書・検査スクリプト反映時はruntime・fixture・画像を変えなかった。後続のD31診断変更の検査は別に扱い、過去の断続失敗も解決済みへ格上げしない。

D29/D30の時点では、次は本人条件を一度に一つずつ確定し、許可後に電話なし実AIを一回評価する順序だった。その後の許可済み一回の失敗結果は[下記](#live-single-result)に分ける。秘密キーやSIPパスワードはチャットへ貼らず、このローカル入力導線を使う。本人の最新希望と[第20回](consultation-and-decisions.md#d35)でDots対話準備を優先し、固定録音とは別の汎用PCM境界を追加したが、実Dots入力・受付は未接続・未証明。

後続の[非課金PipeWire結合検査](hardware-trials.md#pipewire-public-pcm)は、この公開setupの別port・架空connectorと実adapter/私有Localを結ぶ。専用仮想経路で合成音を観測する検査であり、本人のDots開始、対象ブラウザのstream/仮想マイク選択、実キー入力、費用照合、実会話品質は未完了。時間上限だけを正常終話・課金停止とみなさず、実APIは費用不明のまま停止している。

<a id="live-single-result"></a>
### 2026-11-11：本人許可済み実AI単回試験 — 失敗結果を取得、再試行なし

これは架空キー/local connectorによる前述の検査とは別の一回である。本人の後続回答と公式仕様/価格の最終照合をrootから引き継ぎ、既存の通常起動`python3 _dev/DenwaMate/tools/poc_server.py --port 8765 --mock-transport websocket`を使った。既定mockは変更せず、`http://127.0.0.1:8765/`の独立パネルで下記を設定した。

| 本人が確定した条件 | 値・範囲 |
| --- | --- |
| Live / voice | `gpt-live-1` / `harema` |
| 受付backend | Responses / `gpt-6-luna`（Liveとは別途課金許可） |
| 着信相手 | `phone-free`、既存の架空日本語固定録音3.94秒、私有Local channel。実外線・電話機・マイクなし |
| 停止 | 経過時間60秒・累積usage60秒の先着停止要求。起動/回収を含む総壁時計上限や金額上限ではない |
| 予算・回数 | Live＋Responses合計500円以内で計画、両方とも今回単回の課金許可。再試行・再接続・リセット・二度目の開始・モデル無断変更は禁止 |

本人がpassword欄へ直接キーを入力して「設定を確認（通信なし）」を押し、native質問へ「形式確認できた」と回答した。rootはキー値を取得せず、非secret欄と状態・実API開始ボタン有効/非課金開始ボタン非表示を照合した後、既存UIの開始操作を一度だけ行った。スクリーンショット、キーのファイル保存・環境変数要求、送信フレーム/header/ネットワークbody取得は行っていない。開始操作はrootのブラウザによるもので、native shellでAPIを実行したとは記載しない。

**元のnativeコマンドで取得した終端結果**（`/setup`の公開結果だけ。readyのtokenは出力しない）：

```json
{"phase":"finished","test_backend":false,"result":{"reason":"incoming-fault","finalization":"unconfirmed","channel_end_confirmed":false,"owned_pbx_stopped":true,"connection_attempts":1,"elapsed_seconds":5.076,"usage_seconds":null}}
```

登録済みの単回/終端確認コマンドをこの保持結果へ一回だけ実施し、exit 0・native経過0.259秒で取得した。これは**結果取得の検査成功であり、実AI実行成功ではない**。この取得はOpenAIへ接続せず、localhostの別WSで`phase=finished`・`test_backend=false`・最終化状態の表現・試行数が最大1であることを検査した。実行の停止理由は失敗で、正常終話やsession終了・usage完全性は確認できない。使用量・実費は不明であり、接続失敗だから無課金とはしない。

旧Taskの検証履歴：上の`/setup`取得は文書更新前のnative観測として保持する。文書記録と回収後の候補を閉じる際、hostはその検査を`mission-review-correction-validation-stale`と判定した。停止済みserverへ再接続せず保存JSON照合へ登録だけを補正しようとしたが、`plan_units`は3形態とも`mission-validation-registration-contract-mismatch`で拒否した。旧Task末尾の文書検査はexit 0・native経過0.191秒だったが、Taskは`process-defect`でfailedとなり、当該候補の正式検証結合・Reviewは成立しなかった。旧Task中の保存JSON照合は未登録の診断として保持し、登録済み手順の置換完了とはしない。

その後の是正は[取得済みnative Advisor助言](consultation-and-decisions.md#offline-record-recovery)に基づき、同じMissionで**現候補の保存JSONと変更文書をオフライン検証する新しい有用なunit**へ切り替えた。旧Taskへの登録補正の再試行ではない。上記JSONを元観測値へ完全一致照合し、その後に文書検査を行う。これは記録の忠実性の確認であり、元API実行や終端取得を再作成せず、元観測の鮮度・実AI成功・最終usageを証明しない。最初のnative出力・rootのUI観測・回収観測・旧Taskのstale/登録拒否/失敗を保持する。API・キー・外部通信・server・WS・PBX・マイク・Dots・音声routeを起動せず、消費済みの単回許可から追加試験はしない。検査・Reviewの現結果はhostの別記録で扱い、実AI成功や全PoC完成へ書き換えない。

別の`/status`投影も`state=fault`、`end_reason=incoming-unconfirmed`、`incoming_technology=Local`、`incoming_mode=live`、`connector_kind=authorized-live-request`、`local_caller=true`、`reception_mode=responses`を保持していた。氏名・用件・折り返し先は全て未取得、summaryなし、公開`ai_error`/`ai_finalization`はnull、`ai_packets`は0。時系列は初期案内一件だけ（画面時刻15:49:49、timezoneはこの記録では未照合）で、返答再生の操作前に終端だった。これらのnull/0は`call`未保持時に返す既定値でもあり、障害がなかったこと、provider側の処理/課金0、音声送受信の完全な計測を証明しない。`reception_mode=responses`も要求設定を示し、Responses受付が動いた証明ではない。

**原因の確度**：source上、Live用`IncomingConsole.start_call`は私有channel/AMI/AudioSocket UUIDを照合した後にconnector factoryを呼び、`session.started`と受付の初期化・再照合・Rustの`AUTHORIZE`を通ってから公開`call`と着信受入イベントを作る。`connection_attempts`はconnectorを呼ぶ直前に増え、接続成功数ではない。今回の一回と初期イベントのみという観測は、公開受付成立前の開始区間で失敗したことを支持するが、DNS/TCP/TLS/WebSocket handshake・HTTP拒否/認証・session開始/モデル/voice/backend・ローカル初期化/認可のどこかを確定できない。

connectorの`open_timeout`は最大5秒で総経過5.076秒と近いが、段階別時計も元の例外カテゴリも結果に残っていないためtimeoutとは断定しない。当時の`connect_authorized`は秘密保護のため生の例外を固定のRuntimeErrorへ置換し、起動threadの失敗も大分類`incoming-fault`へ畳んだ。ソースでログの出力経路を確認した後、既存launchログを安全な定型/JSON投影だけで読んだ結果は507 bytes、server開始一件、`incoming-ready`一件、未分類行0件だった。診断用DEBUG・環境・プロセスメモリやキーの探索はしない。具体的な元原因を確定する証拠はなく、モデル変更・再課金を行わない。

**観測できなかったもの**：固定3.94秒の発話が実AIへ届いたこと、実AIの理解/返答・Rust構造化受付・応答遅延・聴取品質・交代成立、`session.closed`、最終usage/総費用。総経過5.076秒は返答遅延ではない。所有PBX回収と対象channel終話確認は別で、実AI試験/PoC全体の合格とはしない。過去の`call=None`、CLI波形/oracle位相の原因未確定、外部実着信で遅いAPI開始を待つ受付成立、HGW/携帯HFP/Windows・人の聴取の未達を保持する。新たな有料試験が必要ならrootが本人へ一問ずつ扱い、今回の単回許可を再利用しない。

**回収結果**：終端結果を先に正式取得してこの文書へ保持した後、UIserver PID `2327049`の所有UID・起動コマンド・cwdを照合し、そのPIDだけへSIGTERMを送った。元のbackground起動のnative完了通知を観測した後、UIserver `2327049`・私有PBX `2334331`の両PID不在、port8765のLISTENなし、当該`incoming-trial-*`workspace削除済み、私有`runs/`の残存0件を確認した。APIの再開始/リセットではない。`/home/user/_temp/DenwaMate/logs/live-ui-2026-11-11.log`（507 bytes）は診断記録として保持した。私有tempは約429MBで、再現runtime・既存download・過去画像・他作業の資源は削除していない。serverを閉じた後のUIメモリ表示は失われるため、上の結果記録とnative終端確認を正本とし、同じ結果取得のためにserverを再起動しない。

<a id="startup-diagnostics"></a>
### 後続変更：接続開始区間の固定診断

[第16回相談D31](consultation-and-decisions.md#d31)に従い、次に別途許可された試験では`startup_diagnostic`に接続試行・WS確立・`session.start`送信・`session.started`受信の最後の観測段階を記録する。各時刻は接続試行からの単調時計の秒数で、時計が不正・未観測ならnull。送信やWS確立は認証済み受付・会話成立を意味しない。開始失敗は固定分類（timeout、DNS、TLS、接続拒否、HTTP拒否、session拒否、開始thread失敗、不明）のみで、HTTP statusは妥当な数値だけを残す。不明やnullを成功・0へ変換しない。

`call=None`でも既存runnerの結果と設定パネルへ渡す。キー、任意例外文字列、URL、header、body、response、会話文字・音声は診断に含めず、固定RuntimeErrorと接続試行の単回制限を維持する。これは将来の観測不足を減らす局所変更であり、上の保存結果を遡及補完しない。実装時点では架空connectorとloopbackでのみ検査した。その後の実環境での追加一回の観測は[別の結果](#live-second-result)へ分け、受付・費用・原因・機器・人の聴取は未検証のままとする。

<a id="live-second-result"></a>
### 2026-11-11：別の本人許可による追加診断試験一回 — session開始/終了を観測、受付未成立

これは初回の単回許可の再利用ではない。診断実装の正式検査・独立Review PASS後、本人が別途「追加1回を許可する」と回答した一回である。設定は`gpt-live-1`/`harema`、Responses `gpt-6-luna`、`phone-free`固定日本語入力、経過/累積usage各60秒の先着停止、no retry。追加分のLive＋Responses合算500円以内の計画は、初回の不明な実費と別であり、総請求の厳密な上限ではない。再起動をまたいだため、rootの未開始記録と現在の8765番待受なしを確認してから通常UIだけを起動した。

本人がローカルpassword欄へキーを入力し通信なし確認を行い、「形式確認できた」と回答した後、rootが非secret欄だけを照合して既存UIの開始を一回押した。キー値・送信frame/header/body・スクリーンショットは取得していない。本人の返答再生を押す前に終端となり、音声再生/聴取操作はしていない。追加のstart、再接続/再試行、resetは行わない。この時点で二つの単回許可はともに消費済みであり、これらによる第三の有料試験は許可しない。後続の別許可による第3回は[別記録](#live-third-result)へ分ける。

**server稼働中に原nativeで取得した安全な終端投影**（readyのtokenは出力せず、OpenAIへ接続し直さない）：

```json
{"phase":"finished","test_backend":false,"result":{"reason":"incoming-fault","finalization":"closed","channel_end_confirmed":false,"owned_pbx_stopped":true,"connection_attempts":1,"elapsed_seconds":5.492,"usage_seconds":0.0,"startup_diagnostic":{"stage":"session_started","failure":null,"http_status":null,"elapsed_seconds":{"connect_attempt":0.0,"ws_established":1.515,"session_start_sent":1.516,"session_started":2.62}}}}
```

rootの取得結果とも一致する。WS確立1.515秒、`session.start`送信1.516秒、`session.started`受信2.620秒は接続試行を起点とする単調時計の観測で、WS確立からstartedまで約1.1秒である。総2.620秒をsession.started応答待ちの時間や2秒の待機制限超過へ読み替えない。総経過5.492秒は返答遅延や音声聴取時刻ではない。今回の`closed`はsession終了確認だが、受付成立、対象channel終話確認、Responsesを含む最終usageの完全性や請求0を意味しない。`usage_seconds=0.0`でも実費は未確認である。

public `/status`の安全な投影は`state=fault`/`end_reason=incoming-unconfirmed`、Local/live、`connector_kind=authorized-live-request`、`reception_mode=responses`、`local_caller=true`だった。氏名・用件・折り返し先は全て未取得、summaryなし、時系列は初期案内一件だけ（表示時刻17:14:22、timezone未照合）。`ai_error`/`ai_finalization`はnull、`ai_packets`は0、asterisk/rustはfalseだが、これらはcall無しの既定表示にもなる。実AI理解/返答/録音入力の到達/構造化受付/聴取/交代の成功は観測していない。初回JSONの5.076秒・最終化未確認・usage nullはそのまま保持する。

**次の切り分け範囲**：root取得済みのread-only Scouts（manifest `ses_e3652503bffeEqX1f95T1iGvaY`、validation `ses_e3652504affeWDiEuhkylq16ZE`）は、RINIT→startup_ready→着信/AMI/channel再照合→AUTHORIZEを通って初めて公開call/着信受入イベントを作ること、session.started後のローカル失敗では既存診断failureを更新しない経路があることを示した。今回のfailure nullはローカル処理成功を証明しない。既存private callerはgreeting等になるまでPCMを送らず、外部AudioCallerの0.8秒age/overflow拒否とは分ける。真因は未特定のまま。

収集時点では、既存phone-free fixtureで`session.start`後の応答を約1.1秒遅らせる案は未実行だった。総2.62秒だけでtimeoutを引き上げたり、500ms age・音声gate・既存assertionを緩めたりせず、接続前約1.5秒を別に扱って局所切り分けする方針だった。

**後続の非課金再現と局所修正**：同じ固定caller・Local着信・架空connector・loopback Live fixtureで、まず`session.start`受信後の応答だけを1.1秒遅らせたケースは成功した。RINIT、channel照合、`session.started`、AUTHORIZEと公開call保存まで到達し、入力drop 0、最大待機19ms、session終了・対象channel終話・所有PBX回収を確認した。これは接続前遅延を含まない。

次に接続前に1.5秒、`session.start`後に1.1秒をそれぞれ入れ、架空Responses backendも選ぶと、変更前の既存runnerは`session_started`/failure null、`incoming-fault`、callなし、session `closed`、対象channel終話未確認、所有PBX回収という同型の失敗になった。時刻の一例はWS確立1.509秒、start送信1.509秒、started受信2.611秒。固定値の局所投影ではRINIT成功、startup前のchannel照合成功後、AMIの対象Hangupを観測し、AUTHORIZEには至らなかった。私有発信側のAsterisk `AudioSocket`アプリに無通信2000msのtimeoutがあり、固定callerは認可前にPCMを送らないため、この局所ケースでは待機中に相手側が終了した。後続probeでは発信側だけをchannel driverへ変えても、今度は受信側アプリが同じ2000msで終了した。対象channel終話の未確認と所有PBX回収を混同しない。

修正は**電話なしの私有Local callerを選んだ場合だけ**、両側の`AudioSocket`アプリを既設の`chan_audiosocket`と`Dial`による私有Local bridgeへ置き換える。接続先は従来どおりloopback、固定録音と既存Local channel/UUID/AMIの照合・認可順序は維持する。実外部着信の経路やRustの500ms age/overflow、認可前のAIへのPCM非送信、モデル・停止条件・キーlifecycle・単回/no retryは変えない。認可前の私有callerからのPCMも送らず、古い入力を破棄して成功扱いにしない。

追加回帰`test_phone_free_combined_start_delay_keeps_admission`は変更前に失敗し、変更後は同じ1.5秒＋1.1秒の条件で成功した。認可直前のcaptured/pending/AI転送は各0、未認可でmockへの入力も0、認可後call保存、input drop 0、待機500ms以内、session終了・対象channel終話・所有PBXとcaller thread/socketの回収を検査する。従来の0.8秒固定caller成功と、外部相当callerの遅い起動中入力を500ms超で拒否する検査も維持した。最終の登録済みpublic UI検査でも同じ二つの遅延を分けて適用し、設定を準備後に画面側の値を変更しても元の設定で開始することと、受付結果・終話・回収まで検査する。これらは架空入力による局所結果であり、実試験で同じtimeoutが発生した証拠ではない。元の実API障害原因・実AI受付・聴取・費用・実機・全PoCは未確定または未達のまま。二つの有料許可を再利用せず、Dotsにも接続していない。

**記録と回収**：元の終端はserver稼働中に取得し、この節へ保存した。既存launchログの安全な投影は507 bytes、server開始一件/`incoming-ready`一件/未分類行0件、私有PBX PID `2356414`は既に不在だった。UIserver PID `2356198`の所有UID/起動コマンド/cwdをnativeで照合し、そのPIDだけへSIGTERMを送った。元background shellのcompleted通知後、両PIDの不在、8765番LISTENなし、私有`runs/`の残存・中身0件をnativeで確認した。試験workspaceは残っておらず、必要な再現runtimeと507 bytesのログ`/home/user/_temp/DenwaMate/logs/live-ui-second-2026-11-11.log`は保持した。最終検査は停止済みendpointではなく、文書編集/回収後のこの保存JSON→文書検査の順に行う。保存検査は記録の確認だけで実AI受付や請求の再証明ではない。

<a id="live-third-result"></a>
### 2026-11-11：修正版の第3回実AI単回試験 — 時間停止・終話を確認、受付と会話内容は未確認

本人の新しいnative回答「3回目を1回だけ許可する」に基づく一回であり、前二回の消費済み許可を再利用していない。私有Local両側の媒体修正と既存公開UI検査・独立Review PASSを再利用し、今回runtime/UI/fixtureは変更していない。`gpt-live-1`/`harema`、Responses `gpt-6-luna`、`phone-free`固定日本語音声、経過/累積usage各60秒の先着停止要求、no retry。今回分のLive＋Responses合計500円以内計画は前二回と別で、厳密な総請求上限ではない。8765番LISTENなしを確認後、通常UIだけを起動し、PID `2362919`の所有UID/起動コマンド/cwdとidle/結果なしをnativeで照合してrootへ橋渡しした。

rootの引継ぎでは、本人のローカルpassword入力・通信なし確認後、確定済みの非secret欄だけを照合して既存UI開始を一回押した。原nativeの結果収集は開始操作の代行でも追加API接続でもない。キー値・WSframe/header/body・raw例外・DEBUG・環境・メモリを取得/表示/撮影/保存しない。実電話/実マイク/Dots/Bluetooth/HCI/他app音声route変更は行わず、終了後の追加start/再接続/再試行/resetもしない。三つ目の単回許可も消費済みである。

**server稼働中に原nativeで取得した安全な終端投影**（readyのtokenは出力せず、rootの取得結果とも一致）：

```json
{"phase":"finished","test_backend":false,"result":{"reason":"elapsed-limit","finalization":"closed","channel_end_confirmed":true,"owned_pbx_stopped":true,"connection_attempts":1,"elapsed_seconds":60.101,"usage_seconds":54.0,"startup_diagnostic":{"stage":"session_started","failure":null,"http_status":null,"elapsed_seconds":{"connect_attempt":0.0,"ws_established":1.676,"session_start_sent":1.677,"session_started":2.626}}}}
```

今回は開始待ちで切れず、runnerの時間停止を観測した。WS確立1.676秒/start送信1.677秒/started受信2.626秒は接続試行からの相対時刻で、応答遅延や人が聞いた時刻ではない。総60.101秒は起動/回収を含む総壁時計の厳密上限でもない。`closed`・対象channel終話・私有PBX回収は確認できた。usage 54.0は取得できた累積値であり、Responsesを含む請求額・最終usage完全性・500円以内の厳密保証は未確認のまま。初回・第2回のJSONと当時の未知は変更しない。

public `/status`の投影は`state=ended`、summaryあり、状態側とsummaryの`end_reason=local-end`だった。runnerの停止理由`elapsed-limit`とはレイヤーが異なる。氏名・用件・折り返し先は全て未取得。Rust媒体観測はcaptured 2758 frame、AI転送2756 frame、input drop 0、最大待機51ms、挨拶完了、早着出力期限切れ51,200 bytes、出力queue上限破棄0だった。Python入力queueの最大待機1.53msとは別の計数である。入力取得/転送・AI音声受信が進んだというrootの公開UI観測と、これらの計数は、入力理解・返答の意味・内容の正確性・短い受付完了・自然な複数ターン会話の証明ではない。早着出力期限切れが会話へ与えた影響も未確認である。

rootは既存のマイクなし再生を一回押したが、最終表示は再生停止で、本人から聞こえたとの確認はない。本人の機器聴取を前提に成功判断しない。実AI受付・人の聴取・実機・人への交代・全PoCは未達のまま。

**会話文字の具体的な欠落**：当時のpublic summaryの`transcript_window`はcapacity 100/received 47/retained 47/discarded 0だったが、`transcript_fragments`と`ai_late_text`本文は含まれず、status最上位にも文字本文はなかった。当時、Liveの`IncomingConsole.status()`はsummaryからこれらを除外し、`TrialSetup`は終了時にその公開statusを`FrozenConsole`へ保存していた。許可された公開経路では第3回の47件の本文を取り出せなかった。caller/assistantの内訳や話した内容は推測しない。プロセスメモリ・rawframe・非公開経路を探索せず、後の文字表示実装やローカル検査でこの第3回の本文を遡及復元/証明したとはしない。

本人の後続指示を受け、次は機器の聴取確認を要求するより、既存Liveのinput/output transcriptとbounded snapshotを利用してローカルWebUIで会話文字を追う導線を優先する。これは別有料STT/追加課金/実マイクの許可ではない。最小UXと安全境界はrootの指定Chat相談対象であり、この収集unitでは重要UXを独断実装せず、相談の取得/採否/効果を先取りしない。文字起こしを確定受付・本人確認・意味理解の合格とも混同しない。

**記録と回収**：launchログの安全な投影は506 bytes、server開始一件/`incoming-ready`一件/未分類行0件、私有PBX PID `2363094`は不在だった。原結果収集後にUIserver `2362919`の所有UID/起動コマンド/cwdをnativeで再照合し、そのPIDだけへSIGTERMを送った。元background shellのcompleted通知後、両PIDの不在、8765番LISTENなし、私有`runs/`の残存・中身0件をnativeで確認した。506 bytesの必要ログ`/home/user/_temp/DenwaMate/logs/live-ui-third-2026-11-11.log`と再現runtimeは保持した。全記録編集/回収後に保存JSON→文書検査を行い、停止済みendpointを最終検査にしない。記録の検査を実AI受付・会話内容・請求額の証明にしない。

<a id="live-fourth-result"></a>
### 2026-11-11：文字表示版の第4回実AI単回試験 — 本文を観測、氏名認識に差、受付3項目は未取得

本人の新しいnative回答「第4回を1回だけ許可する」に基づく一回で、前3回の消費済み許可を再利用しない。`gpt-live-1`/`harema`＋Responses `gpt-6-luna`、既存phone-free固定録音、監視/累積usage各60秒の先着停止要求、no retry。今回分の両API合計500円以内計画は前3回と別で、厳密な請求上限保証ではない。開始前に8765番待受なしを確認し、通常UIserver `2440318`の所有UID/起動コマンド/cwdとidle/結果なしをnative照合してrootへ渡した。

rootは本人のlocal password入力・通信なし確認後、非secret設定だけを照合し既存UIのstartを第4回として一回押した。listen操作はしていない。キー値/rawframe/header/body/raw例外/DEBUG/環境/プロセスメモリを探索・取得・出力・撮影・保存せず、実電話/mic/Dots/HCI/他app音声routeも変更していない。第四の許可も消費済みで、追加start/reconnect/retry/resetはしない。

**閲覧用server稼働中に原nativeで取得した安全な終端投影**（ready tokenは出力せず、rootの取得結果と一致）：

```json
{"phase":"finished","test_backend":false,"result":{"reason":"elapsed-limit","finalization":"closed","channel_end_confirmed":true,"owned_pbx_stopped":true,"connection_attempts":1,"elapsed_seconds":60.099,"usage_seconds":54.0,"startup_diagnostic":{"stage":"session_started","failure":null,"http_status":null,"elapsed_seconds":{"connect_attempt":0.0,"ws_established":1.956,"session_start_sent":1.957,"session_started":2.894}}}}
```

public statusはended/`end_reason=local-end`、summaryのAI最終化closed/structured reception responses。runnerの時間停止理由と通話側の終了理由を分ける。接続段階時刻は接続試行からの相対値で、発話への応答遅延ではない。usage 54.0はLiveで観測した累積値で、Responsesを含む最終usage完全性・実費・計画500円の厳密保証は未確認。前三回の原JSONは変更しない。

**今回初めて読めた意味内容**：rootが通話中DOMの52件から終話DOM/public statusの56件への表示を実際に読み、終話後も同通話・世代のcaller15/assistant41、未保持0/遅着0/revision0を確認した。Coordinatorも既存public statusから件数と同一binding、本文の必要な非secret照合だけを確認し、全文exportはしていない。原断片の空白/到着順を変えない連結表示が可能だった。本文はメモリ内保持であり、永続会話記録や第3回47件の復元ではない。

固定fixtureの宣言入力では訂正先が「春野」（readingは「はるの」）だが、今回のcaller認識文字では「サルゴ」に相当し、assistantもその名を復唱した。冒頭にも宣言入力と異なる認識があった。一方、見積もりの相談と番号を控えるという内容を受け、担当への伝言可否を尋ねる生成文字が観測された。これらは認識/生成文字の必要部分の要約で、実再生音声の聴取や自然な複数turn対話ではない。rootは既存`fixtures/speech/manifest.json`の宣言入力/reading・eSpeak NG 1.52/`-v ja -s 275`・PCM16LE mono8k/31520 samples/3.94秒を直接照合した。TTS発音品質、媒体経路、provider認識のどれが差の原因かは断定しない。受付の氏名・用件・折り返し先は全て未取得で、意味の一部が対応しても受付成功ではない。

Rust媒体計数はcaptured2738/AI転送2736 frame、input drop0/最大待機58ms/queued input2/input cleared0、早着出力期限切れ52800 bytes/出力queue上限破棄0。rootはUUID/identity認可・挨拶完了も確認した。Python入力queue最大待機1.1ms/高水位1/drop0とは別の計数である。2 frame差にはqueued input2の観測があるが、氏名誤認や受付未更新の原因とは確定しない。rootのhuman観測はepoch0/from browser0/played frames0/readyfalseであり、人の聴取を証明しない。

**残るsource上の未確定**：root取得済みScouts（manifest `ses_e35d511f0ffeHtNy6GiY6nzK4t`、validation `ses_e35d511deffeIFXplmknYLSqL6`）により、caller文字→RFRAGと、Responses delegation/response/function_call→RAPPLYS/receiptは別の経路と分かる。Responses選択表示は設定modeであり、後者の実起動/提案到達を証明しない。現公開statusはaudit/diagnostics/backend usageを除外し、どの段階まで進んだかは未観測。既存mockはResponsesイベントを明示注入しており、実起動triggerの成立の証明ではない。fixture非無音anchorの相関検査やμlawの3値検査も、全sample順序/完全性・provider受領や音源発音品質を証明しない。収集unit終了後、既存caller文字を使う非課金のsource/局所再現から根拠ある欠陥だけを扱い、別STT・モデル変更・gate緩和・第五回の有料実行を当然の次手としない。

**回収と閲覧用の必要資源**：私有PBX PID `2440498`は不在、`incoming-trial-*` workspaceは0件。launchログは506 bytes、server開始一件/`incoming-ready`一件/未分類行0件で、必要ログ`/home/user/_temp/DenwaMate/logs/live-ui-fourth-2026-11-11.log`と再現runtimeを保持した。閲覧に必要なUIserver `2440318`は所有UID/起動コマンド/cwdを再照合し、127.0.0.1:8765のLISTENと単一console workspaceを意図して保持する。API試験はfinishedで、同serverのメモリ内FrozenConsoleを本人が読むための保持であり、実API/session/PBXの継続稼働とは別。rootの指示なしにserver停止/clear/resetをしない。不要scratchは同定されていない。最終検査は全記録編集後の保存JSON→文書検査で、稼働endpointや閲覧本文を新たな検証成果物にしない。

<a id="delegation-observation"></a>
### 後続候補：受付委譲のローカル到達観測

Responsesを選んだ設定は実際の委譲の証明ではない。新しいincomingのpublic `/status`最上位`delegation_observation`と終話`summary.delegation_observation`は、同一adapterの既存イベントと受付処理から作る独立した固定分類の集計である。設定の`reception_mode`や既存summary項目の意味は変えない。`session.started`を観測するまでは`availability=not_observed`で件数はnull、開始後のclient modeは`not_applicable`、Responses modeは`observed`で観測期間内の件数を示す。旧記録に項目がない場合も未観測であり、0や失敗へ補完しない。

`delegation_created`は有効なResponses宛作成イベント件数であり、重複分も含み`duplicate_delegation`を別記する。`response_events`、`response_created`、`response_completed`は受信イベント数、`function_call_completed`は完成itemイベント数で、未知の関連・重複・交代後遅着も受信した事実として含む。`duplicate_function_call`は同IDによる再適用を防いだ件数。`pending_created`、`evidence_matched`、`rust_accepted`/`rust_rejected`/`rust_result_unknown`は、保留登録、一意根拠の照合、実際のRust制御の応答または結果不明を示す。`proposal_applied`/`proposal_rejected`はbackendへ返す結果の分類であり、必ずしもRustへの到達件数とは同じではない。

`rejections`はrevision、根拠未到着/曖昧/不一致、曖昧確認、交代後、引数不正、未接続などの固定分類と`other`だけ。`receipt_sent`と`continuation_sent`はローカルtransportの送出が戻った回数で、API受理ack・実音声・受付完了の証明ではない。各`*_send_failed`は送出失敗であり、例外本文は含まない。`stages`の`observed`はその段階のローカル観測、`not_observed`は観測期間に到着なし、`not_reached`は上流のローカル観測なし、`unknown`はRustへの要求結果不明を示す。どれもprovider内部の因果を確定しない。複数委譲の集計なので別イベント同士の因果関係も示さない。各件数は65535で飽和し、その後の増分があれば`saturated=true`となる。

診断には任意の理由/引数/例外/会話/キー/raw通信を写さない。窓の明示消去・交代後の凍結・通話/世代の分離は従来どおり。これは変更後の架空fixtureで検査する観測であり、旧serverが保持する第四の56本文や四つの原JSONは更新しない。実Liveの自律委譲・受付品質・認識差の原因・費用・聴取・実機は未検証のまま。

<a id="live-fifth-result"></a>
### 2026-11-11：委譲観測版の第5回実AI単回試験 — 委譲とbackend完了を観測、更新提案なし

本人の新しいnative回答「第5回を1回だけ許可する」に基づく一回で、前4回の許可を流用しない。`gpt-live-1`/`harema`＋Responses `gpt-6-luna`、既存phone-free固定録音、監視/累積usage各60秒の先着停止要求、no retry。今回分の両API合計500円以内計画は前4回と別で、厳密請求保証ではない。第4回server `2440318`/8765/本文56件を保持し、空き8766に最新候補の通常UIserver `2454867`を別起動、所有UID/起動コマンド/cwd・idle/結果なしをnative照合してrootへ渡した。内部端点は既存の動的portを用い、旧画面を停止/置換していない。

本人のlocal password入力/通信なし確認後、rootが非secret条件だけを照合し、8766の新tabでstartを第5回として一回押した。listen操作はしていない。キー値/raw通信/header/body/raw例外/DEBUG/環境/プロセスメモリや画像を取得・表示・保存・撮影せず、実電話/mic/Dots/HCI/音声routeも変更していない。第五許可も消費済みで、再start/reconnect/retryは行わない。

**server稼働中に原nativeで取得した安全な終端投影**（ready token非出力、root取得結果と一致）：

```json
{"phase":"finished","test_backend":false,"result":{"reason":"elapsed-limit","finalization":"closed","channel_end_confirmed":true,"owned_pbx_stopped":true,"connection_attempts":1,"elapsed_seconds":60.104,"usage_seconds":54.0,"startup_diagnostic":{"stage":"session_started","failure":null,"http_status":null,"elapsed_seconds":{"connect_attempt":0.0,"ws_established":1.841,"session_start_sent":1.843,"session_started":2.814}}}}
```

public statusはended/`end_reason=local-end`でrunner時間停止とは別。受付3項目は全未取得、revisionも全0、設定modeはresponses。接続段階時刻は接続試行からの相対値で応答遅延/聴取時刻ではない。voice usage54.0は最終Live＋Responses合算請求やusage完全性の保証ではなく、実費は未確認。元4結果のJSON・当時の未知は変更しない。

**今回の固定到達観測**：public status/summaryの`delegation_observation`は同値で、次を原nativeで照合した。今回の観測期間の固定計数であり、provider内部の原因や受理ackを証明しない。

```json
{"availability":"observed","counts":{"delegation_created":1,"duplicate_delegation":0,"response_events":48,"response_created":1,"response_completed":1,"function_call_completed":0,"duplicate_function_call":0,"pending_created":0,"evidence_matched":0,"rust_accepted":0,"rust_rejected":0,"rust_result_unknown":0,"proposal_applied":0,"proposal_rejected":0,"receipt_sent":0,"receipt_send_failed":0,"continuation_sent":0,"continuation_send_failed":0},"rejections":{"revision":0,"evidence_missing":0,"evidence_ambiguous":0,"evidence_rejected":0,"confirmation_evidence":0,"retired":0,"invalid_arguments":0,"unknown_function":0,"capacity":0,"ambiguous_delegation":0,"not_connected":0,"other":0},"stages":{"delegation":"observed","responses":"observed","function_call":"not_observed","evidence":"not_reached","rust":"not_reached","receipt":"not_reached","continuation":"not_observed"},"count_limit":65535,"saturated":false}
```

実委譲一件とResponses受信/応答完了一件は今回初めて観測できたが、完成function callは0で根拠照合/Rust更新/receiptには未到達。これをRust/receiptバグやtool choice不足と直ちに判断しない。第四は新計数が存在しなかったため、第四は未委譲だったという比較断定もしない。backend完了は受付完了・実音声到達・品質・費用の確認と別である。

**意味観測と限界**：rootはDOM/public本文59件（caller15/assistant44）、capacity100/未保持0/遅着0/revision0を読み、Coordinatorも同一通話/世代と件数を原native照合した。宣言入力の名乗り・見積相談・「春野」への訂正・番号を控えるという内容から、caller認識文字は複数箇所で大きく異なっていた。AI生成文字は少々待つ旨の後、聞き取りきれなかったとして氏名/見積/折り返し先を聞き直していた。必要な意味の要約だけを記録し、原fragment全文の自動export/新録音/DBは作らない。崩れた認識に対する聞き返しだった可能性を含め、提案0を強制更新で埋めて成功扱いしない。固定音源は適応的な複数turnを行わず、生成文字は相手への実再生/聴取ではない。第三47件の本文は復元していない。

Rust媒体はcaptured2744/AI転送2742/queued input2、input drop0/input cleared0/最大待機49ms/高水位3、UUID/identity認可と挨拶完了をrootが観測した。早着出力期限切れ54080 bytes、出力queue上限破棄0、human転送0。2 frame差とqueued input2の対応だけで認識崩れの原因を決めない。

**次の局所切り分け**：今回は委譲/応答完了を観測したため、前の起動条件不足だけを繰り返し修正・検査せず、tool choice強制や別backendへ先回り移行しない。固定音源と認識文字に大きな差がある状態では実受付能力の公平な評価が難しい。前validation Scout `ses_e35d511deffeIFXplmknYLSqL6`の既知範囲を利用し、既存phone-free→Asterisk/Rust→μlaw送出/復号の全発話・順序・長さ・等速を自有local fixtureのin-memory観測で調べる。旧anchor相関>.97/197frame/最低19ms間隔は部分区間の検査で、全sample忠実性・合成発音品質・provider受領の証明ではない。具体的欠陥だけを是正し、忠実なら素材/認識品質は未知としたうえでTTS速度/発音や試験入力選択をrootの指定Chat相談へ返す。音源の無断置換・新有料STT/録音/mic・第6回は行わない。

**回収と両閲覧画面**：第五の私有PBX PID `2455094`は不在、incoming-trial workspaceは0件。必要launchログ`/home/user/_temp/DenwaMate/logs/live-ui-fifth-2026-11-11.log`は507 bytes、server開始/ready各一件・未分類0件で、必要runtimeとともに保持した。両UIserver `2440318`/8765と`2454867`/8766はUID/正確cmdline/cwd再照合済みで、二つのconsole workspaceとともに本人の本文閲覧用必要成果として保持する。第四56件/revision0の保持も確認した。API/session/PBXの継続稼働とは別で、root指示なしserver停止/clear/reset/置換をしない。不要と同定された自有scratchはない。全編集後の最終検査は保存第五JSON→文書の順で、endpoint再試験や本文の新たな永続化はしない。

<a id="local-input-fidelity"></a>
### 2026-11-11：第五後の非課金切り分け — ローカル入力の全音源照合

第五の収集unitは保存JSON→文書の正式検査後に終端し、記録のみの差分は低リスクとして独立Review省略が記録された。これは既存runtimeの独立Review PASSとは別である。その後、ソフト本体/UI/音源を変えず、`tools/check_incoming.py`の既存`test_phone_free_combined_start_delay_keeps_admission`を全caller完走まで延長した。通常`live_trial.run`→phone-free `LocalCaller`→私有Asterisk→Rust→Live adapter→実loopback WebSocket→模擬受信側の経路を使う。実API接続・新STT・機器操作・実音声通信の探索は行っていない。

新しいtest-onlyの全長oracleは、元PCMまたはそのμlaw round-tripの**全bytesが一つの連続区間として一致**することと、その前後が無音だけであることを確かめる。許容するのは一度の開始offsetと前後無音だけで、区間ごとの再整列・補間・伸縮・相関閾値での代用はしない。内部欠落・隣接frame入替・重複は、旧部分anchor相関>.97が通る例でも拒否する。末尾欠損・二巡再生・倍速/半速相当の時刻列も拒否し、正しい80sample位相差は受け入れる。等しい無音sampleの由来は波形だけでは識別できず、callerの一巡/送信frame数・時刻も併せて見る。

**成功したローカル観測**（開始前接続遅延1.5秒＋started遅延1.1秒、Responses設定、外部APIなし）：

| 観測境界 | 全区間の照合 | 最初〜最後の該当受信frameの時間差 | 最大受信間隔 |
| --- | --- | --- | --- |
| adapterのμlaw変換前 | 元caller PCMの31,520 sampleと完全一致 | 3.940070秒 | 0.039223秒 |
| loopback WS受信・μlaw復号後 | 既定変換後の31,520 sampleと完全一致 | 3.940132秒 | 0.040009秒 |

- callerは197 frameを一巡し完走、最初〜最後の送信時間差3.939998秒。音源のsample長は3.94秒、197 frameの先頭同士の理想時間差は196×20ms＝3.92秒で、これらは別の量である。今回の時間差は約20ms長く、厳密な無揺らぎの等速ではない。全区間の近実時間spanと最大間隔を検査し、受信callbackごとの下限間隔は要求しない。大きな加速/伸長は観測しなかった。
- 変換前後とも前置無音34,560 sample、後置無音2,240 sample、位相差0。挨拶中等の前後無音は本文音源とは分離する。内部区間に削除・入替・重複を入れて一致させる処理はない。元波形と量子化後の数値が同じことを要求する検査ではない。
- μlawの既定変換による数値差は25,051 sample、最大絶対差255、RMS差23.343346（PCM16の整数単位）。既存インストールのffmpegによる独立した`mulaw`→`s16le`復号もin-memoryでcaller全31,520 sampleに対して同じ復号bytesになった。これは発音・認識・聴取の評価ではない。
- 既存の認可前captured/identity-pending/AI-forwarded/模擬受信件数0、遅延開始後の認可、input drop0/clear0/最大待機500ms以内、接続試行1/closed/対象終話/所有PBX回収のassertionも維持した。

**検査と失敗の扱い**：最初の正式focused検査は2件・11.187秒・exit1で、全音源照合前に`reason=elapsed-limit`となった。従来の短いadmission検査用12秒上限は終了用1秒を予約するため、既存挨拶4.274125秒＋開始遅延2.6秒＋caller3.94秒＋起動/排出を収められなかった。これは媒体欠損の検出ではない。`full_clip`時だけlocal検査の上限を18秒へ変更し、実API条件は変えていない。同じfocused検査を再実行し、2件・12.595秒・exit0となった。

```sh
python3 _dev/DenwaMate/tools/check_incoming.py IncomingAcceptanceTests.test_full_clip_input_oracle_rejects_damage IncomingAcceptanceTests.test_phone_free_combined_start_delay_keeps_admission
python3 _dev/DenwaMate/tools/check_documents.py
```

約58秒のpublic UIや全suiteは再実行せず、無変更runtime/UIの既存正式検査・独立PASSを再利用する。今回の変更はテストと記録だけで、実媒体修正は行っていない。両local試験の所有PBX `2459682`/`2459807`は不在、incoming-trial workspaceは0件。第四/第五の閲覧server `2440318`/8765と`2454867`/8766はUID/正確cmdline/cwdを照合して保持した。原5JSON・本文保持・第三47件復元不可は変えず、音声/本文の新たなexport・録音・DB・保管ファイルは作っていない。

**結論と未検証**：今回の自有loopback条件では、宣言callerの全区間が元PCM順序のまま既存量子化後まで届き、大きな速度差や内部欠損は再現しなかった。過去の実有料試験の音声受領やネットワーク/負荷条件を再現した証拠ではなく、第五の誤認原因をTTSかproviderかに確定しない。既存eSpeak NG1.52/`-v ja -s 275`/3.94秒の素材の発音・聞きやすさ、認識能力、適応的自然会話の品質は未知である。音源の無断再生成/置換、モデル変更、新有料STT/マイク/録音、第6回は行っていない。[当時の未送信材料](consultation-and-decisions.md#input-material-consultation)は履歴に保ち、[第20回取得済み方針](consultation-and-decisions.md#d35)に更新した。

### PoCのメモリ内試験記録

起動に成功した試験通話の終話`summary`に`identifiers`を加え、PoC内部の`call_record_id`、SIPの`call_id`を写した`sip_call_id`、受領値のままの`live_session_id`、ローカル生成の`ai_segment_id`を分離する。SIP BYEには従来どおり元のSIP識別子を使う。内部IDとAI区間IDは、次通話で同じprovider session IDが返るmockでも再利用しない。APIのturn IDや断片IDを追加したものではない。

`transcript_fragments`は既存の最大100件のringを独立したsnapshotへコピーする。各断片は通話/AI区間/Live sessionの対応、話者（caller/assistant）、原文、`start_ms`/`end_ms`、セッション内の到着順`arrival_sequence`、`received_after_gate`を保持する。空白・繰り返しを削除せず、発話時刻順への並べ替えや、未知の時刻の補完もしない。時刻はprovider session相対で、到着時刻・実際の再生時刻ではない。`received_after_gate`はadapterが受信後にローカルgate状態を観測した値だけで、交代の成功時刻や人間区間の発話を証明しない。gate後に届くAI由来文字も元のAI区間に残し、人間の録音・文字起こしは追加しない。

`transcript_window`は受信数・保持数・未保持数を示す。未保持には上限超過のほか明示消去も含まれる。100件を超えた古い断片は残らず、全通話の完全な文字履歴ではない。旧`ai_late_text`は互換用の「保持中のAI区間の文字列一覧」であり、遅着判定ではない。CLI媒体結果は断片本文・PCM・キーを含めないが、incomingではRustの`reception_fields` snapshotを返す。

これはPoC内の情報欠落を減らす診断で、DB・再起動復元・保存期間管理・完成履歴UIの実装ではない。単回メモリの会話断片消去は[上記の操作](#live-transcript-ui)に限る。summaryは次着信で消え、再起動でも失われる。将来のRust側の保存責務や[PoC後のデータ計画](architecture.md#history)は変更しない。既存の公開終話→次着信検査で、元ringの変更がsnapshotへ伝わらないこと、次通話の内部ID/AI区間/断片が分離することを検査する。

### 実WebSocket経路のレビュー修正

独立点検では、実WSのJSON `null`によりreceiverだけが終了し、`active=true`・画面の模擬AI応対が残る状態を再現した。イベント本体と参照するsession/error/usageオブジェクトをadapter境界で検証し、不正値は既存のfault/gate経路へ渡す。正常な累積usageを先に受けた場合、その値も失わない。既存の実WS故障試験へ非オブジェクト・不正ネスト値を追加し、公開controlでは起動拒否の結果、応対中の媒体障害、gateとthread回収を検査する。

また、公開controlによる交代で旧AIの送信を保持し、gate後に失敗させると、一度成立した人側通話まで`media-fault`で終了することを再現した。active経路を閉じた原因と、閉じた後の旧送信・最終化の診断を分離した。active中のwire障害は引き続き通話をfault終了する一方、gate後の旧AI障害だけでは人側媒体を終了しない。旧送信の切断と不正な最終usageの回帰では、両方向の人側媒体・正常SIP BYEを維持し、AIの最終化は`finalization-unconfirmed`、診断はstatusと終話summaryの`ai_error`へ残す。後から正規の`session.closed`を確認できた場合まで、未確認と偽ることはしない。両指摘の回帰は修正前の失敗、修正後の成功を観測した。UIの配置・方式、D20の相談方針、実機・実APIの未達は変更していない。

D21差分の独立点検では、累積usageのJSON整数が`10**400`の場合に数値変換の`OverflowError`でreceiverだけが終了し、公開画面が模擬AI応対のまま残ることを再現した。数値検証の変換範囲超過を既存の`ValueError`故障へ正規化し、異常値で先行usageを更新しない。既存の不正イベント検査と公開Console検査へ追加し、故障終了・gate・receiver/finalizer/server/writerの回収、正常な最終usageの反映を確認する。

同点検では実WSの初回音声送信を80ms保留すると、次の待機frameが約0.35ms後に受信される境界も再現した。送信への進入時刻だけではこのburstを検出できないため、次の送信期限は送信完了後の時刻も基準とする。既存のstall回帰はmemoryと実WSの受信側時刻を使い、約20msのペース、PCM内容・順序・全frame数、滞留計数と500ms超過時のfaultを確認する。両指摘は修正前の回帰失敗と修正後の成功を観測した。画面配置・D21の採用方式・実API/実機の未達は変えず、今回も外部API接続は行っていない。

## 保持する未達と片付け

固定HGW、携帯Bluetooth、Windows/WSL2、実ヘッドセット、実OpenAI、Windowsワンパッケージ、完成バブル/履歴/用件一覧は未完成。初版要件は削らない。FAQ・簡単なサポート・メール通知・Shizuku-Duplex・ママ対応UXは第2フェーズ以降。本格的な安全性/プライバシー設計は動作PoC後で、この無認証ローカル試験画面を実データ・実回線へ使わない。

親が実画面を開く間だけconsoleを意図して起動する。各テストが作るAsterisk/Rust/Firefoxと一時プロファイルは終了時に片付ける。サーバー停止でそのworkspaceも削除する。再現runtimeは保持。固定版debのうち再現に使う6件（80,815,288 bytes）を`/home/user/_temp/DenwaMate/downloads/`へ移し、SHA-256 receiptを同`packages.json`へ保存した。使わないcargo/espeak/asterisk-configの取得debだけを削除し9,930,408 bytesを回収した。必要な挨拶fixtureは保持した。初期の保存診断ログと起動用consoleログは同`logs/`に置く。試験中のログは同`runs/`の一時workspace内に置き、失敗時は末尾をnative出力へ出す。成功試験で保存ログを更新して現候補を変えない。

2026-11-11のD29/D30文書反映時の整理確認：私有tempは約429MBで、主に再現runtime約345MBとdownload約84MB（Mobile分を含む）。`runs/`・`.sortie-env/runs/`・`builds/`に残った試験ファイルはなく、プロジェクト内に`__pycache__`/`.pyc`もなかった。process一覧でDenwaMate/Asterisk/Firefox/geckodriverに該当する残存試験processは見つからなかった。今回新規server・通話・ビルドは起動せず、不要と同定できる残存物もなかったため、再現に必要なruntime・download・ログ・過去画像は削除していない。追加した保管物は第15回相談画像の同一bytes一件である。
