# EventSceneMaster

ゲームのイベントシーンを作るツールです。AI がコマンドで場面を組み立て、人間が画面で確かめながら直します。できた場面は、ゲームで読み込める JSON と素材のフォルダに出力します。

イベントシーンは、アニメーション付きの 2D 人物、背景、メッセージ、音声で進みます。人物と背景は SpriteMaster、効果音は RetroSoundMaster、BGM は RetroMusicMaster で作ったものを取り込みます。

ゲームの中で場面を再生するプログラムは含みません。使うゲームエンジンに合わせて、別に用意してください。

## 導入

必要なものは、Windows 11、Python 3.13 以上、インターネット接続です。

1. [Python](https://www.python.org/) を導入し、PATH に登録します。
2. このフォルダの `setup.bat` をダブルクリックします。このフォルダの中だけに、必要なライブラリを導入します。
3. PowerShell でこのフォルダを開き、`"ok": true` と表示されることを確かめます。

```powershell
.\esm.bat --project Samples\EventScene\EventScene.esm.json validate
```

Python を更新した場合と、フォルダを別の場所へ移した場合は、`setup.bat` をもう一度実行してください。

## 画面で作る

`esm-gui.bat` をダブルクリックすると、プロジェクトを選ぶ画面が開きます。新しく作るか、既存のプロジェクトの `*.esm.json` を選びます。`*.esm.json` を `esm-gui.bat` へドラッグしても開けます。

見本の `Samples\EventScene\EventScene.esm.json` は、場面と素材の入っていない、フォルダ構成の例です。

| したいこと | 操作 |
| --- | --- |
| 場面を増やす | 「スクリプト追加」 |
| 画像と音声を取り込む | 「アセット追加」 |
| 命令を直す | 表の行を選び、入力欄を変えて「行に反映」 |
| 動きを確かめる | 「再生」 |
| ゲームに出力する場面を選ぶ | スクリプト一覧のチェックボックス |
| 保存、ゲームへの出力 | 「ファイル」の「保存」「デプロイ」 |

保存していない変更は、一定の間隔でバックアップします。間隔は「ファイル」の「バックアップ間隔」で選べます。

## AI に作ってもらう

コマンドを実行できる AI に、このフォルダを開いてもらい、次のように頼みます。ツール自体に AI は入っていません。

> 「（プロジェクトの場所）\MyGame.esm.json」に、村の入口の場面を作ってください。左に主人公、右に村人を表示し、村人が道を教える会話にしてください。使い方は AGENTS.md と documents/README.md で調べてください。

- 画面を開いたまま頼めます。AI の作業中は画面が暗くなって操作できず、終わると元に戻ります。
- 保存していない変更がある間に AI が作業を始めようとすると、「保存する」「保存せず作業」「キャンセル」から選べます。

## プロジェクトのフォルダ

ゲームごとに 1 つのフォルダを作ります。

```text
MyGame/
├── MyGame.esm.json      プロジェクトの管理ファイル
├── .EventSceneMaster/   編集用の原本
├── TextConversion/      画面に表示する命令名の表（使う場合）
└── EventScenes/         共通設定と、取り込んだ素材
```

`.EventSceneMaster` には編集中の原本が入っています。消さないでください。

## ゲームに出力する

画面の「デプロイ」か、次のコマンドで出力します。出力先に `EventScenes` フォルダができます。

```powershell
.\esm.bat --project （プロジェクトの場所） deploy --output （ゲームのフォルダ）
```

JSON の形式と、ゲーム側で必要な処理は、[正式仕様書](documents/02-Specification.md)の第 9 節に示します。

## 開発する人へ

仕様は [documents](documents/README.md) にあります。次のコマンドで、開発用のライブラリの導入と試験ができます。

```powershell
.\setup.bat --dev
```

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Copyright (c) 2026 DS-Works
