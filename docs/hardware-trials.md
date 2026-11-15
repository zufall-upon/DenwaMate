# 実機・実AI前の読み取り専用診断と試験準備

基準日：2026-11-10。更新日：2026-11-11。検出可能な前提と、実通話・互換性・許可を分ける。インストーラーや本格的な安全性設計をPoCの前提に追加しない。

2026-11-15の本人選択でAPI上限は全過去・未確定・未反映・新規分込み累積35米ドルとなった。[D36](consultation-and-decisions.md#d36)の30米ドル、後掲の「未許可」「500円一回」は当時の履歴。Dots手動開始と対象ブラウザ専用二経路・所有分復旧の許可を保持し、実経路・手動開始は未確認。物理mic/PC全体/既定device/他アプリ変更は対象外。

## 現環境の観測

```sh
python3 _dev/DenwaMate/tools/probe_readiness.py
```

この診断はplatform、kernel release、`/sys/class/bluetooth`のcontroller数、`/dev/snd`の存在、BlueZ/usbipd CLIと私有`chan_mobile.so`の有無だけを読む。Bluetoothのscan/pair、音声デバイスopen、SIP接続、Windowsコマンド起動、APIキー探索、外部通信は行わない。デバイス名・MAC・シリアルを収集しない。

今回の観測はLinux `7.0.0-43-generic`、WSL2を観測せず、Bluetooth controller 1、音声device directoryあり、BlueZ CLIあり、私有Asteriskの`chan_mobile.so`なし、usbipd CLIなしだった。**Bluetooth機器が全くないとは言わない。一方、検出1台はスマホ通話・SCO・WSL共有・専用adapter・本人の試験許可の証拠でもない。** 診断の意味を確認する2試験は、全部存在しても未試験を合格へ上げないこと、欠けても固定/携帯双方の要件を消さないことを検査する。実際の機器互換性の試験ではない。

`mobile_adapter.py`は外部から渡された正規化イベントだけを`disconnected → idle → ringing → answered → audio-connected`等へ変換する小さな状態境界。切断と再接続で世代を分け、順序不正を拒否する。local fixtureだけで検査し、Bluetooth/HFPの検出・pairing・通話・音声接続を行わない。`probe_readiness.py`の観測も、これらのイベントの事実や機器互換・試験許可へ昇格しない。

### 対象版chan_mobileの非ロード準備（D22）

既存Asteriskと同一のUbuntu 26.04 amd64配布版`1:22.5.2~dfsg+~cs6.15.60671435-1`の`asterisk-mobile`を使用する。取得前に既存module/同版packageを確認し、同版binaryが得られたためsourceビルド・不足開発依存の追加・本体差替えは行わなかった。次は明示した不足assetのHTTPS取得と、取得済みassetのoffline再抽出である。どちらもmoduleロード・Asterisk起動・Bluetooth操作をしない。

```sh
python3 _dev/DenwaMate/tools/setup_mobile.py --fetch
python3 _dev/DenwaMate/tools/setup_mobile.py
python3 -B _dev/DenwaMate/tools/check_mobile_boundary.py MobileStaticTests
```

取得物は`/home/user/_temp/DenwaMate/downloads/mobile/`、module・対応source抜粋/packaging・license・receiptと架空profileは`/home/user/_temp/DenwaMate/.sortie-env/mobile/`に分離する。`setup_poc.sh`や既存runtimeのmodule探索先は変えない。配布packageのsymlinkやinstall scriptは展開/実行せず、必要なregular memberだけを取り出す。中間全面source/build treeは作らず、再現に必要な約6MBのdownloadと約652KBの分離成果を残す。

`asterisk-mobile` .deb SHA-256は`b498bb79bd051d36e3c500bf36f6b7798f19e932d3c2c7d4f8f38903cc9c68a5`、取り出した`chan_mobile.so`は`b7cff1f07b15284abc84e4f1d60883a0798d6cf49cdf6eb76a8d40cf2e8c96af`。aptの同版metadataと固定hashを用い、HTTPSから対応`.dsc`/orig/debian tarを取得しchecksumを固定した。`.dsc`のPGP署名はこのrecipeで検証していない。Debian patchesに`chan_mobile`への変更は見つからず、packagingの`chan_mobile`有効化と`SAVED_ABI_HASH=1fb7f5c06d7a2052e38d021b3d8ca151`を照合した。

静的検査はmoduleと配布package内のバイト一致、既存Asterisk本体と元package内のバイト一致、ELF64/x86-64、ABI markerの既存本体/AudioSocket moduleとの一致、登録用を含む150個の強参照symbolとversionを既存本体・`libbluetooth.so.3`/`libc.so.6`のexportで照合する。依存実ファイルのhashもnative出力へ残す。**`ldd`・`dlopen`・module loadは行わず、これだけでABI実動作・load成功を証明しない。** moduleやtoolの存在だけで診断gateを成功へ上げない。読み取り専用診断には分離準備物の存在を別fieldとして加え、従来の`chan_mobile_module_present`は通常runtime探索先の存在だけという意味を保持する。

`mobile_profile.py`は明示adapter/phone ID・MAC・RFCOMM port・AudioSocket port・内部UUIDを検査し、`chan_mobile.conf`、着信専用`denwamate-mobile-in`の`s`→Answer→AudioSocket→Hangup、`modules.conf`を生成する。実MAC/スマホ情報の探索はしない。対象sourceは`chan_mobile.conf`を優先し、なければ旧`mobile.conf`を読む。SCO/HCIとdiscoveryがload時に動くため、架空設定でも**`autoload=no`/`noload=chan_mobile.so`**を指定し、実ロードは禁止のまま。既存loopback設定にも同じnoloadを明記する。発信Dial/SMSや自動起動CLIは生成しない。これは1つの準備済みPoC sessionへの設定接続点で、実Mobile着信や並行通話の実装・実証ではない。

`MobileCallBinding`は明示opt-inのprogrammatic境界で、既にある共通sessionの内部call ID・外部から渡す正規化`Mobile/...` channel ID・接続世代・媒体準備を照合する。当初は実イベントcollectorがなかった。現在も既存`Console.start_call`は合成loopback SIPの起動を保つが、別の実AMI着信入口は後述の`IncomingConsole`へ分離した。HFP/deviceイベントの取得・互換性は未検証のまま。binding後の正規化切断/終端入力は`binding.event`へ対応ID付きで渡す。元の`MobileEvents.event`は副作用なしの状態検査を保持し、それ自体は実媒体を制御しない。

bindingはBluetooth制御状態、最後に観測した通話状態、共通媒体の最終観測時刻、媒体状態、owner、停止理由/local gate確認を分け、携帯網の通話継続/終話・スマホ本体音声復帰は常に未確認とする。音声断はLive入出力をgateして非同期最終化し、Rustの`MEDIA_LOST`で両方向queueと固定挨拶を含む未再生音声を止める。gate応答がない場合は自分のlocal relayを停止して「gate未確認」を残す。通話/制御が続くことや正常な携帯網終話とは呼ばない。制御断は世代を進め、再接続だけでは旧call/mediaを復活させない。復帰にはID/世代一致と媒体準備済みの新sessionを要求し、交代後の旧AI再開はない。正規化channel終端時は共通engineの自分の資源を回収するが、それを実Mobile channelや携帯網終話の証拠にしない。

`check_mobile_boundary.py`の4媒体検査は実Asterisk/Rust/合成SIPへ正規化fixtureを投入し、元媒体正常時の交代準備失敗、媒体断、制御断、交代後/交代準備中の断、再接続、旧call/channel/世代の拒否、終了を扱う。Rustの追加検査は両方向queue破棄と再開不能を確認する。`check_poc.py`は静的/媒体の失敗を伝播する。**実moduleの静的検査と、合成sessionの媒体検査は別であり、chan_mobileを動かした通話ではない。** 実SCO/HFP・実AI・Windows/WSL2・人の聴取は未検証、PoC全体は未達のまま。[相談の採否](consultation-and-decisions.md#d22)

今回の初回正式統合は、新しい媒体検査のRust `READY`待ちで失敗した。元のエラー行を保持していなかったため、その1回の直接原因は確定できない。別の最小回帰で、旧reserve-close-bindへ占有済みTCP portを渡すと`Address already in use`で同じ起動失敗になることを再現した。ConsoleはRustへport 0を渡し、Rust自身が保持し続ける2つのlistenerの実portを`READY`後の`PORTS`行から受けてAsterisk設定へ使うよう修正した。従来の固定port CLIは`READY`だけという契約を保持する。起動失敗時のRust出力をエラーへ残し、失敗processのstdout pipeも閉じる。占有port回帰1件を追加し、携帯境界scriptは静的2・媒体4・起動1の計7件。修正後の対象2件は11.722秒で成功した。正式再実行はこの起動経路変更のためで、成功済み候補を理由なく反復したものではない。

独立点検で、旧世代のchannel終端が再接続後に観測済みの新通話を`idle`へ戻す問題と、固定挨拶完了のmonitorが媒体断後の表示を`mock-ai`へ上書きする競合を確認した。旧終端は自身の資源を回収するが、現在世代が異なれば共有の携帯通話状態を変更しない。挨拶完了は現call・状態・媒体の正常性を同じlock下で確認して更新し、交代失敗や人側切断の表示更新も媒体断と同期する。既存の再接続検査を、新世代の着信・媒体準備が旧終端に先行する順序へ拡張し、次sessionのbind成功まで確認した。固定挨拶中にbindする回帰を1件追加し、状態代入直前でmonitorを同期させ、媒体断との競合後も公開status・AI停止・Rust gateが一致することを確認する。両回帰は修正前に失敗し、修正後に成功した。携帯境界scriptは計8件になった。いずれも既存の実Asterisk/Rust/合成SIPによる境界検査で、実HFP/SCO・実Mobile channelの観測ではない。

`sip_registration.py`は明示profileから私有Asterisk設定を生成する。旧profileは127.0.0.1のままで、後述の明示接続設定も受ける。`check_registration.py`ではlocal registrarのREGISTER→401 challenge→digest認証→期限前の再REGISTER、登録contactへのINVITE、実RTP媒体・人相当交代・BYEを試す。誤資格情報の403、更新に応答しなくなったfixture自身の登録期限切れ、registrar切断、試験process停止も対象とする。期限切れ時の実HGWやAsterisk UIの状態を証明するものではない。直接模擬着信の回帰も保持し、これはHGW互換や実資格情報での成功ではない。

この登録処理は当初単独Rust検査だけに使われていた。後続では既存の`RegistrationProfile`と設定追記処理を再利用し、同じ共通AMI/UUID受付のPJSIP入口へ接続した。旧`write_profile`の戻り値・設定生成と登録更新/期限切れ検査は保持している。

<a id="incoming"></a>
## 合成SIPを生成しない単回着信受入

`incoming_trial.py`は新しいCLI/programmatic入口。既定はdry-runで、PBX・socket・adapterを作らず、指定profileも読まない。`--accept`は自分の私有Asteriskと共通Rust/ローカルWS mock AIを準備するが、callerを発信/生成しない。明示`--browser-port`でこの同じmock着信だけを127.0.0.1に公開できる。外部所有PBX、Mobile moduleロード、HFP操作や実API設定は追加していない。PJSIPは明示profileでloopback以外のSIP/RTPアドレスを指定でき、その実行時は指定先への登録と指定アドレスでの待受が生じる。AMI・AudioSocket・ブラウザはloopbackのままである。

```sh
python3 _dev/DenwaMate/tools/incoming_trial.py
python3 _dev/DenwaMate/tools/incoming_trial.py --accept --technology Local --wait-seconds 10 --max-elapsed 30
python3 -B _dev/DenwaMate/tools/check_incoming.py
```

2本目はcallerが別途来なければ`incoming-timeout`/exit 1となる。試験用callerを勝手に作ったり、正常な電話終話として扱ったりしない。受入準備後に`incoming-ready` JSONをflushして、technology、内部call ID、受入接続世代、自分のPBX PID/private config pathを通知する。secret・文字本文は出さない。`max-elapsed`は稼働監視の上限で、compile/起動・回収を含む厳密な総壁時計上限や課金上限ではない。Ctrl-C/SIGTERM/明示stopでも自分の資源を回収する。人側の準備/交代/終話は同じ`IncomingConsole.action`から扱う。このmock専用hostはLiveへ切り替えない。別の[ローカル設定パネル](browser-poc.md#api-setup)は既存Live runnerへ明示単回で接続し、明示選択時のみ私有Localの固定録音callerを起動する。実機入口ではない。

### 実イベントと音声UUIDの結合

共通の媒体/session準備・途中交代・結果snapshotをSIP caller生成/送受信/BYEから分離し、既存デモ/fixture/`live_trial.py`のSIPモードを保持した。新入口は実Asterisk 22.5.2のAMI `UserEvent`/`Getvar`/`Hangup`とAudioSocketを使う。AMIは127.0.0.1限定、起動したPBX PIDのlistener所有を確認してから接続する。receiver用権限にはoriginate/commandを与えず、Local検査専用の別accountだけがLocal fixtureを生成する。secretはowner-onlyの私有manager設定に置き、キー探索・ログ出力はしない。これは本番hardeningの完了を意味しない。

1. 内部call IDとAMI受入接続世代を一回分準備する。dialplanはチャネルごとに`${UUID()}`で**別の音声UUID**を生成し、実channel name/uniqueid/technology/contextと一緒に`DenwaMateIncoming` UserEventへ載せてAudioSocketへ渡す。複数接続へ同じ固定音声UUIDを配らない。
2. 受信eventの内部ID/世代/context/technologyを照合し、channel uniqueid指定のGetvarで実際のchannel name/technology/内部ID/世代/音声UUIDを再確認する。その後だけRustへ一度だけ`EXPECT_UUID`を設定する。名前や入力eventの自己申告だけでは受理しない。
3. 新しいstrict Rust入口はAudioSocketの最初のtype `0x01`/16-byte UUIDを照合する。誤UUID・不正header・旧接続はAI入力/出力へ流さず閉じ、受理失敗を計数して単回の正しい接続を待つ。AMI確認までの待機には500ms、header読取には250msの境界があり、未準備・失敗時は成功扱いしない。
4. UUID照合後も`AUTHORIZE`まではLive送信/再生・固定挨拶を開始しない。確認済みUUIDから既に取得した入力は既存25-frame上限で保持し、受理後は既存の等速clockへ渡す。超過は破棄数へ残し、一括高速再送しない。`identity_pending_frames`は受理待ちに取得したframe数で、捨てたframe数ではない。誤UUID側の音声をこのqueueへ入れることはない。
5. 内部call ID、AI区間ID、provider session ID、Asterisk uniqueid/name、AudioSocket UUID、受入接続世代、technologyを結果で対応付ける。AMI断では旧世代を失効し、AI/Rust媒体をgateして自動再接続/旧AI復活をしない。これをBluetooth接続世代やSCO成立と同一視しない。

strict入口のPREPARE/HANDOFF/MEDIA_LOST/終了意図/STOPにも照合済み音声UUIDを付ける。前のreceiverが使っていたportが再利用されても、旧UUIDの制御を新しい通話へ適用しない。従来fixture/SIP入口のcontrol契約は変えない。

`MobileProfile.incoming_files()`は同じadmission dialplanを`denwamate-mobile-in/s`へ生成する。`--technology Mobile --mobile-profile <明示JSON>`で対象profileを読み、私有PBXの今回のport/内部ID/世代へ結ぶコードがある。ただし`autoload=no`/`noload=chan_mobile.so`と分離module配置を維持する。**今回このMobileモードで実機起動やmoduleロードは行わない。** 将来は本人の対象/許可・moduleロードと機器接続の検証が別途必要で、設定生成だけをMobile着信成立にしない。元の`files()`による非ロード準備profileの契約も保持した。

後続の`mobile_profile.prepare_private_module_directory()`は今回の`asterisk.conf`の実`astmoddir`を確認し、既存package/hash・本体/ABI marker・ELF/依存/強参照symbolの非ロード照合を再利用する。検証済み`chan_mobile.so`と必要な既存moduleを今回のworkspace内の`modules/`へ私有コピーし、共有runtimeと分離元は上書きしない。現行設定は`noload`のまま、将来用`mobile-activation.modules.conf`を別生成するが現行設定から参照せず実行もしない。

同じ`IncomingConsole.configure()`のMobile profileで、astmoddir/コピーhash/現行noload/別設定/動的UUIDと不一致moduleの配置前拒否を検査する。PBXをMobileとして起動せず、`ldd`/`dlopen`/module load/HCI/scan/pair/connectを行わない。配置済みと実ロード成功は別で、HFP/SCO・携帯着信/終話・本体復帰は未検証。対象機器/許可に加えて有効化・ロード・接続/媒体の検証が必要で、ファイルの存在だけで全条件充足とはしない。[第9回相談D26](consultation-and-decisions.md#d26)

### 対象だけの終話と別チャネルの保持

終了要求は照合済みの**uniqueidだけ**をAMI HangupのChannel引数へ指定し、regex・全チャネルhangup・PBX killを通話終話の代用にしない。対象配布版の`ast_manager_hangup_helper`→`ast_channel_get_by_name`はuniqueidを解決することを対応sourceと実Local試験で確認した。要求受理と、同じuniqueid/nameの実AMI Hangup観測を分け、AMI観測なしは終了未確認。SIP BYEは使わず結果にも`sip_bye_used:false`/`sip_call_id:null`を残す。

channel終了/制御断ではLive gateとRust `MEDIA_LOST`で両方向queue・固定挨拶を止める。準備失敗時の元AI維持は元媒体が正常な時だけ、交代後のAI自動復帰はない。新strict入口のEOF・Broken pipe/Connection reset等は、独立したAMI終了相関を最大500ms待ち、確認がなければ媒体faultとする。timeoutや不正protocolを無条件に正常終了へ変えず、従来fixtureのエラー契約も維持する。対象終了後も別チャネルとPBXは生かし、CLIの明示回収時だけ**自分のPBX**を停止する。`channel_end_confirmed`と`owned_pbx_stopped`は別の記録で、PBX回収だけの成功は終話確認にならない。携帯網終話/スマホ本体復帰は引き続き未確認。

### Localによる同じ公開入口の検査

`check_incoming.py`は`incoming_trial.main`の同じ受入経路へ、私有実Asteriskの**Local**チャネルを別accountから投入する。Local両脚の一方が実dialplan/UserEvent/AudioSocket→Rust、もう一方は既存日本語fixtureを20msで送受信するAudioSocket試験端点であり、合成SIPを生成しない。AMI readerやchannel名をMobileへ偽装しない。実moduleはロードせず、technology=`Local`を結果へ残す。

固定挨拶、日本語caller→実WSとAI mock→Local反対側、合成人相当への途中交代/旧AI遮断、未準備時のAI維持、別Localチャネルを残した対象終話を検査する。他に実旧通話のevent/音声UUID再配送→次receiver拒否、誤event/UUID、待受timeout、起動/待受中断、公開CLI subprocessへのSIGTERM、AMI切断、挨拶中の相手終話、Live `session.closed`欠落を検査する。局所診断では双方向5波形anchorが各約0.9999だったが、聴取・認識・実AI・HFP/SCOの合格ではない。最終化未確認や媒体障害は、channel終了が観測できてもCLI失敗へ反映する。統合入口がこれらの失敗を伝播する。

最初の挨拶中リモート終話検査は、実AMI Hangupを受けてもRustの`media write: Broken pipe`が未確認終了となる失敗を再現した。strict経路だけでAMIとの終了相関を待つよう修正し、関連するConnection resetもRustの小回帰で確認、timeoutは引き続き失敗とした。また公開SIGTERM検査でreadiness出力がbuffer内に留まる問題を検出し、flushを追加した。修正前の失敗・修正後の成功をnativeに残し、成功済み旧検査を理由なく反復しない。

### 既存の明示Live runnerから同じ入口を使う準備

`incoming_trial.py`単体はmock限定のまま。将来本人が実APIを許可する場合のコードは、既存`live_trial.py --media incoming`から**同じ受入処理**を呼ぶ。既定dry-run、明示`--live`、本人指定model/voice/最大時間/累積usage/予算条件と明示キー入力を接続前に検査し、key自動探索・再接続・自動再試行はしない。`--incoming-technology`/`--incoming-wait`/`--incoming-profile`は入口の明示設定で、module loadやBluetoothを有効にしない。固定番号やHGWへの発信機能でもない。時間/usage停止と金額保証は別であり、待受中のLive sessionにも費用が生じ得る。今回の実API利用許可は増えていない。

```sh
python3 _dev/DenwaMate/tools/live_trial.py --media incoming
```

このdry-runではPBXもキー読取も行わない。Live実行の全条件を省いた接続例は示さず、本人の未確定条件を仮値で補って実APIへ接続しない。runnerは明示値を`session.start`へ渡し、単回接続・時間watchdog・usage停止・媒体gate/対象終話・最終化を結ぶ。channel終話確認とLive `session.closed`は別で、終了未確認はCLI失敗、closed欠落の後にcloseを再送して成功へ変えない。キー・文字断片は結果に含めないが、受付項目のRust snapshotは`reception_fields`に含むため出力の扱いには注意する。

後続の`--incoming-browser-port`は本人条件検証済みLive incomingへ127.0.0.1限定の人側ブラウザhostを結ぶ。全Live条件・backend別許可・単回接続は維持し、このCLI専用hostへキー/API起動設定を渡さない。別の[UI設定入口](browser-poc.md#api-setup)は本人入力を一時的にbackendへ渡す。今回の検査はlocal WS connector注入と実Firefoxの合成AudioWorkletだけで、実API接続や実マイクはない。[実画像と操作の境界](browser-poc.md#incoming-live-browser)

今回の検査は同じ`live_trial.main`へ実loopback WS connectorと架空キーを注入し、実Local/AMI/AudioSocketの受入でmodel/voice・usage停止・単回close・最終通知欠落を検査する。実API接続は0回で、API認証・有効model/voice・意味理解・実費は未検証。`check_incoming.py`はこれとmock単回CLIを合わせて統合入口から失敗伝播する。計測hook自体が失敗した場合も、自分のPBX/媒体/sessionを回収する検査を含む。

### 固定側の登録contactから同じ共通受付へ接続する

`--technology PJSIP`は呼出し元を生成せず、一回の着信を待つ。profile省略時と旧profileでは動的portの127.0.0.1 UDP listener、明示profileでは指定SIPアドレス・任意の明示portを使い、自分のPBXが**指定したアドレスのlistenerを所有**することを実socketで確認する。`incoming-ready.sip_listen_address`/`sip_listen_port`で通知し、従来の`sip_loopback_port`はloopback待受時のportを保つ（その他はnull）。この通知は**登録成功ではなく待受準備**。未着信ならtimeout/exit 1となる。PJSIP以外はこれらのfieldがnull。

```sh
python3 _dev/DenwaMate/tools/incoming_trial.py --technology PJSIP
python3 _dev/DenwaMate/tools/incoming_trial.py --accept --technology PJSIP --wait-seconds 10 --max-elapsed 30
python3 _dev/DenwaMate/tools/live_trial.py --media incoming --incoming-technology PJSIP
```

明示`--sip-profile <JSON>`（Live runnerでは`--incoming-sip-profile <JSON>`）は従来の`registrar_port`/`username`/`password`/`expiration`を保持する。新しい5項目はすべて省略なら従来どおりloopback、いずれかを指定する場合は**すべて明示**する。実HGWのアドレスや資格情報は仮定・探索しない。

| 項目 | 用途 |
| --- | --- |
| `registrar_host` | `server_uri`の登録先。IPv4またはDNS名。`registrar_port`を使用 |
| `client_host` | `client_uri`のSIP domain。登録先と異なる値も明示可能 |
| `bind_address` | 私有PBXのSIP UDP待受に使うローカルIPv4 |
| `media_address` | SIP SDPへ載せRTP bindにも使うローカルIPv4 |
| `identify_address` | 着信を既存PJSIP endpointに紐づける相手の送信元IPv4、完全一致/32 |

任意の`client_user`/`client_port`はclient URIのuser/portを分ける。省略時は既存どおり`username`/`registrar_port`を使う。対象版Asteriskのlocal試験では`client_uri`へ指定portを生成してもREGISTERのFromにはportが現れなかったため、wire上でもportが送られると仮定しない。任意の`sip_port`はSIP待受port、`rtp_port`は偶数のRTP範囲開始値（末尾は開始値+20）で、省略時は動的に選ぶ。IPv4待受や相手の照合先にwildcard/subnetを指定できない。PJSIP以外のprofile、不完全/不正値、未知項目はPBX/connector起動前に拒否する。dry-runはprofileを読まず接続しない。Liveでは従来の全明示条件/明示キー入力と単回/時間/usage/最終化境界を保つ。通話開始時のprofileを今回の受入に固定し、後から変更された設定を稼働中のlistenerや媒体に混ぜない。Mobileのprofile/noloadや既存Local入口を置き換えない。

**実行境界**：外部アドレスのprofileを指定した`--accept`は、その指定先にREGISTERを送信し、ローカルSIP/RTP待受も開く。Live入口はさらに本人の明示API条件と許可が必要で、外部DNS名を指定した場合はAsteriskが名前解決を行い得る。ここでは実HGW・実APIへ実行しない。profileは資格情報を含むため本人の私有領域で保護し、画面・報告に値を載せない。このPoCは本番用のネットワーク保護や秘密管理の完了ではない。

**未実装・対象依存**：`sip_registration.py`/`check_poc.py`はUDP・IPv4・`ulaw`、`contact_user=100`、source IPv4によるendpoint照合を前提とする。`asterisk_ami.py`の着信dialplanも`100`/`s`を扱う。HGWが別のcontact/内線ルーティング、別codec、TCP/TLS、IPv6、複数送信元、NAT越しの外部advertised address、proxy等を要する場合の設定・経路は未実装で、入力を揃えるだけで必ず試せるとは言えない。またprofileの資格情報は英数字・`_`・`-`の1〜64文字に限定され、対象がそれ以外を必要とする場合は安全な表現の追加が必要。対象の型番/firmware、SIP URI/domain・認証方式/資格情報・許可された送信元とcontact/内線、codec・transport・NAT/WSL経路と試験許可を確認してから、不足に応じたコード変更と実機検証を別途行う。

`registrar_port`と`expiration`は範囲内の整数のみ受け、JSONのbooleanや小数は拒否する。独立点検でこれらが範囲比較だけを通り、receiver/Live準備へ進む経路を特定した。公開mock/Live入口の同じprofile回帰で、receiverとconnectorが一度も呼ばれないことを確認する。既存の整数profile、`write_profile`の生成とNone返却、dry-runでの未読は保持する。

PJSIP endpointの着信専用contextは`denwamate-sip-in`、登録contactの`100`から同じadmissionの`s`へ渡す。実PJSIP channelとUserEventを使い、音声UUID/内部call ID/世代/uniqueid/name/technologyを同じGetvarとstrict Rust認可へ結ぶ。さらに実`CHANNEL(pjsip,call-id)`をイベントのSIP Call-IDと照合し、`identifiers.sip_call_id`へ記録する。SIP Call-IDは内部call ID/AI区間/Live session IDとは別であり、誤ったSIP Call-IDを持つイベントは、実在する正しいchannel名/UUIDを含んでいても受理しない。

登録はAMI購読より先に完了し得るため、PJSIP dialplanは今回の内部call IDを持つ`GLOBAL(DENWAMATE_RECEIVER_READY)`を確認するまで、最大750回・各20ms待つ。AMI Login完了後、既存の`write=call`権限のSetvarで開放し、その後だけAnswer/UserEvent/AudioSocketへ進む。購読できないままなら未応答で終了し、別の接続や前回のIDで開放しない。回帰ではreceiverのreadyを待たない登録contactへの実INVITEとAMI購読の200ms遅延を組み合わせ、修正前のイベント欠落・timeoutから、修正後の実UUID受入・媒体・対象終話へ変わることを確認した。これはローカル起動順序の修正で、実HGWや製品可用性の証明ではない。

受入側の終話制御は従来と同じAMI uniqueid限定で、SIP raw BYEを直接生成しない。`sip_bye_used:false`は**共通controllerが直接BYEを生成する経路を使わない**という既存fieldで、PJSIP PBXがwire上にBYEを送らない意味ではない。receiver自身はwireのBYE/200を観測せず`channel_end_confirmed`はAMIだけで確かめ、PJSIPの`sip_bye_observation`を`not-observed-by-receiver`として残す。検査では別のlocal registrar/callerが、受入側要求でAsteriskから来る実BYEへ200を返してそのCall-IDを照合し、相手側からBYEを送る場合は200と同じ対象のAMI Hangupを別々に観測する。PBX回収だけをどちらの成功にもしない。

`check_incoming.py`の登録PJSIP検査は同じ`incoming_trial.main`へ、別の架空local registrarからREGISTER→401/digest→登録contact INVITE→実RTP/PJSIP→実AMI/AudioSocket/Rust/loopback WSを通す。異なるloopbackアドレスを明示し、client URI・登録contact・実SIP/RTP socket・SDP・固定挨拶・両方向の日本語fixture波形・人相当交代/旧AI遮断・対象終話を確認する。旧profileも相手終話・誤digest timeout等で保持する。既存Live runnerのPJSIP経路も同じ明示profileと架空キー/local WS注入で単回接続・usage停止・closeとSIP Call-ID対応を確認し、別の同入口検査では同一sessionの双方向波形・人相当交代・対象終話を確かめる。対象チェックで双方向の波形anchorは各約0.9999、実HGW互換性・登録許可・外線終話・人聴取・実AI認証/会話品質は未検証。`hgw_compatibility:not-tested`を結果へ残す。登録更新/期限切れの検査は既存suiteを再利用し、同じ検査を新規に複製しない。

修正後の初回正式統合では、Local/PJSIPの出力波形照合が約0.36で失敗した。早着の合法な80-sample deltaを宛先取得前に破棄すると、その後の正常な連続PCMはfixtureの160-sample区切りから半frameずれる。制御した実Local公開ケースで同じ失敗を再現し、受信サンプルを80-sampleずらして再分割するだけで全5 anchorが約0.9999になることを確認した。着信検査の出力照合だけに隣接frameの0/80-sample位相windowを加え、共有helperの既定値・5 anchor・0.97閾値は変えていない。同じ公開媒体/交代/終話検査で早着半frameを再現し、音声欠落を成功にしないassertも保持する。最初の正式失敗は検証履歴へ残し、媒体故障を正常化する変更とは区別する。

<a id="trial-conditions"></a>
## 最小の次段試験・本人条件の一括確認表

第11回相談に従い、本人だけが確定できる情報と操作許可はこの表にまとめる。現時点で回答を求めるフォームや実行許可ではない。秘密値はチャット・画像・通常ログへ貼らず、本人指定の私有profile/明示キー入力で別途扱う。既存番号を維持し、新しい電話/SIPサービス契約は追加しない。

| 対象 | 事前に必要な具体情報・許可 | 最小の試験入力・観測 | 未達のまま残すもの |
| --- | --- | --- | --- |
| 固定HGW/SIP内線 | HGW型番/firmware、既存契約内の内線登録可否、SIP URI/domain・認証方式・contact/内線・送信元・codec/transport・NAT/WSL経路。指定先REGISTER/待受・HGW設定変更の範囲と、合意した短い試験着信の明示許可 | 現在のAudioSocket/Rustへ一つの内線着信、先行挨拶、双方の日本語発話、交代、双方の終話 | 対象条件と現行UDP/IPv4/ulaw/contact 100の差は実装確認が必要。外線契約追加を勝手に行わず、模擬SIPでHGWを合格にしない |
| 携帯Bluetooth | スマホ型番/OS、専用adapter型番と接続先、Windows/WSL2のUSB占有。module有効化/ロード、HCI、scan/pair/connect、USB付替えそれぞれの許可範囲と、本人同士の短い試験通話/費用条件 | HFP役割/接続、自動応答、双方の音声、同じ人側経路への交代、終話を機器ごとに記録 | controller検出やmodule存在だけでは合格にしない。現在はnoload維持で操作禁止。対象依存の有効化/接続コードと実HFP/SCO検証が残り得る |
| 実ヘッドセット | 使用するマイク/ヘッドホンとブラウザ、明示マイク許可・再生音量・聴取担当者、合意した架空発話と停止合図 | 静音/通常発話、相手と人の双方の可聴性、エコー/遅延、交代準備失敗と解除の表示 | AudioWorkletの波形処理や音量0の自動試験を聴取品質の成功にしない |
| 実OpenAI | 本人指定のAPI環境・model・voice・必要なResponses backend model、明示キー入力方法。Live/別backend双方の課金許可、通貨付き予算、最大経過/累積usage・停止条件、単回実行範囲と本人の実行許可。対象モデルの公式仕様/価格は利用直前に確認 | 小規模な合成会話、先行挨拶、氏名/用件/番号の短い確認、訂正/辞退、交代、最終化 | キー自動探索や無断課金をしない。待受中も費用が生じ得て時間/usage停止は金額上限保証ではない。mockを自然受付へ読み替えない |
| Dots発信者役 | 同じKubuntuブラウザと本人手動開始。対象stream/仮想マイク選択と所有分復旧を伴う限定二経路は許可済み。本人開始・費用照合・実キー入力は未充足 | 第20回に従い非課金の二経路準備を先行。実APIは全過去・未確定・未反映・新規分込み累積35米ドル内の逐次試験許可を保持し、未知費用をゼロにせず照合する。混線/echo/蓄積遅延、訂正/辞退/割り込みと受付完了を観測 | 直接通話API/SIP・自動発信・仮想device選択成立は仮定しない。出荷条件でも人間との実通話の証明でもなく、現在実Dots通話は未実施 |
| Windows/WSL2 | Windows版/build、WSL版/対象distro、Asterisk/Rust/ブラウザ実行先、HGW到達経路とUSB/音声機器の所有先。管理者操作・WSL/USB設定変更・再起動の許可範囲と復旧方法 | まず現在の非課金ローカルSIP/媒体/ブラウザシナリオを再現、USBや常駐は別に記録 | このLinuxでの成功をWindows互換・ワンパッケージ導入の合格にしない。対象が未定のままinstallerを制作しない |

当時の累積132実行枠はAI作業の枠であり、API料金・電話料金・新規サービス契約や機器操作の許可ではない。現在の開発全体上限532枠と既消費は維持し、別チャットの追加消費をゼロと推定しない。全実試験で開始/停止担当、停止合図、対象通話だけの終話確認、所有プロセス/変更設定の回収・復旧を事前に決め、条件未確定を仮値や自動探索で埋めない。表が揃っても対象仕様による不足実装を確認し、本人が明示した範囲でだけ次の試験へ進む。

実機の詳細未提示は、今この場でユーザーを起こして回答を求めるためのフォームではない。夜間は許可済みローカル実装・試験・記録・片付けを進め、実機/課金の実行境界だけを保持する。番号変更、追加電話サービス契約、非公開API、初版から携帯削除が必要になる変更は重要判断であり独断で行わない。

本人に確認が必要な段階では質問は一度に一つずつ行う。この表全体の一括回答や秘密キー・SIPパスワードのチャット貼付を求めない。一般利用者のAPIキーは[ローカルWebUI](browser-poc.md#api-setup)から入力し、ファイル保存・環境変数設定を通常手順にしない。

<a id="dots-bridge"></a>
## Dotsの汎用双方向音声：接続前確認・停止・復旧の最小計画

2026-11-11の[第14回相談D29](consultation-and-decisions.md#d29)と、優先順を更新した[取得済み第20回D35](consultation-and-decisions.md#d35)を採用する。本人は同じKubuntuブラウザを予定し、Dots通話は本人手動開始。以下は当初の計画で、その後の限定音声操作許可と非課金の私有仮想経路検査を後述する。[段階C](phase-1-plan.md#dots-test)の準備を先行し、今回の実API接続・Dots通話・物理マイクや既存ブラウザ音声の取得は行っていない。

- **取得済みの受動観測**：rootは`pw-cli`/`pw-dump`/`pw-link`/`pw-loopback`/`pw-cat`/`wpctl`/`pactl`既設、`/run/user/1000/pipewire-0`と`pulse/native`あり、PipeWire/WirePlumber/pipewire-pulse稼働を確認した。今回再検査せず引き継ぐ。これはDotsのstream識別・virtual device選択・双方向音声の成立ではない。
- **公式資料の範囲**：rootが取得した[Dots channels](https://learn.chatgpt.com/docs/dots/channels)（取得時は`/codex/dots/channels`の公式本文へ案内）はdesktop browser/mobile/desktop appの本人phone button開始、Dotsからの発信はplannedと説明する。Linuxでの仮想device選択、直接SIP/APIを保証しない。[PipeWire loopback](https://docs.pipewire.org/page_module_loopback.html)はvirtual sink/sourceとcapture→playbackの対象指定を説明するが、公式の永続global config例を実行許可に読み替えない。

| 時点 | 最小の確認・操作計画 | 成立しない/停止時の扱い |
| --- | --- | --- |
| 接続前 | 許可対象のブラウザ/profile、Dots出力streamと入力device選択可否、既定sink/source・既存の対象routeを記録。秘密や他アプリ音声を収集しない | 本人の手動開始・対象識別前にはDots音声取得を始めない。選択不能なら大規模専用実装へ進まない |
| 二系統 | Dots出力→専用sink/monitor→PCM→ローカル発信者入力、受付AI返答→PCM→専用virtual source→Dots仮想マイクを分離。rate/channel/format・pace・queue・route/process所有IDを記録 | PC全体のmonitorを入力にせず、他アプリ/他通話を巻き込まない。既定device・永続設定を勝手に変えない。外部PCM境界は固定録音と別選択。実PipeWireと公開経路の非課金fixtureは後述、Dotsの実streamは未確認 |
| 明示開始 | 時間上限、停止合図/担当、費用条件を決め、本人が手動開始。最小の架空発話で両方向が独立に届くかを確認 | 片方向だけ・無音・混線・echo・蓄積遅延なら止め、受付成功にしない |
| 会話 | 通常受付、氏名訂正、折り返し辞退、割り込み、短い受付完了と終話を観測。入力→返答の測定点と聴取担当を区別 | 挨拶反復・役割逸脱・停滞・時間上限で停止。開発文脈を知るAI同士の偏りを残し、人間の評価に代えない |
| 停止 | bridge入出力と待機PCMを止め、本人がDots通話を終了。対象Local channel終話、AI session最終化、最終usage取得を別々に記録 | ミュート/route停止をDots終話・API課金終了・完全なusage取得と同一視しない。未確認は未確認のまま |
| 回収・復旧 | 所有IDを照合したroute/link・virtual node・bridge processだけを解放。変更した対象streamの接続と設定を元状態復旧し、変更前と照合 | 他作業のroute/processやPipeWire daemonは止めない。復旧失敗を記録し、次の通話は開始しない |

同一ホストで成立しなければ今回の接続試行を打ち切り、所有経路を回収して元状態復旧する。既存ブラウザのprofile/設定分離で可能かを最小確認し、それでも難しければ固定録音・許可済み人間テスター・別AIを使う。別ホストが必要なら対象/許可と方式を再評価し、自動的に別環境へ通話や音声を転送しない。Dots用の大音声基盤を作り込まない。

### 現在の境界と、許可済み範囲の限定手順

通常の準備・解除は[D39のWebUI導線](browser-poc.md#dots-ui-setup)を使う。以下のCLI操作は従来の限定診断手順であり、旧CLIの成功を新UIや実Dotsの成功に読み替えない。新UIでも本人のDots手動開始と仮想マイク選択は残る。識別可能な個別streamがなく、他の音声と分離できなければ中止する。

`外部PCMの発信者`を明示選択・音声許可確認した場合に限り、従来のUI→`live_trial.run`→`incoming_trial.run_authorized`→私有Local/Asterisk/Rust→Live経路を使う。固定録音、ブラウザの人側`/audio`、固定録音用`/trial-audio`とは別。専用loopback WebSocketは今回のcall ID・接続世代を照合し、入力の初回フレームと返答先の準備通知が両方来るまではLive connectorを起動しない。返答先のパイプへ書けたことは実聴取の証拠ではない。PCMは8kHz/mono/PCM16LE、160 sample/20ms、各方向8 frame・200ms期限、超過・古音声の破棄数を保持し、停止・切断時に待機PCMを捨てる。出力は発信者返答queueからの独立経路で、固定音源へ戻さない。別callの識別子は拒否し、再接続しない。

adapterのpipe読取chunkは音声frame境界ではない。まとめ到着・部分読取も元のPCM順序で組み立て、上限内で新鮮なframeを20msごとに送る。入力待ちがなくても保持FIFOを送信し、超過分のみ`capture_overflow`、ローカル読取から200ms超の待機分のみ`capture_stale`で破棄する。部分frameの期限も最初のbyteの読取時刻から数え、送信時刻へ付け替えない。この時刻はdevice生成時刻や、読取前のOS内部の滞留時間を証明しない。

接続先は**2つの別の専用sink**とし、入力は相手の再生先sinkのmonitor、返答はもう一つのsinkへ送る。その返答sinkのmonitorを専用`virtual source`として選ばせる。以下の名前と数字は説明用で、衝突しない今回専用名と新しいUI portに置き換える。現在の閲覧用8765/8766は使わない。`parec`/`pacat`は指定されたPulse互換deviceで8k mono s16leを要求し、変換はPipeWire/Pulse互換層に依頼する。今回の私有仮想deviceでは下記の受理・分離を観測したが、Dotsの実stream・マイク選択・会話品質は未確認。

1. **明示許可前**：PC音声へ接続しないdry-runのみ。例：`python3 _dev/DenwaMate/tools/external_pcm_bridge.py --port 18000 --capture-target dm_caller.monitor --playback-target dm_return`。既存nodeを作成・変更せず、設定も取得しない。
2. **本人が許可した限定操作の範囲**：対象ブラウザ/profileを特定し、そのDots出力streamの元sinkと選択中入力device、対象stream IDを手元で控える。他appを収集しない。`pactl load-module module-null-sink sink_name=dm_caller`、別の`pactl load-module module-null-sink sink_name=dm_return`、`pactl load-module module-remap-source master=dm_return.monitor source_name=dm_dots_mic`は候補例であり、各戻り値の**自分が作成したmodule ID**を控える。名前衝突・非対応・一つでも作成失敗なら停止し、成功分だけ逆順回収する。既定sink/sourceや永続設定を変えない。
3. Dotsブラウザ出力の**対象streamだけ**を`dm_caller`へ移し、選べる場合のみDots入力に`dm_dots_mic`を手動選択する。選択できない、対象streamを識別できない、他の音声と分離できない場合は進めず復旧する。`dm_return.monitor`をcaller入力に選ばない。ブラウザと人側監視の出力を混ぜない。
4. 新しい所有UIで明示された単回条件を準備・開始後、待機中に上記adapterへ追加の`--execute --confirm-audio`を指定して起動する。これは指定二deviceを開く実操作であり、`--confirm-audio`を付けずには起動しない。adapter接続前にはAIは開始せず、片方向不成立・切断では試験を停止する。既に本人が許可した音声操作範囲と累積35米ドル内の逐次試験は毎回の再承認を必要としないが、費用照合・本人のDots開始等の未充足を偽装しない。adapterの60秒終了や切断だけを正常終話や課金停止の確認としない。
5. Dotsに渡す相手役：初対面の取引先として、普通の速度で見積相談をする。挨拶を待ち、聞かれたことに自然に答える。氏名を一度訂正し、折り返し番号は任意で辞退し、用件を預けたら終話する。開発文脈を話さず、AI同士の偏りを記録する。echo、分離不能、蓄積遅延、挨拶反復、停滞があれば直ちにUI停止・本人がDots終了。
6. **所有分のみ**：adapter processを終了し、UIで対象channel終話・session終了・PBX回収を別々に確認する。Dots入力選択と対象出力streamだけを記録した元のrouteへ戻し、作成したmodule IDを`pactl unload-module <所有ID>`で逆順に解放する。元状態と照合し、復旧不明なら次を始めない。他app、既定device、既存サーバー、原結果には触れない。

当時の許可：本人は上記の限定二経路と新しい試験を許可し、その後API合計30米ドル内の必要な逐次試験とローカルキー保存を許可した。過去の各回500円・毎回の新単回許可は履歴であり、現在の再承認条件ではない。2026-11-15の選択で上限は全過去・未確定・未反映・新規分込みの累積35米ドルへ変更した。`gpt-live-1`/`harema`＋Responses `gpt-6-luna`と各試行に適用される停止条件を維持し、費用unknownをゼロや追加35ドルとしない。実行前に必要な公式仕様・価格・利用権限と[料金照合](browser-poc.md#private-key-budget)を確認し、無目的な再接続/課金反復はしない。

### 実PipeWire専用二経路の局所観測（2026-11-11）

`python3 -B _dev/DenwaMate/tools/check_pipewire_routes.py --execute` を今回の限定音声操作許可内で一度実行した。既存PipeWire 1.6.2のPulse互換層に専用null sink二つと返答側remap sourceを作成し、それぞれに所有するpacatで520Hz/860Hzの合成PCMを送り、所有するparecで別々に受けた。8k/mono/s16leで各約1.493秒の検出区間、主音の投影強度8000.28/7999.33に対し他系統の音は3.16/4.85で、今回の2経路の分離検査に成功した。終了後は所有module ID三つを逆順に解放し、既定sink/sourceが開始前と同じことを確認した。物理マイク、既存アプリstream、既定deviceの変更、API接続は行わない。

これは実PipeWireの私有deviceを使う局所診断であり、先の私有pipeだけの検査より実環境側を一段確認したもの。この元の局所診断だけでは、Dots/browserのdevice選択・対象stream識別、external adapter/LocalCaller全経路、自然な会話、遅延測定、完全なsample保存・聴取品質の証明にならない。診断の既定はdeviceを開かないdry-runで、実操作は明示`--execute`の場合だけ。本人が寝ている間も未充足部分だけを保留し、他の有用作業は続ける。

独立点検で、回収中の例外が後続の所有module回収を打ち切る経路と、作成後に`pactl`の応答が時間切れになると未取得IDが残る経路を架空subprocessで再現した。診断は各processの停止・待機・stream close、thread待機、各moduleの解放を独立して試行し、失敗を集約するよう是正した。作成要求前に今回固有のmodule種類・全引数を記録し、開始前のmodule IDを除いた完全一致だけを照合・回収する。似た名前や同じ種類の他作業moduleは回収しない。最終inventory・既定device・process/thread回収が不明なら`restoration_confirmed:false`を残し成功にしない。作成失敗そのものは、回収を確認できても診断失敗のまま。既存の公開検査入口に架空の時間切れ・inventory不能・停止/待機/close失敗の回帰を組み込んだ。修正のために実音声診断は反復せず、上の実測値は元の一回の観測として保持する。

<a id="pipewire-public-pcm"></a>
### 実PipeWireと公開external PCM経路の非課金結合

同じ`python3 -B _dev/DenwaMate/tools/check_pipewire_routes.py --execute`は、明示opt-inを保ちつつ、私有2 sink・返答remap sourceを公開UI port→`/external-caller`→実`external_pcm_bridge.py`の`parec`/`pacat`→LocalCaller→私有Asterisk/Rust→loopback架空connectorへ結ぶ。既定はdry-runのまま。新portと今回の一時workspaceを使用し、実キー、実API、Dots、物理マイク、既定deviceや他アプリstreamを使わない。公開setupの非課金開始だけを使い、有料開始は拒否する。

入力だけ、または古い入力と返答先準備だけではconnectorを起動せず、実adapterの接続後は同じcall ID/世代で各callにつき一度だけ起動する。専用caller sinkへ合成音を送り、架空connector側の入力と専用返答sourceの模擬返答を観測する。別callの旧bindingを拒否し、実capture子processの片方向切断とUI明示停止の双方でqueueを空にし、対象channel終端、adapter子processと所有PBXの回収を別々に確認する。切断は`media-fault`、明示停止は`interrupted`として扱い、PBX内の別channelは対象終了時まで維持する。完了・実行時間は実行出力を参照する。

開発中の一回の実機診断では、切断側のcaller入力530Hzの投影はmock入力8984.01・caller monitor 9000.00、返答660Hzは4415.82で、その返答窓の530Hzは204.91だった。次callの430Hzはmock入力8983.44・caller monitor 9000.11、返答660Hzは2361.00で、その返答窓の430Hzは17.80だった。所有writer開始からmock側で初めて該当音を検出するまでのローカル観測はそれぞれ0.064秒・0.076秒で、device生成時刻からの厳密な遅延ではない。これは各100ms窓の合成信号・今回一回の観測であり、全区間のecho不在、長時間の遅延蓄積、厳密なsample保存、聞こえや自然会話の評価ではない。返答全経路の遅延も未測定。診断の後、ID再利用時の回収安全性をさらに是正している。

この環境の`pactl` JSON module一覧にはIDがなく初回診断は作成前に失敗したため、ID付きshort一覧を完全に解析するfallbackを追加した。所有IDが解放後に再利用された架空ケースも再現し、各unload直前にID・module種類・全引数を再照合するよう修正した。照合できないものは触らず復旧未確認とし、他の所有資源の回収を続ける。開始時の非所有moduleと既定sink/sourceも終了後に照合する。adapterの時間上限到達のみで成功終了していた経路も架空pipeで再現・是正し、`stopped`未受信の時間切れは非成功とする。正常な電話終話や課金停止を意味しない。

初回の正式結合検査は、UI明示停止中にadapterが`stopped`を受け取れずexit 1となった。停止と同時の受信frameまたは媒体準備通知をgateした場合、公開handlerが通知前に閉じる競合を、それぞれ同じ公開入口の同期fixtureで修正前に再現した。停止済みのframeと準備通知を破棄して既存の停止通知を返すよう修正し、gate前の不正frameは引き続き拒否する。また通知直後の正常WebSocket closeと送信が競合しても、受信側で`stopped`を実際に確認した場合だけ成功とし、close単独は失敗にする。通知自体は対象channel終端や課金停止の証拠ではなく、それらは別の観測を要する。

独立点検では、接続済みでもPCM入力前にUIから停止すると、未admissionのcloseがbindingを先に失効させ、停止通知なしで接続を閉じる経路を再現した。所有external callerをbinding失効前にgateするよう修正し、返答準備通知の有無それぞれで、入力前の明示停止通知・connector未起動・queue廃棄・所有回収を公開回帰へ追加した。通知は媒体停止の確認だけで、未接続の結果は`not-started`、対象channel終端は未確認のままとし、正常終話や料金停止へ格上げしない。

次の実Dots試験には、本人の手動開始、対象streamだけの識別・選択、返答virtual sourceの選択、実キーのローカルUI入力、過去分を含む料金照合がなお必要。未知費用のため有料開始は停止中で、実AI・実Dots会話・聴取・実機・全PoCは未検証のままである。

2026-11-12の更新：費用照合は[通常UIから転記する入口](browser-poc.md#private-key-budget)を追加した。ただし本人の実費・対象project・各試行の包含、適用料金や合理的な試行・遅延の仮定は未取得。未完了意図や終了未確認の自動復旧も未実装。実Dotsは引き続き本人が手動開始し、分離・仮想マイク選択・聴取を実際に確認する。今回の架空フォーム検査は実PipeWire診断や実会話の再実行ではない。

## 実行と停止の記録

将来の試験は対象機器/版、架空入力、開始/終了、実媒体、双方の聴取結果、失敗と回復を分けて記録する。現PoCは「終話」「試験停止」で自分の試験通話を止め、起動端末のCtrl-Cでconsole serverを止める。既存電話設定やWindowsのデバイス占有は自動変更しない。元の電話利用へ戻れることは実対象で別途検証する。
