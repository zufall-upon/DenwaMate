# Windows・Ubuntu向けソース配布基盤

基準日：2026-11-10。更新日：2026-11-14。この設計は途中段階であり、実機の成功、初版完成、配布許可やインストーラーではない。

## 現在の保留

**実際の配布物はまだ作成できない。** 既存のWindows用リストにあった手引きと一部テストには個別試行の記録があるため、配布対象から外した。通常起動に必要な`tools/api_budget.py`、画面の`web/index.html`、`tools/api_setup.py`、費用計画の実行コード指紋に結び付く`tools/desktop_dots_trial.py`と`tools/dots_nonbilling_probe.py`、受付処理の`src/main.rs`等にも過去の観測・試行に関わる記述がある。内容を取り除くと費用保護、既存計画や受付処理の整合性が変わり得るため、この配布作業では変更していない。

配布担当と統合担当は、保護を弱めずに私的な履歴をソースから分離し、移行・非課金動作・費用開始停止・既存計画との互換性を検証する必要がある。受付処理は別担当との統合が必要で、列挙したファイルだけで十分とは限らない。その後もリスト全体を機密・私的費用・台帳・録音・履歴について個別に確認し、確認した各ファイルのSHA-256を`REVIEWED_SHA256`に登録するまでは、ビルダーは出力ファイルを作らずに停止する。これは自動秘密検出で安全を証明するものではない。既存の私的な情報をGitへ追加したり、配布物へコピーしたりしない。

梱包対象の依存関係にも未解消がある。`tools/dots_nonbilling_probe.py`はリスト外の`tools/check_api_setup.py`をimportし、`tools/check_poc.py`の検査入口はリスト外の`tools/check_registration.py`や他の検査スクリプトを使う。これらを単純に追加すると再び内容審査が必要になるため、依存を安全に分離するか、機能・検査の境界を統合担当と整理し、実ソースの両アーカイブで確認する必要がある。現時点では、これらの入口が配布物から使えるとは主張しない。

## workflowと対象

`.github/workflows/distribution.yml`は手動の`workflow_dispatch`のみで、push・タグでは起動しない。WindowsとUbuntuの各ジョブは同じ選択コミットをcheckoutし、明示した完全なコミットSHAとcheckoutのHEADが一致することを確かめる。Gitのそのコミットにある明示リストの通常ファイルblobだけを読み、全blobのSHA-256が個別に確認済みの値と一致したときだけ、Windows用ZIPとUbuntu用tar.gzを作る。作業ツリー上の未追跡・変更済みファイルや任意ディレクトリは取り込まない。両方の`DenwaMate/DISTRIBUTION.json`に同じ`source_commit`と各ファイルのハッシュを記録する。いずれもソースと合成fixtureであり、ランタイムや秘密・私的データは含めない。Windows側は従来どおりWSL2を使い、Windowsネイティブ実行形式ではない。

成果物の一時保管はActions artifact、保持3日で、Release作成・公開はしない。手動起動でもActionsの利用枠・課金が発生し得る。実行前に権限、支出・残枠、成果物保存容量、対象コミット、両ジョブの状態を確認する。片方だけ成功した場合、同一版の両OS配布は未成立。新しいOSS repositoryへ移す場合はworkflowと必要なソースを持ち込み、Actions利用可否・権限・予算等を移行先で再確認する。固定のrepository名やSecretsは使っていない。

対象は**Ubuntu 26.04 amd64**と、Windows上の**WSL2 Ubuntu 26.04 amd64**。Ubuntuの梱包runnerは24.04であり、実行対象版の動作検証ではない。Windows/WSL2の転送、実機、ブラウザ・音声、HGW、Bluetooth、実API、実通話、費用、製品としての安全性は未検証。互換性・実運用・フェーズ1完成を主張しない。

## 保留解消後の使い方

公開可能性と機能保護が確認された後にだけ、同じ完全コミットSHAで次を実施できる。出力先の親ディレクトリは事前に用意し、既存ファイルは上書きしない。旧入口で`--revision`を省略すると現在のHEADを使用する。失敗途中で新規ファイルが残った場合は不完全物であり、利用しない。

```sh
python3 tools/make_distribution.py windows /path/to/new-windows.zip --revision FULL_COMMIT_SHA
python3 tools/make_distribution.py ubuntu /path/to/new-ubuntu.tar.gz --revision FULL_COMMIT_SHA
# 同じWindows梱包処理を呼ぶ旧入口
python3 tools/make_windows_bundle.py /path/to/new-windows.zip --revision FULL_COMMIT_SHA
```

取得後は両方の`DISTRIBUTION.json`のコミット・各ファイルハッシュを照合し、既存treeに混ぜず展開する。WSL2でもUbuntuでもLinux filesystem側に作業・私有ディレクトリを置き、`DENWAMATE_PRIVATE`を絶対パスで指定する。26.04 amd64、`python3`、`dpkg`/`dpkg-deb`、`apt-get`、Cコンパイラと必要な共有ライブラリが必要。

`tools/start_wsl_poc.sh`は専用Python環境があればそれを、なければ`python3`を使う。使用される側で`websockets`の存在と版を確認する。専用環境が壊れている、シンボリックリンクが不正、既存環境に異なる版がある、またはimportが壊れている場合は未導入扱いにせず停止する。例えば専用環境が存在しないことを確認した場合は、システム側を次のように確認できる。

```sh
python3 -c 'import importlib.util; print("missing" if importlib.util.find_spec("websockets") is None else "installed")'
python3 -c 'import websockets; from websockets.sync.server import serve; print(websockets.__version__)'
```

1行目が`missing`で、`$DENWAMATE_PRIVATE/.sortie-env/python`も存在せずシンボリックリンクでもない場合に限り、ネットワークと`venv`/pipが利用可能なら次のように専用環境を作れる。既存の別版や不完全な環境を削除・再作成しない。2行目は未導入なら失敗するが、それ以外のimport失敗も無視しない。専用環境がある場合は上の`python3`を`"$DENWAMATE_PRIVATE/.sortie-env/python/bin/python"`に置き換えて確認し、環境の不備や版違いは停止する。

```sh
mkdir -p "$DENWAMATE_PRIVATE/.sortie-env"
python3 -m venv "$DENWAMATE_PRIVATE/.sortie-env/python"
"$DENWAMATE_PRIVATE/.sortie-env/python/bin/python" -m pip install 'websockets==15.0.1'
```

保留解消後、展開した`DenwaMate`の中から`sh tools/setup_poc.sh`、`sh tools/start_wsl_poc.sh`を使う。前者は固定版を私有`.sortie-env`へ展開し、既存の非互換・不完全なruntimeを置換しない。後者は既存のWSL入口と過去費用の要確認状態を維持し、非課金画面を起動する。既存サービスは止めず、port競合時は`DENWAMATE_PORT=8767 sh tools/start_wsl_poc.sh`のように別portを指定する。セットアップはネットワークを使うが有料APIや電話を開始しない。私的台帳・認証・録音や履歴の移行は配布物に含めず、別途本人が安全性と継続条件を確認する。
