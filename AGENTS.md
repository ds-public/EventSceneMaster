# EventSceneMaster

EventSceneMaster は、ゲームのイベントシーンのスクリプトを作成するためのツールの開発プロジェクトである。文書は `documents/` に置き、一覧は [documents/README.md](documents/README.md) にある。

実装時は [仕様書](documents/02-Specification.md) と [イベント命令](documents/06-EventCommands.md) を参照する。複合スプライトの動きは [アニメーションの再生](documents/07-AnimationPlayback.md) に従う。

## 基本方針

- 主な作業者は AI とし、AI は CLI、人間は GUI でイベントスクリプトを作る。
- プレビューはエミュレーターであり、ゲームの再生ランタイムと素材の読み込みは、環境ごとに別途開発する。
- 素材は複製せず、ルートフォルダからの相対パスと ID の表で参照する。デプロイにも素材を含めない。
- 命令は今後も増やす。増やすときは [命令を増やすための設計](documents/06-EventCommands.md#4-命令を増やすための設計) に従い、`event_scene_master/commands.py` の定義と `event_scene_master/runtime.py` の処理だけを加える。画面、検証、CLI に命令ごとの分岐を書かない。
- `Samples/` は、ほかのツールのフォルダを参照せずに動くようにする。素材の複製を置き、修正はそれぞれの制作ツールで行う。

## 開発の進め方

動くものを作り、人間の確認を受けて仕様を見直すことを繰り返す。最初から細部まで決めない。段階ごとの内容は [要件定義](documents/05-Requirements.md) に示す。

## 起動用のバッチファイル

- `setup.bat`: 専用の Python 環境（`.venv/`）を作り、`requirements.txt` のライブラリを導入する。PATH の Python 3.13 以上を使う。最初に 1 回と、Python の更新後、フォルダの移動後に実行する。ほかのバッチは、この環境だけを使う。
- `esm.bat`: AI の操作用。`esm.bat --project <フォルダか *.esm.json> <コマンド>` で使い、結果を JSON で標準出力に返す。
- `esm-gui.bat`: 人間の操作用。引数がなければ選択画面を開き、フォルダか `*.esm.json` を渡すとそのプロジェクトを開く。

## フォルダの名前

RetroSoundMaster などのほかのツールに揃える。

- 利用者向けのフォルダは、単語の先頭を大文字にする（`Samples`、`Manual`、`ReleaseNote`）。
- 開発用と内部用のフォルダは小文字にし、単語は `_` でつなぐ（`documents`、`ai_temporary`）。本体は、`src` を挟まずに `event_scene_master` へ置く。

## 開発用のファイルの置き場所

削除してもソフトウェアの動作に問題がない、AI の作業用のフォルダとファイルは、`ai_temporary/` に集める。

- 自動試験（`ai_temporary/tests/`）と開発用ライブラリの一覧（`ai_temporary/requirements-dev.txt`）は繰り返し使うため、Git で管理する。片付けるときも消さない。
- 受け入れ検証の証跡は `ai_temporary/acceptance/` に置く。それ以外も含め、上の 2 つのほかは Git で管理しない。
- 試験は `setup.bat --dev` で準備し、`.venv\Scripts\python.exe -m pytest` で実行する。

## 更新のたびに行うこと

- 画面、操作、コマンドが変わった場合は、`documents/` の仕様書と `README.md` の該当する説明と、[マニュアル](Manual/index.html) の該当するページを直す。見た目が変わった場合は、`Manual/images/` の画像も撮り直す。
- [リリースノート](ReleaseNote/index.html) の、最も新しい版の見出しのすぐ下に、日付（`yyyy/mm/dd`）と更新内容を加える。時刻は書かない。同じ版に同じ日付があれば、その一覧の先頭に加える。
- バージョンは、人間から上げる指示があったときだけ変える。`SoftwareInfo.json` と `pyproject.toml` の `version` を同じ値にし、リリースノートのいちばん上に新しい版の見出しを加える。
- マニュアルとリリースノートは、GitHub Pages（`https://ds-public.github.io/EventSceneMaster/Manual/`）でも公開する。直下の `.nojekyll` は消さない。消すと、文書の `{{` を Jekyll が構文とみなし、公開に失敗する。

## 情報の保存先

- 原則として、ツールのフォルダの外に、ツールに関わる情報を残さない。レジストリ、利用者のフォルダ（`%APPDATA%`、`%LOCALAPPDATA%`、`%TEMP%` など）、ほかの OS の同様の場所も使わない。ツールのフォルダを消せば、すべて消えるようにする。利用者が場所を選んで作ったファイルは除く。
- すべてのプロジェクトに共通の個人用の設定と作業用のファイルは、ツールのフォルダ直下の `.system/` に置く。Git で管理しない。
- ファイルとフォルダを選ぶ画面は、Qt がレジストリに記録を残さないよう、`qt_dialogs.py` の `FileDialog` を使う。
- 外に保存しなければ動かない機能が必要になったら、実装する前に人間に確認する。
