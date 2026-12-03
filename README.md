# DenwaMate

**出られるときは自分で。出られないときは、AIが電話番。**

いつものスマホ番号はそのまま。DenwaMateは、あなたが出られなかった着信で相手の名前と用件を聞き、あとからブラウザーで読めるようにするAI受付です。

![スマホの着信が、声の波形を通って一枚の伝言になるイラスト](docs/images/denwamate-hero.jpg)

### 会議中に「明日の打ち合わせ、15時に変更できますか？」と電話が来たら

- **自分で出られるなら、いつもどおり。** 待受中も、先にスマホで出ればAIは応答しません。AIに任せるまでの時間は1〜60秒で選べます。
- **出られなければ、あとで用件を読む。** AIが伝言を預かります。会議が終わったら、受付履歴と会話の文字起こしを見て、どう返事をするか決められます。
- **今ひと言だけ返したいなら、文字で。** 代弁を選んだ通話では、「15時でお願いします」と入力して、その場でAIに返事を頼めます（OpenAI利用時）。

Windows PCとスマホはBluetoothで接続。追加のUSBドングルを使わず、Windows＋WSLの実機で着信受付と終話後の再待受を確認しています。

**配布予定：Windows版・Ubuntu版のインストーラーを準備中です。** AI受付には外部APIの利用料がかかります。

<details>
<summary>開発記録・設計資料・検証手順を読む</summary>

既存の会社電話・携帯番号に後付けし、短い電話受付を任せられる、OSS志向のAI電話番。

**2026-11-10時点：実Asterisk・Rust・ブラウザで、トーンと日本語合成発話の双方向音声・一貫操作を試せるローカルPoCを実装。製品・実回線・実AI受付は未完成。**

**2026-11-15追記**：本人は実サービス検証を禁止しておらず、ビジョン実現を優先して進めるよう訂正した。累積API上限も従前30から35米ドルへ変更した。追加35ではなく、全過去・未確定・未反映・新規分込みの累積上限である。以下の過去の停止・単回許可は当時の経緯であり、現在の一律禁止や試験ごとの新たな許可要件ではない。実行時は引当を保った累積評価、現行sourceと対象経路に合う計画・公式観測の照合、相手と音声経路、停止・回収を確認する。合成検査や実API接続の成立は、自然な受付・実聴取・製品完成の証明ではない。

2026-11-11追記：指定ChatGPTでユーザーが了承した[統合UX方針D25](docs/consultation-and-decisions.md#d25)を、以下の完成像と後続計画へ反映した。これは製品化の目標であり、公開LP・Windows配布・初期設定が実装済みという意味ではない。

**2026-11-25・現在の携帯自作方針**：[Windows標準stack上の自作通話接続部＋既存受付への最小接続](docs/mobile-phone-handoff.md)で、本人先行応答を保ち、未応答AI受付・単一保存・同一対象呼終話・次待受を目指す。途中交代は初版scope外、手動停止／安全割込み・既存PC会話は維持。Linux HCI、Phone Link、CallCenter、Sonar、専用スマホappや追加機器を必須にしない。正規APIと双方向電話媒体は未実証。[条件付き概算20〜40人日](docs/mobile-phone-handoff.md#effort)のうち、5〜10人日の接続実証へ着手する方針は本人承認済みだが、導入・権限・実通話・有料API等の包括許可ではない。旧案は[履歴](docs/mobile-phone-handoff.md#handoff)に保持し、今回の文書更新を実装・実機・配布の完成とはしない。

**2026-11-11当時の更新**：本人は過去分を含むLive＋Responses合計30米ドル内の必要な逐次試験と、ローカルWebUIからのキー保存を許可した。下の500円・単回許可だけの記述は当時の履歴であり今後の制約に戻さない。当時は過去5回の実費とResponsesの見込みが不明で、有料開始を安全側で停止した。[D36と台帳](docs/consultation-and-decisions.md#d36)。旧閲覧サーバーを保持し、新UIは別portで起動した。Dots本人手動開始・分離条件等も当時の記録であり、その後の操作許可や現行条件と区別する。

## 今回の成果と境界

- 指定のChatGPTへの当初相談と追加相談を踏まえて、構想と実装・検証の順序を保存した。
- **現在の携帯自作案では、まず別許可後の狭い非AI通話で対象呼制御と分離された双方向音声を実証し、その後に既存受付・保存へ結合する。途中交代を初版条件にしない。配布全検査や完成installerを初通話の開始条件へ集めず、製品完成条件は維持する。**
- 企画は条件付きGO、将来の技術検証方針はGO。現行要件での製品出荷はNO-GO（未検証）であり、出荷許可ではない。
- 旧依頼は文書と計画のみだったが、後続の実装依頼を受け、ローカルの実Asterisk・Rustと合成データによる部分PoCを追加した。この非課金PoC追加時点では新規電話契約・課金API・実回線・実顧客データは使っていない。[再現方法と実測](docs/poc-local.md)
- 旧計画相談[D10](docs/consultation-and-decisions.md#d10)、方式相談[D18](docs/consultation-and-decisions.md#d18)に加え、実画像2枚の相談も親側で同じ指定ChatGPTへ**送信済み・回答完了**。[採否・理由・反映・観測と残課題D19](docs/consultation-and-decisions.md#d19)を保存した。小さな実装・試験で承認待ちにせず、最終製品方式や実機成功と相談の助言を区別する。
- 非同期媒体の相談[D20](docs/consultation-and-decisions.md#d20)後、約4.27秒の恒常遅延を示して実画像付きで再相談し、[D21](docs/consultation-and-decisions.md#d21)で挨拶中の並行入力へ方式を修正。非課金Live契約mockと実Asterisk/Rust/SIPで局所的に測定する。実AI・相手の聴取・取得前の音声保全は証明していない。
- 固定電話SIP内線と携帯Bluetoothの両方を初版としたのは従来計画。既存固定電話機能・資料は保全するが、今回の携帯自作scope外であり、両方の成立を今回の初版条件にはしない。
- 2026-11-11の[第14回相談D29](docs/consultation-and-decisions.md#d29)、[第15回実画像評価D30](docs/consultation-and-decisions.md#d30)と[第20回](docs/consultation-and-decisions.md#d35)を反映。固定録音の有料反復よりDotsとの対話を優先し、同じKubuntuブラウザで本人が手動開始する開発試験手段とする。既存Local callerへ汎用PCMの二系統を追加したが、実PipeWire route・Dots接続・自然な受付は未検証で、実音声操作と新課金は未許可。[順序と未検証条件](docs/phase-1-plan.md#dots-test)
- 同日、本人が条件を確定して許可した電話なし実AI試験を既存UIから**一回だけ開始したが、受付成立は観測できなかった**。接続試行1回・経過5.076秒、`incoming-fault`・session終了未確認・usage/実費不明。私有PBX回収は確認したが対象channel終話は未確認で、再試行はしていない。[一回の失敗結果・原因の確度と境界](docs/browser-poc.md#live-single-result)。以下の非課金検査・画像・API接続0回という記述は、それぞれの過去の検査範囲に限る。
- その後、本人の**別の単回許可**で診断版の[追加一回](docs/browser-poc.md#live-second-result)を行った。WS確立・`session.started`・session終了`closed`を観測したが、ローカル開始区間で`incoming-fault`となり受付は未成立。usage 0.0でも総費用0とはしない。二つの許可は消費済みで、追加の有料試行はしない。初回結果を上書きせず、ローカルでの原因切り分けを続ける。
- その後の局所修正版を、本人の新しい別許可により[第3回一回](docs/browser-poc.md#live-third-result)だけ実行した。約60秒の時間停止・session終了・対象channel終話・PBX回収を確認したが、受付3項目は未取得で成功とはしない。usage 54.0は請求額の証明ではない。文字47件の件数は見える一方、当時の終了公開snapshotに本文がなく内容は確認できなかった。[第17回の相談](docs/consultation-and-decisions.md#d32)に従い、以後の同一Live通話では[会話文字の表示・単回保持と消去](docs/browser-poc.md#live-transcript-ui)を実装した。第3回を復元したものではない。別有料STTを追加したり、消費済み三許可でAPIを再開したりしない。

- 文字表示版の[第4回一回](docs/browser-poc.md#live-fourth-result)は別の本人許可で実行し、終話後も認識/生成文字を読めた。宣言訂正名「春野」に対して認識/復唱は「サルゴ」で、受付3項目は全未取得だった。認識差の原因・受付成功・聴取・実費は未確定のまま。第四許可も消費済みで、追加APIをせずResponses起動/提案経路を非課金で切り分ける。閲覧用UIserverはroot指示まで保持し、clear/reset/停止はしない。[第18回実画像助言と既存動作の再利用](docs/consultation-and-decisions.md#d33)

- 委譲観測版の[第5回一回](docs/browser-poc.md#live-fifth-result)は新しい別許可で実行し、実委譲1/Responses応答完了1を観測した。ただし完成更新提案0/受付3項目未取得で、固定音源から崩れた認識に対して聞き返す生成文字だった。追加API/強制更新へ進まず、まず既存ローカル入力経路の全発話・順序・長さ・等速を非課金で切り分ける。五許可は消費済み、第四/第五の本文閲覧serverはroot回収指示まで保持する。

## 読む順序

携帯着信の最新方式・責任境界・条件付き工数は、先に[Windows通話接続部の自作構想](docs/mobile-phone-handoff.md)を参照する。

1. [ビジョン・顧客・初版範囲](docs/vision-and-scope.md)
2. [構成と責務・通話フロー](docs/architecture.md)
3. [第1フェーズ実装計画・検証ゲート](docs/phase-1-plan.md)
4. [ChatGPT相談・提案の採否・反映](docs/consultation-and-decisions.md)
5. [資料・確認済み事実・未検証事項](docs/evidence-and-risks.md)

## 技術PoCと初版の完成像

従来の固定SIP・携帯Bluetooth両経路の[G1〜G4計画](docs/phase-1-plan.md#poc-complete)と検査事実は保持する。今回の携帯自作案は上記の接続実証から進め、旧交代G系を初版必須にしない。UI作り込み、完成installer、配布全検査は初回実証の開始条件ではないが、mock／合成PASSを実電話の成立とはしない。従来の模擬内線と人相当の模擬端点による部分試験も、実機の実証ではない。

Windowsへ分かりやすく導入し、AIは氏名・用件・折り返し先を短く確認して復唱し、用件を預かることを目指す。今回の携帯初版は本人先行応答・未応答後のAI受付・保存・対象終話・次待受であり、途中交代は含めない。既存の固定電話・PC側交代機能と資料は削除しない。

**完成体験の目標**は、一般の個人・零細事業者が、Webサイトから専門知識なしで自分のAI電話番を導入し、そのまま使い続けられること。公開LPで価値・仕組み・OSSとしての透明性・動作要件を知る → Windows配布を入手・導入する → 回線・本人のOpenAI API・挨拶・音声をウィザードで初期設定する → 実用WebUIで着信・会話・受付結果・履歴を扱う → 同じ操作体系で更新・再設定・診断へ進む、という一貫した導線にする。

WSL2・Asterisk・Rustの手動構築や知識を一般利用者に求めない目標と、必要な本人操作は別である。Windowsの権限確認・再起動・HGW設定・Bluetoothペアリングを省略したと偽らず案内する。公開サイトとAPIキー・通話履歴を扱うローカル管理は、用語・見た目・導線を共有しつつ**実行環境は分離**する。公開サイトだけで電話を制御する構想ではない。[統合UXと境界](docs/vision-and-scope.md#integrated-ux)・[PoC後の受入条件](docs/phase-1-plan.md#integrated-ux-acceptance)

この方針を理由に実媒体のない汎用UIや完成installerを先に作らない。今回の携帯案では接続実証→既存受付への結合→障害・連続受付→配布・更新・復旧を段階化し、旧G系の途中交代を開始条件にしない。

従来のPC交代案では、新規クラウド音声送信遮断とAI／人の履歴分離を保持する。今回の携帯案も既存の履歴分離・同意・安全停止を落とさず、人間応対中の録音・文字起こしを追加しない。[旧交代案と既存PC機能](docs/architecture.md#handoff)

追加の電話番号・転送・SIP電話サービス契約・追加hardwareを今回の携帯自作案の前提にしない。ただし既存の電話契約、常時稼働PC、インターネット、本人のOpenAI API利用環境は別に必要。「新契約を前提にしない」は「無条件・費用ゼロ」ではない。

**第2フェーズ以降**は、FAQ・簡単なサポート・メール通知・Shizuku-Duplexローカル対応・ママ対応UX。本人が先行を選んだママ対応UXは、声を出さず非公開短文で同じ通話のAIへ代弁を任せる構想。画面等の細部は相談側の提案で、未提示の受入基準を確定しない。非課金fixtureでは部分実装を検査済みだが、実APIでの安全な音声制御・取消後の復帰・実聴取は未検証である。上記の現在の許可と条件に従って実サービス検証を進め、検証前に実用可能とは扱わない。初版必須のWindowsワンパッケージ導入やWebUI自体を後送りする意味ではない。[後続一覧F10〜F13](docs/vision-and-scope.md)・[補記の根拠D17](docs/consultation-and-decisions.md#d17)

長期には、個人も自分の電話番を持ち、電話に出にくい人・電話が苦手な人の参加手段を広げることを目指す。テキスト代理発話等を初版へ追加する意味ではない。導入・HGW設定支援・保守による収益化は未検証の仮説で、価格・本体無料・支払意思は未決定。[長期ビジョンと事業仮説](docs/vision-and-scope.md#long-term)

## 要求との対応

| 現在の要求 | 主な成果・記録 | 到達と残る境界 |
| --- | --- | --- |
| R1 | [ローカル通話](docs/poc-local.md)、[ブラウザ音声](docs/browser-poc.md)、[計画](docs/phase-1-plan.md) | 文書から実装・試験へ進んだが、実機/実AIを含む技術PoC全体は未達。本格的な安全性対応は後段 |
| R2 | [初版範囲](docs/vision-and-scope.md)、[構成](docs/architecture.md) | 既存番号・追加電話契約不要・Windows導入を目指す。固定側資産は保持し今回の携帯自作scopeと区別。ローカル部分成立を製品完成へ読み替えない |
| R3 | [方式D18](docs/consultation-and-decisions.md#d18)、[画像D19](docs/consultation-and-decisions.md#d19)、[非同期D20](docs/consultation-and-decisions.md#d20) | 指定ChatGPTへ親が実相談。採否・理由・変更・観測/未検証を保存。小さな実装で承認待ちにしない |
| R4 | [実画面画像と相談反映](docs/browser-poc.md)、[後続範囲](docs/vision-and-scope.md) | 指定ChatGPTへの実画像相談は完了。反映後の画像も作成・直接点検。F10〜F13・長期/収益仮説は初版へ混ぜない |
| R5 | [実行と片付け](docs/browser-poc.md) | 指定私有領域を使用。試験プロセス/中間物を解放し、再現runtimeと必要キャッシュを保持 |
| R6 | [到達と未達](docs/browser-poc.md)、[検証ゲート](docs/phase-1-plan.md) | 同じMissionの累積枠内で実装・修正・検証を続行。機器/API未許可や画像橋渡しを達成済みにしない |
| R7 | [統合UX](docs/vision-and-scope.md#integrated-ux)、[責務分離](docs/architecture.md#ux-boundaries)、[受入条件](docs/phase-1-plan.md#integrated-ux-acceptance)、[了承記録D25](docs/consultation-and-decisions.md#d25) | 公開LPからWindows導入・初期設定・日常利用・更新までを後続計画へ反映。環境分離と本人操作を明示し、実装済み・UX検証済みにはしない |
| R8 | [実AIの単回条件](docs/browser-poc.md#api-setup)、[公式照合D28](docs/consultation-and-decisions.md#d28) | Live＋Responses合計500円以内で計画。予算選択だけでは開始せず、本人条件・許可が必要。時間/usage停止は厳密な金額保証ではない |
| R9 | [ローカル設定・単回runner](docs/browser-poc.md#api-setup)、[第12回D27](docs/consultation-and-decisions.md#d27) | UI入力から既存runnerまで非課金で検査済み。一般利用者へkey-file/envを要求しない。実API認証は未検証 |
| R10 | [本人条件](docs/hardware-trials.md#trial-conditions) | 本人への質問は一度に一つ。秘密キーやSIPパスワードをチャットへ貼らせない |
| R11 | [Dotsの試験計画](docs/phase-1-plan.md#dots-test)、[接続・停止・復旧](docs/hardware-trials.md#dots-bridge)、[再相談D29](docs/consultation-and-decisions.md#d29) | 添付2画像と指定Chat原相談を参照して実相談済み。汎用二方向音声を候補とし、Dots対応を出荷条件や人間との実通話の証明にしない。通話・経路・仮想マイク選択は未検証 |

## 文書の検査

`/home/user`から次を実施する。Python 3標準ライブラリのみで、ネットワーク・API・電話機器へは接続しない。

```sh
python3 _dev/DenwaMate-mama-ux/tools/check_documents.py
```

検査対象は文書構成、相対リンクと明示アンカー、指定されたDenwaMate原結果領域への絶対リンクの存在、要求対応表R1〜R11、範囲表、決定ID D01〜D39と検証ゲートの参照整合性、追加相談の現在状態・PoC優先区分・統合UX・Dots試験計画の必須記述。原結果の本文・全文の意味的な整合性や製品の実現性・法令適合・性能を証明するものではない。
この既存検査は固定の旧文書／成果物一覧も照合する。追加文書や実行管理ファイルとの不一致が出た場合も、失敗をPASSに読み替えず報告し、検査sourceや保持資産を無断で変更・削除しない。

## ローカルPoCを再現する

本人がWindows/WSL2で試すための準備、過去費用観測の引継ぎ手順と、まだ実行できない実電話・実AIの境界は[Windows試験の手引き](docs/windows-poc.md)を参照。引継ぎは有料開始の許可ではなく、製品インストーラーや実機合格でもない。

Ubuntu 26.04 amd64では、未導入なら私有領域に依存物を展開し、`/home/user`から検査する。既存の私有runtimeは再利用する。詳細・停止方法・制約・実測は[ローカルPoC](docs/poc-local.md)。

```sh
sh _dev/DenwaMate/tools/setup_poc.sh
python3 _dev/DenwaMate/tools/check_documents.py
python3 _dev/DenwaMate/tools/check_poc.py
```

統合入口`check_poc.py`がVoice契約・公開Console・実Firefox/AudioWorklet検査も順に呼び、失敗を終了コードへ反映する。個別診断レシピは[検証説明](docs/browser-poc.md)に記載する。

本人が操作するには、次を起動し <http://127.0.0.1:8765/> を開く。停止はCtrl-C。Pythonの既存`websockets` 15.0.1を使用し、ブラウザ試験は既存Firefox 154.0/geckodriver 0.37.1を使用する。新規インストールはしていない。

```sh
python3 _dev/DenwaMate/tools/poc_server.py --port 8765
```

「模擬着信を開始」→「合成音声を準備」→「人相当へ模擬交代」→「終話」で、マイク許可・APIキーなしに試せる。受付例は架空テキストで音声認識ではない。[操作手順・画面・実測と限界](docs/browser-poc.md)

試験素材を「日本語合成発話」にすると、固定合成発話を含む同じ媒体経路で試せる。人相当への交代後も**聴取未確認**を明示し、音量0はこのブラウザから音を出さない意味。認識・意味理解・自然会話の試験ではない。[実機前の読み取り専用診断と試験準備](docs/hardware-trials.md)

OpenAI利用・実機・実回線の試験は別途、対象・予算・利用の許可が必要。工数・発売日・全機種互換・API特典内での無課金運用は約束しない。

既定は非課金mock。本人が実API試験を許可する場合、同じローカル画面の「AI接続・試験設定」からキーと条件を入力できる。確認は通信せず、別の明示開始で既存の単回incoming runnerを呼ぶ。「電話なしの日本語音声試験」を明示選択すると、私有Local channelへ架空の録音を一回送れる。返答の再生はマイク・人への交代とは別で、固定入力では適応会話や人の聴取を証明できない。キーのファイル保存や環境変数設定は一般利用者の手順ではない。上記の実接続要求一回とは別に、既存の非課金検査は架空キー/local connectorのみで実API接続0回だった。LiveとResponses合計500円以内で計画し、時間/usage停止を金額上限の保証にしない。消費済みの単回許可から追加試験はしない。[操作・範囲と未達](docs/browser-poc.md#api-setup)

開発用の単回CLI `live_trial.py`は、fixture送受信に加え`--media sip`で実Asterisk/Rustの合成loopback SIP媒体も使える。既定dry-run、実行には本人が指定した全条件と明示liveが必要。今回の媒体検査は注入したlocal WebSocketだけで、実API・HGW・携帯・人の聴取は未検証。[同runnerの媒体経路と停止条件](docs/browser-poc.md)

携帯側は同一配布版の実`chan_mobile.so`を別の私有領域へ準備し、非ロードでpackage/source・ABI marker・symbolを照合する。Mobile着信専用設定と、正規化イベントによる共通媒体の停止境界を追加したが、実moduleのロード・HFP/SCO・実携帯通話は行っていない。[準備recipe・取得hash・限界](docs/hardware-trials.md)・[第6回相談の採否](docs/consultation-and-decisions.md#d22)

別の`incoming_trial.py`は合成SIP callerを生成せず、実AMIのchannel uniqueidとAudioSocket UUIDを照合して一回の着信を受ける。既定dry-run、明示`--accept`でもAIはローカルmockのみ。今回の実媒体検査はtechnology=`Local`で、Mobile専用contextへの設定接続コードはあるが、実Mobile/HFP成立ではない。[単回受入・対象限定終話・Local検査](docs/hardware-trials.md#incoming)

第9回相談[D26](docs/consultation-and-decisions.md#d26)に基づく`live_trial.py --media incoming`の専用ブラウザhostは、キー/API起動設定を受けず、同じ着信の人側を操作する。後から追加した設定パネルは[別途明示された単回入口](docs/browser-poc.md#api-setup)であり、このCLI専用hostとは区別する。架空キー・local WS connectorを使う[実Firefox画像と一貫経路](docs/browser-poc.md#incoming-live-browser)は実API・実マイク・聴取の成功ではない。

Mobile profileでは検証済み分離moduleを今回の私有`astmoddir`へ配置するコードも追加した。共有runtimeは上書きせず、現行`noload`と将来用の別有効化設定を分ける。今回module load/dlopen/HCI/scan/pair/connectは行わない。配置済みは実Mobile/HFP成立ではない。[配置と非ロード検査](docs/hardware-trials.md#incoming)

既存`live_trial.py --media incoming`も同じ受入へ接続する準備を追加した。Liveの全必須条件・明示キー供給・単回/時間/usage停止と終了未確認の区別を保持し、今回は注入local WSのみで検査する。実API接続・課金を許可したものではない。

同じ着信から[模擬backend提案→Rust受付状態→ブラウザ交代](docs/browser-poc.md#incoming-reception)を試せる。第7回相談の方針と限界は[D23](docs/consultation-and-decisions.md#d23)に記録。実API/HGW/HFP・会話理解・聴取は未検証。

固定側も`--technology PJSIP`で同じ受入へ接続する。既存loopback profileとの互換を残しつつ、登録先・client URI・SIP/RTP側アドレス等を明示profileから指定できる。`--accept`等の実行時は指定先への登録が始まるため、実機の対象・許可なしに実行しない。別々のloopbackアドレスのlocal registrarで登録から日本語双方向・交代・終話まで確認したが、**実HGW/実API・Windows/HFP・人の聴取は未検証**。実機対応の残コードと必要情報は[固定側の接続と限界](docs/hardware-trials.md#incoming)に記す。

</details>
