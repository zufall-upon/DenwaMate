# 資料・確認状態・未検証リスク

確認基準日：2026-11-10。以下の確認は公開資料の閲覧であり、API・機器・回線での動作実証ではない。

2026-11-15の本人選択でAPI上限は全過去・未確定・未反映・新規分込み累積35米ドルとなった。[第21回と30米ドル台帳D36](consultation-and-decisions.md#d36)と以下の500円・単回制限は当時の記録。未知・未反映の費用をゼロにせず、過去の個別記録と実機・実会話の未検証を保つ。

2026-11-12：第23回P1に従う[本人照合の転記・見込み計画](consultation-and-decisions.md#d40)を架空データで追加。本人転記は提供元の認証済み実費ではなく、公式費用画面の表示遅れ、組織/projectの範囲、個別試行の包含、進行中処理と異なる課金条件は別途確認を要する。今回実費や実キーは取得しておらず、実API・Dots・自然対話・聴取・実機は試験していない。単回出力制限と時間停止は総delegationや厳密な請求上限を保証しない。未完了・終了未確認の自動復旧も未実装。

資料確認の記述は初回文書化時の記録を継承している。今回の優先順位更新では、新しい本格的な安全性調査や外部資料の再取得は行わない。**技術PoCを最優先にし、接続・双方向音声・応答・終話・最小AI受付・最小の人への交代を先に確かめる。本格的なセキュリティ／プライバシー・権利・接続適合性対応は動作PoC後。** 以下の未確認事項をPoC開始前にすべて解決する必要はない。[計画とPoC完了条件](phase-1-plan.md#poc-complete)

## 状態の読み方

- **資料確認**：記載された範囲の一次資料を読めた。製品で使える保証ではない。
- **相談由来**：指定ChatGPTの既存回答に含まれた。今回の独立した実測ではない。
- **設計案**：採用・比較する方法。記述だけでは実装・実証の根拠にならない。ローカル部分試験は[poc-local.md](poc-local.md)に分離する。
- **未検証／要確認**：根拠・実機・規約・機関判断等がまだ足りない。

2026-11-11追記：本人の後続許可に基づく電話なし実API接続要求を既存UIで一回だけ行ったが、受付成立は観測できなかった。[実結果と原因の確度](browser-poc.md#live-single-result)・[本人条件と採否](consultation-and-decisions.md#live-single-followup)。以下の「APIは呼んでいない」等は、当該資料照合・準備/非課金検査を行った時点の記録であり、後続の接続要求一回を否定しない。実AI受付成功・実機検証・法的判断には格上げしない。

同日の後続の別許可で、診断版の[追加一回](browser-poc.md#live-second-result)を行った。WS確立・session.start送信・session.started受信とsession終了`closed`を観測した一方、公開call/受付は成立せず`incoming-fault`。usage 0.0は最終usage完全性やLive＋Responsesの請求0を保証せず、実費は不明である。追加分の500円以内計画と初回の不明な費用を分け、二つの単回許可はともに消費済み。以下の初回記述は初回のまま保持し、追加観測を遡及適用しない。

後続の架空connector/loopbackでは、接続前1.5秒とstarted応答1.1秒を分けた条件で、私有Local callerの無通信timeoutによる同型の失敗を再現し、電話なしfixtureだけを局所修正した。[再現・回帰・限界](browser-poc.md#live-second-result)。元の実API失敗が同じ原因だったことや、実AI受付・請求・機器・聴取の成功を証明するものではない。

その修正版を本人の新しい別許可で[第3回一回](browser-poc.md#live-third-result)だけ実行し、総60.101秒の時間停止・session終了・対象channel終話・私有PBX回収を確認した。usage 54.0は実費やResponsesを含む最終usage完全性の証明ではなく、三回それぞれの500円以内計画を厳密な総請求保証にしない。音声入力/転送とAI音声受信が進んでも受付3項目は未取得。文字47件という件数だけで内容/理解/返答品質を判定せず、終了公開snapshotに本文がなく既存公開経路から確認できなかった不足を保持する。別有料STTや実マイクの許可を推定せず、文字表示の重要UXは指定Chat相談対象とする。三つの許可は消費済みで自動再試行しない。

第18回実画像評価の助言を既実装/既検査へ[再利用](consultation-and-decisions.md#d33)した後、本人の新しい別許可で[第4回一回](browser-poc.md#live-fourth-result)を行った。60.099秒で時間停止/session終了/対象終話/PBX回収を確認し、終話後も56件の公開認識/生成文字を本人が読めるようにした。宣言訂正名「春野」に対し公開文字は「サルゴ」で、受付3項目は未取得。TTS発音/媒体/provider認識の原因を決めず、Responses設定表示だけで提案到達を断定しない。usage54.0は両APIの最終合算請求を証明しない。第四許可も消費済みで追加APIなし。閲覧用UIserverはroot指示まで保持し、元三結果と第三本文復元不可を上書きしない。

第19回局所是正候補の正式検査/独立Review後、別の本人許可による[第5回](browser-poc.md#live-fifth-result)で初めて実委譲1/Responses応答完了1を観測した。ただし完成functioncall0、受付3項目未取得で、caller認識文字は固定音源と大きく異なりAIは聞き返していた。これは実委譲の一観測で受付能力・音声聴取・費用の合格ではない。提案0をRust/receipt障害と決めず、ローカル媒体の全長/順序/等速を確認する。第五のusage54.0も最終合算請求の保証でなく、五許可は全消費済み。両閲覧serverを保持し、旧4結果/第三本文復元不可を上書きしない。

続く[非課金の全長照合](browser-poc.md#local-input-fidelity)では、既存phone-free→Asterisk/Rust→adapter→loopback WSのcaller全31,520 sampleが、変換前は元PCM、復号後は既定μlaw round-tripと完全一致した。197 frame/送信span3.939998秒で大きな速度差や内部欠損は再現せず、当時runtime/UI/音源は無変更。このlocal条件は過去の実provider受領・TTSの発音品質や誤認原因を証明しない。[未送信の材料](consultation-and-decisions.md#input-material-consultation)は履歴として残し、後に取得済みの[第20回](consultation-and-decisions.md#d35)に従ってDots向け外部PCM境界を準備する。

<a id="s1"></a>
## S1：OpenAI ProのAPI特典 — 資料確認

<https://help.openai.com/ja-jp/articles/20001626-api-credits-benefit-for-eligible-chatgpt-subscriptions>

今回再閲覧した公式ヘルプは、対象ProプランのAPI特典、開始から7日以上等の有効化条件、一つのリンク先API組織、月次付与と失効、GPT-Live/Realtimeへの適用、モデル・レート制限、将来変更の可能性を説明している。Pro 100は請求期間全体で$100、初回は日割りの場合がある。

個々の対象条件・国での提供・有効化・付与・実費は未確認。購入済み残高があれば無料残高後もAPI利用が続く場合があり、「特典だけ利用なら絶対課金されない」としない。確認のために請求画面を操作したり特典を有効化したりはしていない。

<a id="s2"></a>
## S2：GPT-Liveの先行挨拶・会話文字列 — 資料確認

<https://developers.openai.com/api/docs/guides/live-conversations>

`Greet before the caller speaks`は、初期のdeveloper指示と`session.commentary.append`の手順を案内する一方、モデルが発声・逐語再生する保証はないと説明する。確認済みクリップをアプリで再生する案も記載されている。

`session.input_transcript.delta` / `session.output_transcript.delta`には断片とセッション内時刻があり、同時発話のバブル表示に使える。ターン確定やitem IDのない断片をUI側で扱う必要がある。文字イベントは音声再生確認の代用ではない。

モデル、SDK、音声形式、停止手順は実装時点の公式仕様で版を固定し再確認する。この資料照合時点ではAPIを呼んでいない。

2026-11-11、[Live WebSocket guide](https://developers.openai.com/api/docs/guides/voice-websockets?api=live)、上記sessions guide、[Live referenceのConnect](https://developers.openai.com/api/reference/resources/live)をtransport準備のため再取得した。固定WSS URL・queryなし・Bearer Auth・`session.start`/`session.started`・PCMU/8k・累積usage・`session.closed`の既存契約を照合した。実APIの認証や接続は行っていない。guide併載のRealtime接続手順はLiveへ転用していない。今回価格・特典・課金残高を再確認した意味でもない。

同日の単回実行直前、rootは同guide（`?api=live`）とlive-conversations、`gpt-live-1`/`gpt-6-luna`のmodel頁、voice/backend別計上のguideを最終照合したという引継ぎを利用した。固定WSS・`session.start`→`session.started`・PCMU/8k、`harema`・累積usage・`session.closed`を対象にした。これは本人のAPI認証/モデル利用可否の実証ではない。単回後の公開結果は接続試行1回と最終化未確認に留まり、実AIの理解/返答/構造化受付・人の聴取は観測できなかった。

後続の[第16回相談D31](consultation-and-decisions.md#d31)により、将来の開始区間の固定分類・段階時間を非課金の架空connector/loopbackで検査する。実環境の接続成否や上記単回失敗の原因、最終usage・実費を遡って確定する証拠ではない。

<a id="s3"></a>
## S3：Asteriskのライセンス — 資料確認

<https://docs.asterisk.org/About-the-Project/License-Information/>

AsteriskはGPLv2。公式説明はAMI/AGI/ARI外部アプリのライセンスについて許諾を記載している。ただし本体同梱、改変、ロードするモジュール、依存物、音声素材、商標等は別途確認する。外部アプリの分離だけで配布義務全体が解決するとはしない。DenwaMateのLICENSEは未選定のため、適当なライセンスファイルを置いて決定済みにしていない。

<a id="s4"></a>
## S4：chan_mobileの保守状態 — 一次発言確認

<https://community.asterisk.org/t/chan-mobile-module/113211>

2026-06-11のjcolpの投稿は`community supported with no active maintainer`。2026-06-14の同氏の補足は`It is in the tree`、support levelは`extended`、deprecation listにはないと説明する。

スレッドには「本体ツリー外」という別投稿もあるが後続で訂正されているため、それを製品計画の事実に採用しない。Asterisk本体が成熟していることからchan_mobileの保守や現行スマホ互換を推定しない。現時点の採用版での状況と、長期保守の担当はなお要確認。

<a id="s5"></a>
## S5：WSL2のUSB機器転送 — 資料確認

<https://learn.microsoft.com/ja-jp/windows/wsl/connect-usb>

usbipd-win経由のUSB転送、権限・カーネル条件、WSLへ接続中のデバイスをWindows側では利用できないことを今回確認した。一般USBガイドであり、Bluetooth HFPの自動応答・音声やchan_mobileの動作保証ではない。専用アダプター、カーネルドライバー、ヘッドセット共存は未検証。

<a id="s6"></a>
## S6：WSLのsystemdと常駐 — 相談由来・採用版で再確認

<https://learn.microsoft.com/en-us/windows/wsl/systemd>

既存相談は「systemdサービスだけでWSLインスタンスが稼働維持されるとは限らない」と指摘している。今回このページを再取得しての確認はしていない。G6でWindows起動・ログアウト・更新後の常駐方式と復旧を実証する。WSLを使うだけでWindows常駐問題が解決済みとはしない。

<a id="s7"></a>
## S7：ひかり電話の接続・配布適合性 — 資料確認、適用未確認

<https://www.ntt-east.co.jp/tekigou/s_gaiyou.html>

今回の通常取得では文字化けしたため、同URLを標準Pythonで取得しcp932として読み直した。ページはソフトフォンのベンダーによる配布前適合検査と、IP-PBX構内IP電話機に付属するソフトウェア等の扱いを説明する。図による分類もあるため、文章だけでDenwaMateが対象外と判断しない。

DenwaMateの実際の構成、WSL2上のAsterisk、配布パッケージ、接続先機器がどの扱いになるかは未照会・未確定。NTT東日本の制度説明を西日本や他事業者の全条件へ拡張しない。HGW内線機能の存在と製品の接続・配布適合は別問題。

<a id="s8"></a>
## S8：価格・API規約・データ保持 — 用途ごとに確認時期を分離

- 価格：<https://developers.openai.com/api/docs/pricing>
- API規約：<https://openai.com/policies/services-agreement/>
- クレジット：<https://openai.com/policies/service-credit-terms/>
- データ保持：<https://developers.openai.com/api/docs/guides/your-data>

これらは今後の確認先として挙げるもので、今回各ページ全文の再確認はしていない。既存相談はGPT-Liveの基本音声料金を$0.05/分と述べたが、バックエンド等は別であり、この文書では見積単価として固定しない。将来のAPI試験利用時に接続仕様・モデル・価格と本人の予算を確認し、実測で総額を決める。個人情報方針、保持条件、顧客向け特典運用や規約の本格整理は動作PoC後のG5・G7へ回す。

顧客のキーを預かるホスト型サービスに拡張しない。PoCでは架空・合成データを使い、無断のAPI利用はしない。動作PoC後の製品化では、本人運用でも規約確認が必要。クラウドへ音声・文字を送る以上、ローカル履歴保存や`store: false`だけで全データ非保持と断定しない。個人情報関連の適用法・告知・同意・委託等は運用に即して専門確認する。

単回試験直前のroot最終照合では、[gpt-live-1](https://developers.openai.com/api/docs/models/gpt-live-1)は$0.05/分を秒単位で請求しbackendは別計上、[gpt-6-luna](https://developers.openai.com/api/docs/models/gpt-6-luna)は通常input $0.10・cached input $0.01・output $0.50/100万token、cache writes $0.125等の条件別加算もあると確認した引継ぎを利用する。本人の選択をguide例の別backendへ変更していない。これらを将来の固定価格、通貨換算/総請求の証拠にはしない。本人の500円以内計画は維持するが、経過/usage各60秒の停止要求は厳密な請求上限ではない。今回の結果は`usage_seconds=null`・session終了未確認で、Responsesを含む最終usageの完全性と実費は不明。接続失敗や5.076秒という総経過だけで無課金としない。

<a id="s9"></a>
## S9：Shizuku-Duplex — 公式発表確認、ローカル利用は未確認

<https://shizuku.ai/blog/1/>

2026-11-08の公式発表を今回再閲覧。日本語Full-Duplexの仕組み、TensorRT/Triton最適化、提供者の独自評価が説明されている。公表された性能値は電話回線・DenwaMate・手元GPUでの計測ではない。

閲覧した記事から取得可能な公開重み・配布ライセンス・商用条件・必要機材を確定できていない。「非公開と証明済み」ではなく「今回取得・条件を確認できていない」。将来の候補として残すが、初版・発売日・AMD/Windows対応の依存先にしない。

<a id="s10"></a>
## S10：追加相談と長期構想 — 親の取得記録を継承、実証ではない

指定ChatGPT会話 <https://chatgpt.com/c/6af2f0c3-73f0-83e8-a112-4ba11590f150> へ親が2026-11-10に追加相談を送信し、表題「DenwaMate 第1フェーズ計画・独立評価」の回答完了を観測したという引継ぎ記録を用いる。回答は「条件付きGO（計画保存可）」、技術的成立と出荷可能性は未証明。提示要約への助言であり、文書全文や今回の修正候補への外部レビューではない。今回再送・再閲覧はしていない。[D10](consultation-and-decisions.md#d10)

親が同じ会話で追加閲覧した個人の電話番・アクセシビリティの構想と、導入・HGW設定支援・保守等の収益案を長期の価値・事業仮説として保存する。ユーザー発言の趣旨と相談上の提案を整理したもので、新しい初版必須機能・決定価格・支払意思の証拠ではない。[長期ビジョン](vision-and-scope.md#long-term)・[採否D15](consultation-and-decisions.md#d15)

追加相談による詳細な交代時の送信遮断・履歴境界の提案はD13・D14に保持し、最新ユーザー指示により動作PoC後の設計課題とする。指示の原文と順序変更は[D16](consultation-and-decisions.md#d16)に記録する。

## 未検証リスクと検証先

| リスク | 現在の状態 | 次に確かめること | 対応ゲート |
| --- | --- | --- | --- |
| 初期顧客の需要 | 仮説 | 対象者の電話件数、取り損ね、支払意思、導入負担 | PoC後の事業検証・G7 |
| 固定SIPの互換性 | 未検証 | まず対象HGWで登録・応答・双方向媒体・終話。競合・復旧の詳細は後 | 最小動作G2、詳細はPoC後のG7 |
| 携帯Bluetooth | 最大の技術的不確実性 | まずHFP役割、自動応答・双方向音声・終話。再接続・対応機種拡大は後 | 最小動作G2、詳細はPoC後のG7 |
| Windowsとの機器共存 | 未検証 | 最小交代経路を先に試し、ヘッドセット競合・復帰の詳細を後で確認 | 最小動作G2・G4、詳細はPoC後のG6・G7 |
| AI受付品質・先行挨拶 | 公式機能あり、製品で未検証 | 先行挨拶・短い受付を先に通し、割り込み等の品質評価を後で実施 | 最小動作G3、詳細はPoC後のG7 |
| 人への交代 | 第一案のみ | まずAI発話停止・接続維持・人の双方向音声。送信遮断等の詳細は後 | 最小動作G4、本格検証はPoC後のG5・G7 |
| 常駐・長時間安定 | 未検証 | WSL起動維持、電源・通信断、更新、復帰、長時間負荷 | G6・G7 |
| 利用量・費用 | 未実測 | 試験時の価格・本人予算と停止手段。特典運用・製品上限は後で精査 | 最小試験G0・G3、本格対応はPoC後のG7 |
| 保存と個人情報 | 設計案、未検証 | 閲覧制御、利用目的、保存期間、削除、クラウド保持 | 動作PoC後のG5・G7 |
| 配布権利・接続適合性 | 適用未確定 | 構成ごとの義務・事業者判断・手続 | 動作PoC後のG7、公開前に解決 |
| ローカル音声AI | 候補のみ | 重み・条件・必要機材・電話品質 | 第2フェーズ以降 |

実機ログ、性能測定、適合証明、顧客試用結果はまだない。文書検査のPASSをこれらの合格として引用しない。
