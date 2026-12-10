# DenwaMate Ubuntu (Kubuntu) インストーラー

更新日: 2026-12-10（v0.3.0：固定電話の受付を追加。v0.3.2：desktop entry にアイコン）。対象: Ubuntu 26.04 系 (Kubuntu 含む) の**一般ユーザー**。
`installer/ubuntu/install.sh` / `installer/ubuntu/uninstall.sh` と、
`denwamate-start` / `denwamate-stop` で導入・起動・停止・削除する。

**この文書は「このPoCをUbuntu単体で非課金・ローカルに導入/起動/削除できるか」の手順と実測結果である。**
本番サービス・実回線・実AIの合格報告ではない。`docs/poc-local.md` / `docs/browser-poc.md` /
`docs/windows-poc.md` / `docs/mobile-phone-handoff.md` の安全境界を変えない。

## 0. 安全境界

- **sudo 不要・システム変更なし。** ユーザー領域にだけ書く。system package は足さない。
  `tools/setup_poc.sh` も sudo を使わず、固定版packageを**私的領域**へ展開する(§4)。
- **上書きしない。** 導入先・私的データ・Python環境・desktop entry など、**作成物の置き場に
  既に別物があれば、上書きせず止まる**。完了済み/非空の prefix への再導入は失敗する。
- **ループバックのみ・無認証・非課金mock。** 起動するコンソールは `127.0.0.1` のみ。
  既定 transport は非課金mock。**APIキーを設定しなくても画面は出る**(本インストーラーの検証もキー無し)。
  有料APIへの接続はこのインストーラーが行わない(アプリ側の明示操作 + 別途条件が必要。未検証)。
- **電話・SIP登録・発信しない。** 通話系はループバックの**合成SIP**のみ。実回線 trunk は有効化しない。
  実機電話登録・実発信・有料APIは行わない。
- **私的データを残す。** 受付履歴・APIキー・private は `--private` 配下。削除時も**既定で残し**、
  `--remove-private-data` のときだけ消す。
- **作成物の追跡。** インストーラーが作ったものは **install-receipt** `install.json` に記録し、
  削除は**記録にあるものだけ**。記録外のファイルは残す。
- `sys.dont_write_bytecode` + `PYTHONDONTWRITEBYTECODE=1` で `__pycache__` を作らない。

## 1. 導入

[GitHub Releases（v0.3.2）](https://github.com/zufall-upon/DenwaMate/releases/tag/v0.3.2) から `DenwaMate-v0.3.2-ubuntu.tar.gz` をダウンロードし、展開して導入スクリプトを実行します。

```sh
tar -xzf DenwaMate-v0.3.2-ubuntu.tar.gz
sh DenwaMate-v0.3.2/installer/ubuntu/install.sh
~/.local/share/denwamate/app/bin/denwamate-start --open
```

初回の起動では固定版のRustとAsteriskを取得するため、ネットワークとaptの取得元が必要です（§4）。以下の `/path/to/DenwaMate` は展開した `DenwaMate-v0.3.2` フォルダです。

既定:

| 項目 | 既定 |
| --- | --- |
| 導入先 (app) | `${XDG_DATA_HOME:-$HOME/.local/share}/denwamate/app` |
| 私的データ `DENWAMATE_PRIVATE` | `${XDG_DATA_HOME:-$HOME/.local/share}/denwamate/private` |
| ポート | `8765` (この検証では 8795 を使用) |
| desktop entry | `${XDG_DATA_HOME:-$HOME/.local/share}/applications/denwamate.desktop` |

### オプション

```sh
sh installer/ubuntu/install.sh \
    --prefix  /path/to/denwamate/app \      # 導入先
    --private /path/to/denwamate/private \  # 私的データ (DENWAMATE_PRIVATE)
    --port 8795 \                           # 起動ポート (1-65535; 既定8765)
    --browser firefox \                     # 画面を開くブラウザ (既定: xdg-open = 既定ブラウザ)
    --no-desktop-entry \                    # desktop entry を作らない
    --no-firewall                           # 固定電話用のufw許可を今は確認しない
#  --prefix=DIR / --private=DIR / --port=N  の = 形式も可。-h/--help
```

`XDG_DATA_HOME` を設定すると、apps dir (`applications`) もその下を使う。`--prefix`/`--private`
は絶対パス(相対は現在のdirから絶対化。`..` を含むpathは拒否)。`--port` は数値のみ。

### 固定電話（ひかり電話のルーター）で受ける

Ubuntu版は、WSLなしで固定電話の受付ができます。PCを、ひかり電話のルーターのIP端末の内線（例：内線3）として登録し、ルーターが家の電話機と一緒に鳴らした着信に、設定した秒数のあと応答します。ルーター側の設定は[README](../README.md#固定電話で受けるための準備)、受付画面での設定は「着信の相手」で「固定電話（ひかり電話のルーター）」を選びます。

- 使う通信：UDP 5062（呼び出し）と UDP 21000〜21020（音声）。PCとルーターが同じ家庭内ネットワークにあることが必要です。
- **ufwが有効な場合だけ**、導入の最後に、ルーターのネットワーク（既定経路のインタフェースの家庭内ネットワーク、例：`192.168.1.0/24`）からこの2つを許可する規則を表示し、`y` と答えたときだけ `sudo ufw allow ...` で追加します。ufwが無効なら何もしません。端末から実行していないときは、あとで実行するコマンドを表示します：
  `sh <app>/installer/ubuntu/fixed-line-firewall.sh offer ~/.local/share/denwamate/fixed-line-firewall.rules`
- 追加した規則は `${XDG_DATA_HOME:-~/.local/share}/denwamate/fixed-line-firewall.rules` に記録します（導入先の外なので、更新しても残ります）。
- 実際のルーターでの動作は未確認です（模擬ルーターでの机上確認のみ）。
### 導入時にすること

- 途中で失敗した場合や Ctrl+C で中断した場合は、**この回に作ったもの(導入先・新規の私的領域・Python環境・desktop entry)だけを自動で取り消す**。原因を直してそのまま再実行できる。既存の内容は消さない。

1. リポジトリの **git archive 相当**を導入先へ展開。`tools/ web/ fixtures/ src/ docs/`
   等の実行に必要な追跡ファイルを展開し、`.git`・私的情報・未追跡物は含めない。
   `git` があれば `git archive HEAD` を使う。git が無い/非gitなら tar-copy にfallback
   (`.git`, `.sortie-env`, `__pycache__`, 私的情報, `node_modules` 等を除外)。**既存コードを流用、テスト専用機能は足さない。**
2. **Python環境**を `$DENWAMATE_PRIVATE/.sortie-env/python` に作る(既存 `tools/start_wsl_poc.sh` が使う場所):
   `python3 -m venv --system-site-packages "$DENWAMATE_PRIVATE/.sortie-env/python"` し、
   **`websockets==15.0.1`** を確認する。system-site-packages で満たせなければ
   `pip install websockets==15.0.1` を試す(venv 同梱 pip + ネットワークが必要)。
   `start_wsl_poc.sh` が `websockets.__version__ == "15.0.1"` + `websockets.sync.server.serve` を要求する。
   既にその場所に env があれば**上書きせず止まる**。
   (要件は `python3 -m venv --system-site-packages` か `--without-pip` + websockets 15.0.1。
   本実装は前者 + pip fallback。この環境では system Python に websockets 15.0.1 があり pip 不要を確認。)
3. `denwamate-start` / `denwamate-stop` を `<app>/bin/` に置く(実行可能)。`PATH` に追加する場合は
   `export PATH="<app>/bin:$PATH"`。
4. `denwamate-start.env`(shell 読み、`shlex.quote` 済み)に `DENWAMATE_APP` / `DENWAMATE_PRIVATE` /
   `DENWAMATE_PORT` を保存。呼び出し側の同名envで上書き可。
5. desktop entry(§5)。`--no-desktop-entry` で省略。
6. **install-receipt** `<app>/install.json` を書く(`schema: denwamate-ubuntu-install/1`)。
   `app`, `private`, `port`, `python`, `python_env`, `websockets`, `start`, `stop`, `pidfile`,
   `logfile`, `desktop_entry`, **`created`(作成物の `path`+`kind`(file/dir/tree)一覧)** を記録する。

### 前提

- `python3` (>=3.9; 実測 Ubuntu 26.04.1 / Python 3.14.4) + `python3 -m venv` + `tar`。
- `git`(git archive 用。無くても fallback)。
- Cコンパイラ(`gcc`)。受付の起動時にブリッジをビルドする。gcc が無い Ubuntu での起動は未確認(§9)。
- **`websockets==15.0.1`**(system inherited か pip。実測 system に 15.0.1)。
- **Rust `rustc 1.93.1`** + **Asterisk 22.5.2** は **`tools/setup_poc.sh`** で私的領域に用意(§4)。
  これらは Python環境ではない別runtime。`rustc` 無しでは `poc_server` が**起動しない**(§4 実測)。

## 2. 起動 `denwamate-start`

```sh
<app>/bin/denwamate-start
# 例: ~/.local/share/denwamate/app/bin/denwamate-start
```

- `DENWAMATE_PRIVATE=<app.../private>` `DENWAMATE_PORT=<port>` を付けて**既存 `tools/start_wsl_poc.sh`** を呼ぶ。
  `start_wsl_poc.sh` は `$DENWAMATE_PRIVATE/.sortie-env/python/bin/python` を使い `websockets==15.0.1` を確認し
  `exec ... poc_server.py --port "${DENWAMATE_PORT:-8765}"` する。**`DENWAMATE_REQUIRE_PRIOR_BUDGET=1`** を
  `start_wsl_poc.sh` が設定する(有料開始の保護。本検証では有料開始しない)。
- **バックグラウンド化 + pidファイル。** `</dev/null`, `>>$DENWAMATE_PRIVATE/logs/denwamate-start.log 2>&1`。
  pid を `$DENWAMATE_PRIVATE/denwamate.pid` に書く。`start_wsl_poc.sh` は `exec` するので pid = サーバーpid。
  既に起動中(pidfile の pid が生存)なら二重起動しない。
- **`poc_server` は起動時に `rustc` で `src/main.rs` をコンパイル**(`workspace/bridge` を作る)。§4 の runtime が要る。
  `$RUSTC`(`$DENWAMATE_PRIVATE/.sortie-env/runtime/usr/lib/rust-1.93/bin/rustc`)が無ければ、
  `denwamate-start` は**既存 `tools/setup_poc.sh` を一度だけ自動実行**(no sudo・私的領域)してから起動する
  (自分で先に `sh <app>/tools/setup_poc.sh` してもよい)。用意できず `$RUSTC` が無ければ失敗。
- 画面: `http://127.0.0.1:<port>/` (ループバック)。起動完了は pidfile + HTTP 200 で確認する。
- env 上書き: `DENWAMATE_APP`, `DENWAMATE_PRIVATE`, `DENWAMATE_PORT`(生成env file の既定より優先)。
- `umask 022`; `DENWAMATE_PRIVATE` は絶対path必須(mode 0700 を推奨; `PrivateKeyStore` が親dirの安全性を検査)。
- `.sortie-env/python` が無い/不完全、`tools/start_wsl_poc.sh` が無い、`DENWAMATE_PORT` 非数値なら失敗。

## 3. 停止 `denwamate-stop`

```sh
<app>/bin/denwamate-stop
```

- **自分が起動した pid だけ止める。** `$DENWAMATE_PRIVATE/denwamate.pid` の**数値pid**を読み、
  その pid のみ `kill`(SIGTERM)。**他のプロセスは絶対に止めない**(8765/8766 等の既存サービスは無関係)。
- **pid再利用ガード。** `/proc/<pid>/cmdline` が `poc_server.py` / `start_wsl_poc.sh` / `$DENWAMATE_APP`
  を含むことを確認し、合わなければ kill しない(`/proc` 無しなら pidfile を信じる)。
- `poc_server` は SIGTERM で `server.shutdown`(通話中なら終話・保存してから終了)。最大35秒待ち、止まらなければ**強制終了せず**失敗(終了コード1)として表示し、pidfile を残す。
  **zombie(`Z`)は停止済み扱い**。停止を確認できたら pidfile を削除。未起動(pidfile無し/生存pid無し)は no-op 成功。
  終了後は `kill -0 <pid>` が失敗(プロセス消滅)。

## 4. Rust ブリッジ(`src/main.rs`)と Asterisk: Ubuntu単体で必須か? (実測)

**既存 `poc_server.py` を読んで確認し、実際に動かして確かめた。**

### Rust ブリッジ (`src/main.rs`, `lab.RUSTC`)

- `poc_server.Console.__init__` は**毎回** `subprocess.Popen([$RUSTC, "--edition=2021", src/main.rs, "-o", workspace/bridge])`
  して `src/main.rs` をコンパイルする(timeout 90s)。`lab.RUSTC =
  $DENWAMATE_RUNTIME/usr/lib/rust-1.93/bin/rustc`, `RUNTIME =
  ${DENWAMATE_RUNTIME:-$DENWAMATE_PRIVATE/.sortie-env/runtime}`。
- **`rustc` が無いと `poc_server` は `FileNotFoundError ... rustc` で終了し、HTTP画面すら出ない(実測)。**
- **`src/main.rs` 自体は "Experimental loopback-only AudioSocket bridge. Not a product service."**。
  ビルドのためだけなら Asterisk 不要だが、**`rustc`(Rust 1.93.1)は起動に必須**。コンパイル済み `bridge` を
  事前配置しても `rustc` の呼び出し自体は行われる。
- → 当初「任意」としたが、**実測上 `rustc 1.93.1` は Ubuntu単体の起動に必須**。`src/main.rs` のブリッジ**機能**が
  必須か(通話用途)は別。既存 `tools/setup_poc.sh`(下記)で用意する。**新しいテスト専用機能は作らない。**

### Asterisk (`lab.ASTERISK`, 模擬SIP通話)

- **コンソール提供/HTTP 200 には Asterisk は不要(実測)。**
- **`模擬SIP（実Asterisk）` 通話**(`Console.start_call`)、`tools/check_poc.py`(=`check_registration` 含む)、
  `tools/check_console.py`、`tools/check_browser.py` の通話部分、`tools/check_incoming.py` 等の
  **通話/実SIP系**は Asterisk 必須。`lab.check(ASTERISK.is_file() and MODULES.is_dir())`。
- 実電話着信にはさらに Asterisk の SIP/trunk・HGW/携帯・回線設定が必要だが、**このPoCは trunk・登録を有効化せず、
  実回線は未検証**。「Asterisk が居る」≠「電話につながる」。

### 既存手順 `tools/setup_poc.sh`(任意・Asterisk/Rust runtime。sudo不要)

```sh
DENWAMATE_PRIVATE=<app.../private> sh <app>/tools/setup_poc.sh
# runtime -> $DENWAMATE_PRIVATE/.sortie-env/runtime
#   usr/lib/rust-1.93/bin/rustc (1.93.1), usr/sbin/asterisk (22.5.2), asterisk modules, ...
```

- **Ubuntu 26.04 amd64 のみ**(dpkg architecture + os-release 確認)。**apt-get download + dpkg-deb** + 対象shared lib が要る。
  **ネットワーク + apt repo** 必須。**固定版**(`asterisk 1:22.5.2...`, `rustc-1.93 1.93.1+dfsg-0ubuntu6` 等)を取得。
- 既存の互換 runtime は再利用し、**不完全・非互換なら上書きせず停止**。**システム package は変更しない・sudo不要**。
- 実測(この環境 Ubuntu 26.04.1 amd64): `apt-get download` ~80MB → `Private runtime ready`, `rustc 1.93.1`, `Asterisk 22.5.2...`, exit 0。
- `DENWAMATE_RUNTIME` で runtime 場所を変更可(`check_poc` も同env)。
- **Ubuntu-alone の起動に rustc が必須**だが、その用意はこの既存手順で行う(実測)。
  `denwamate-start` は `$RUSTC` が無いとき**この `tools/setup_poc.sh` を一度だけ自動実行**してから起動する(§2)。
  **install.sh 自体は Python 環境だけを用意し、setup_poc を強制はしない。** 明示実行も可。**配布物の権利整理は別途**(`docs/poc-local.md` 記載)。

## 5. desktop entry

- `--no-desktop-entry` が無ければ `${XDG_DATA_HOME:-$HOME/.local/share}/applications/denwamate.desktop` を作る(既存なら上書きせず停止。`update-desktop-database` はあれば実行)。
- `Exec=<app>/bin/denwamate-start --open`: メニューから選ぶと受付を起動し、画面が応答したらブラウザで `http://127.0.0.1:<port>/` を開く。すでに起動中なら画面を開くだけ。**電話の着信待受を自動で始める意味ではない**。
- 使うブラウザは `install.sh --browser CMD` で選べる(既定は `xdg-open`、つまりデスクトップの既定ブラウザ)。既定ブラウザがWebブラウザ以外のアプリになっている環境では `--browser firefox` などを指定する。
- `Icon=<app>/installer/ubuntu/denwamate.png`: メニューのアイコン(v0.3.2から。Windows版・受付画面と同じ図柄)。
- 右クリックの操作に「DenwaMateを停止」(`denwamate-stop`)がある。
- receipt に記録され、`uninstall.sh` で削除される。

### Kubuntu(Plasma)での確認(2026-12-03、本人の了承のうえ)

Kubuntu 26.04 の Plasma(Wayland)セッションで、隔離ディレクトリ(`/home/user/_temp/DenwaMate-installer-test/desktop`)、ポート8796、APIキーなしで確認した(`run-ubuntu-desktop-check.sh`、リポジトリ外の検証スクリプト)。

1. `install.sh --browser firefox` で導入し、メニュー項目(`~/.local/share/applications/denwamate.desktop`)ができた。
2. Plasma のメニュー起動と同じ `kioclient exec` で起動し、受付画面が本人の Firefox に表示された(画面写真で確認)。
3. 自動操作した Firefox の窓で「非課金の模擬体験」→「合成音で準備」(マイク不使用)→「人間側へ模擬交代」を行い、ブラウザが通話音を再生し、PipeWire に Firefox の再生ストリームが出た。**本人が耳で聞こえたことを確認した。**
4. 停止し、`uninstall.sh --remove-private-data`(テスト専用データ)でメニュー項目と導入物が消えた。

見つかって直したこと: 以前の起動入口はサーバーを裏で起動するだけで画面を開かなかった(メニューから選んでも何も見えない)。また、この環境の既定ブラウザは ChatGPT アプリだったため、ブラウザを選べるようにした。

## 6. 削除 `uninstall.sh`

```sh
sh /path/to/DenwaMate/installer/ubuntu/uninstall.sh \
    --prefix <app>            # install.json のある導入先。既定 ${XDG_DATA_HOME:-~/.local/share}/denwamate/app
    [--remove-private-data]   # 既定はOFF。私的データを消すのはこのときだけ
    [--keep-firewall]         # 更新用。固定電話のufw規則を残す
```

1. `denwamate-stop` で**自分の起動分だけ停止**。停止を確認できなければ**何も削除せず中止**する。
2. **受領記録 `install.json` の `created` に載った自作物だけ削除**:
   - recorded file/symlink 削除 → recorded tree(`.sortie-env/python` venv 等)root 削除 →
     recorded **空dir**を深い順 `rmdir`(非空は残す) → `<app>` を空なら削除。
   - **記録外は残す**(`<app>`/`<private>` に置いた未記録ファイルは残る)。`<app>` 自体も未記録内容があれば残る。
   - `runtime`(Asterisk/Rust)は、`denwamate-start` がこの導入のために `setup_poc.sh` で用意したもの(目印 `.denwamate-provisioned-for` がこのアプリを指すもの)だけ削除。自分で用意した runtime は残る。
3. **私的データは既定で残す**: `application-private`(APIキー)、`budget-private`、受付履歴・`reception-history`、
   transcript、`runs`, `logs`, 自分で用意した `$DENWAMATE_PRIVATE/.sortie-env/runtime`, `downloads`, `<private>` 自体。
   **`--remove-private-data` のときだけ `<private>` 全体を削除**(明示)。ただし導入前から存在した `<private>` は削除しない。
4. **受領記録に無いもの・他人のものには触れない。** 安全のため `/`, `$HOME`, `""` を削除対象にしない。
5. `python3` で `install.json` を読む。固定電話のufw規則を導入時に追加していた場合だけ、記録にある規則を `sudo ufw delete allow ...` で削除する（`--keep-firewall` のときは残す）。それ以外は**sudo不要。**

## 7. 非課金チェック & 検証 (実測)

**必須E2E(実物・隔離・非課金):**

```sh
sh /home/user/_temp/DenwaMate-installer-test/run-ubuntu-installer-e2e.sh
# 最後に PASS / FAIL と終了コード。`sh` で実行。何度でも再実行可。
```

(この検証スクリプトは**リポジトリには入れない**。一時領域 `/home/user/_temp/DenwaMate-installer-test` 用。
開始時に**前回の隔離領域 `$WORK` だけ**掃除。**APIキーを設定しない・課金connectorに接続しない・
電話・SIP登録・発信しない。** `XDG_DATA_HOME`/`--prefix`/`--private` を隔離領域へ。**ポート 8795(8765/8766以外)**。
`PYTHONDONTWRITEBYTECODE=1`, `umask 022`, `$PRIVATE` mode 0700。他の `/home/user/_dev/DenwaMate*` /
`/home/user/_temp/DenwaMate` / 稼働プロセス / push に触れない。)

E2E が確認すること(この環境で実行、`PASS`, exit 0、再実行可):

1. `install.sh` exit 0; `install.json`; `denwamate-start/stop`; `tools/start_wsl_poc.sh`; `web/`; `src/main.rs`;
   `fixtures/`; venv `websockets==15.0.1`; no `.git`; no private/secret artifact。
2. `DENWAMATE_PRIVATE=$PRIVATE sh <app>/tools/setup_poc.sh`(既存・no sudo・隔離)exit 0。
3. `denwamate-start` exit 0; pidfile 数値; **HTTP 200** `http://127.0.0.1:8795/` body に DenwaMate; port!=8765/8766。
4. `denwamate-stop` exit 0; **pid 消滅**; pidfile 削除。
5. `uninstall.sh --prefix` exit 0; **recorded 削除**(app/tools/web/src/fixtures/docs/bin/install.json/venv/pidfile/desktop);
   **unrecorded 残る**; **`$private` 残る**。

### 導入済みツリーで回す既存の非課金チェック(APIキー不読・不接続。実測)

```sh
cd <app>
DENWAMATE_PRIVATE=<private> PYTHONDONTWRITEBYTECODE=1 <venv>/bin/python -B tools/check_voice_contract.py   # 74 tests OK
DENWAMATE_PRIVATE=<private> PYTHONDONTWRITEBYTECODE=1 <venv>/bin/python -B tools/check_readiness.py        # 4 tests OK
DENWAMATE_PRIVATE=<private> PYTHONDONTWRITEBYTECODE=1 <venv>/bin/python -B tools/check_browser.py --caller-only
        # no_live_connector。Firefox161 + geckodriver + private rustc runtime。PASS。実mic不使用・合成PCM
```

- `check_voice_contract.py`: "Local GPT-Live contract checks; never contacts OpenAI or reads a key."
  `no_live_connector`/MemoryTransport で非課金を固定。**Asterisk/Rust runtime 不要**(この環境で実測)。
- `check_readiness.py`: "Check diagnostic interpretation, not hardware compatibility." 実機合格ではない。
- `check_browser.py --caller-only`: `no_live_connector`(API connector を起動させない)。**Firefox + geckodriver +
  private rustc runtime 必要**(実測 `/snap/firefox/...`, Ubuntu snap firefox 161.0)。**合成音声**。実mic/実Asterisk通話経路の
  `check_browser` 全体・`check_poc.py`(Firefox + Asterisk/Rust + 多数)は**重い**(別途。下記)。
- `check_poc.py`(全体)は `RUSTC`+`ASTERISK`+`MODULES` + `setup_poc.sh` + Firefox + `check_incoming` 等で**重く**、
  この環境の隔離検証では回していない。`tools/check_console.py` / 通話系は **Asterisk必須**。
  **`check_poc.py` の通過は本インストーラーの検証範囲外**。`check_voice_contract` はその一部(`check_poc.main` の後段)。
- **この環境での `check_browser`/`check_console`/`check_poc` の結果**: runtime未配置時は `...rustc` `FileNotFoundError`;
  runtime配置後 `check_browser --caller-only` PASS(実測); `check_console`/`check_poc` 全体は**未確認**(§9)。

## 8. Ubuntu単体で使える機能 / 使えない機能

**判定根拠**: 既存 `poc_server.py`/`check_poc.py`/`start_wsl_poc.sh` + `docs/poc-local.md`/`docs/browser-poc.md`/
`docs/windows-poc.md`/`docs/mobile-phone-handoff.md` + **この環境で実際に動かした結果(§7)**。
「実測」= 本環境で確認、「コード上」= ソースで確認、「未確認」= 動かしていない。

### Ubuntu単体で使える(このPoCの範囲・非課金・ローカル)

- **固定電話（ひかり電話のルーター）の受付**（v0.3.0から。WSL不要。模擬ルーター＋実Asteriskで机上確認: `tools/check_fixed_line.py`。実ルーターは未確認）。
- **sudo不要・システム変更なしのユーザー導入/削除**(本インストーラー。実測。固定電話用のufw許可だけは、本人が `y` と答えたときにsudoを使う)。
- **ループバックのブラウザ受付コンソール** `http://127.0.0.1:<port>/`、`GET /`→**200**、Japanese web UI(`web/`)、
  リアルタイムWS制御、受付状態、transcript、readiness、有人交代操作の**UI**(コンソール上。実測 HTTP200)。
- **非課金mock transport**(既定 `mock`/`memory`/`websocket` 合成)、**合成fixture**(`fixtures/`、合成SIP、合成PCM)、
  **架空データ**。実APIキー無しで起動(実測)。
- **私的保存**: `DENWAMATE_PRIVATE` 配下、`PrivateKeyStore`(mode0700・所有者・no symlink・`O_NOFOLLOW`)、
  `ReceptionHistory`/transcript、**APIキー保存の機能**(`application-private/api-key`, 0600; **本検証ではキー未設定**)、
  **予算台帳 `BudgetLedger`**(有料開始の保護; **有料開始していない**)。
- **診断**: `check_readiness`/`probe_readiness`, `check_voice_contract`, `check_browser --caller-only`(Firefox),
  `check_pipewire_routes.py`(**Linux PipeWire のオプトイン**・**物理mic不使用**・自分で起動した2系統の仮想経路のみ;
  Ubuntu単体での実利用可否は**未確認**), `check_poc.py`/`check_console.py`(Asterisk/Rust配置時;**未完全確認**)。
- **任意の実Asterisk+Rust の合成SIP経路**(`tools/setup_poc.sh` + `模擬SIP（実Asterisk）`)。**Ubuntu 26.04 amd64 + 固定版 +
  no sudo + ネットワーク**。実測 runtime は作れる(`rustc1.93.1`/`Asterisk22.5.2`)。**実回線ではなくループバック模擬**。
  **通話音声品質・実機・実AI下の挙動は未確認**。
- **任意の実AI接続**は**ユーザーが自分のキー・条件を明示した場合のみ**(本インストーラー/本検証は**接続しない・キー未設定**)。
  `DENWAMATE_REQUIRE_PRIOR_BUDGET=1`。**実AI受付の成功は未検証**。
- **desktop entry**(`~/.local/share/applications`, `--no-desktop-entry`)。**起動のみ**。

### Ubuntu単体では使えない / 使えないもの (Windows専用・未実装・未検証)

- **Windows通話worker**: `tools/windows_phone/worker.cpp` + `worker_link.*`, `registration.hpp`, `media.hpp`,
  `phone_call.hpp`, `closing.hpp`, `unanswered.hpp`, `lifecycle_peer.cpp`, `activation_pipe.hpp`, `normal_standby.hpp`...
  **Windows (Win32/WinRT) 専用**。**実電話API・双方向媒体・登録は本PoCでも未実証**。
- **Windows AppX/パッケージ**: `tools/windows_phone/AppxManifest.xml`, `Assets/`, `NormalRelay.cs`, `WorkerAlias.cs`,
  `build_package.ps1`, `check.ps1`, `normal_parent.ps1`, `normal_release.py`, `package_status.py`,
  `install_headset_switch.ps1`... **Windows 専用**。
- **Windows launcher / Windows配布**: `tools/windows_launcher.py`, `tools/make_windows_bundle.py`,
  `tools/check_windows_launcher.py`, `docs/windows-*.md`, `docs/windows-phone-render-*.md`。
  `windows_launcher.py` は `cmd.exe`/`powershell.exe`/`/mnt/c`/Microsoft Edge を使う **Windows/WSL2 専用**。
  `make_windows_bundle.py` の ZIP は**ソース+合成fixtureのみ・Windowsインストーラーではない**。
  **`distribution/windows-ubuntu` の旧資産は完成品ではない**(このworktreeにも無い)。
- **WSL/Windows相互**: `docs/windows-poc.md` の WSL2・Windows↔Linux 連携。**Ubuntu単体では対象外**。
- **スマホ受付**: `docs/mobile-phone-handoff.md`, `docs/fixed-line-handset-handoff.md`, `docs/architecture.md` の
  携帯案。`chan_mobile` は **`noload`**、Bluetooth HFP/SCO・通話媒体・着信制御・Windows stack・Phone Link・CallCenter...
  **本インストーラーは何も有効化しない**。`tools/mobile_adapter.py`/`mobile_profile.py`/`setup_mobile.py` 等の
  mobile系は**実機未検証**。**スマホ受付はUbuntu単体では使えない**。
- **ヘッドセット切替**: Windows `headset_switch.ps1`(`tools/windows_phone`)+ Windows音声API は **Windows専用**。
  Ubuntu での**人への音声交代先=実PCヘッドセットへのルーティング切替**、実ヘッドセット聴取・エコー・遅延等は**未検証**。
  `check_pipewire_routes.py` は **Linux PipeWire オプトイン・非物理mic・2仮想経路**であって**実ヘッドセット切替の合格ではない**。
  合成・模擬の「交代」イベント≠実ヘッドセット切替。
- **実電話着信 / 実回線**: 固定・携帯の実着信、SIP登録、trunk、HGW/携帯連携、発信。**このPoCは無認証ローカル試験用で、
  trunk・登録を有効化しない**。実データ・実回線・業務利用に使わない(`docs/poc-local.md`, `docs/browser-poc.md`)。
- **有料/実AIの保証**: 実OpenAI/Gemini等、自然な実通話受付、実音声認識・生成、聴取保証、課金上限保証。**未実装/未検証**。
- **本番**: 認証、セキュリティ/プライバシー本格設計、多人数、公開。**PoC**。

## 9. 未確認・今回未実施

- Plasma の画面上でメニューを人の手でクリックする操作そのもの(確認は同じ仕組みの `kioclient exec`)、既定ブラウザ(`xdg-open`)での表示、マイクを使う模擬体験は未確認。**Ubuntu 26.04 以外**の版での動作も**未確認**(`tools/setup_poc.sh` は 26.04 amd64 固定)。
- Cコンパイラ(gcc)が無い Ubuntu では、受付の起動時のブリッジのビルドに失敗する見込み(Ubuntu版はビルド済みブリッジを同梱しない。未確認)。
- `tools/check_poc.py`(全体)、`tools/check_console.py`、`tools/check_browser.py`(全体、caller-only 以外)、
  `tools/check_incoming.py`、`check_registration.py`、`check_trial_media.py` の**完全通過は未確認**(Asterisk/Rust + Firefox +
  多数のシナリオ; 重い)。本検証では `check_voice_contract` + `check_readiness` + `check_browser --caller-only` を実測。
- `check_pipewire_routes.py` の**実ヘッドセット切替**、`check_poc.py` の**実ヘッドセット/実AI下交代**は**未検証**。
- `--without-pip` + vendored websockets の形は未使用(本実装は `--system-site-packages` + pip fallback。
  要件の `--without-pip`+15.0.1 形との整合は**未検証**)。system websockets が15.0.1でない環境で pip fallback が
  ネットワーク無しで失敗するかは**未確認**(この環境は system 15.0.1)。
- `tools/setup_poc.sh` の**ネットワーク無し**・非26.04・非amd64での挙動は**未確認**(明示失敗する設計)。
- 実機電話登録・SIP登録・発信・有料API・実APIキー・実履歴の移送は**一切実施していない**(禁止)。
- 通信を遮断した状態(オフライン)での導入、別のPCでの導入は**未確認**。
- `git archive HEAD` は **committed 状態**を展開。未commit変更は含まれない(git 無い場合は tar-copy fallback)。

## 10. 実測環境

Ubuntu 26.04.1 LTS (Resolute Raccoon) amd64 / Python 3.14.4 / websockets 15.0.1 /
rustc 1.93.1 + Asterisk 22.5.2~dfsg (`tools/setup_poc.sh` 私有抽出) / Firefox 161.0 snap + geckodriver 0.37.1 /
Linux。`DENWAMATE_PRIVATE` は `$.../private` (mode0700)。`umask 022`。`PYTHONDONTWRITEBYTECODE=1`。
port 8795。隔離 `/home/user/_temp/DenwaMate-installer-test`。**APIキー未設定・課金connector未接続・電話未実施・
現用WSL/8765/8766/既存サービス/`_temp/DenwaMate` 不変更。**
