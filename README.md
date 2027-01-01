# synapseconnect-skills

SynapseConnect（組織の記憶）を Claude から使うための公式スキル集です。
Claude Code の plugin marketplace 形式で配布しています。Claude.ai / Claude Desktop でも同じ SKILL.md をスキルとして利用できます。

## 収録プラグイン

| プラグイン | 対象 | 中身 |
|---|---|---|
| `sc-skills` | 利用者 | 基本: `load-synapse`（記憶の検索）・`save-synapse`（記憶の記録）／応用: `news-synapse`（ニュース収集）・`meeting-synapse`（会議メモ記録）・`synapse-request`（依頼）・`synapse-progress`（進捗）・`synapse-pairs`（対集計）・`synapse-team-week`（チーム週次）・`synapse-share`（安全な配信）・`book-synapse`（本の読み方）・`catalog-synapse`（棚の目録）・`build-brain`（個人 Brain の組み立て）／`help-synapse`（ヘルプ窓口） |
| `sc-ops` | 導入・管理担当 | `adopt-synapse` — 導入の伴走。使う範囲（個人・部門・会社全体）を確かめ、棚の構成を提案し、Console か管理 MCP での設定・初期データの投入・継続投入のスケジュールタスク・使い道（Artifact・タスク・スキル）の提案と作成まで進める<br>`setting-synapse` — 環境確認から記録・読み込み頻度のヒアリングまで対話で行い、SynapseConnect を最適に使うシステムプロンプトを作成・設定案内する |<br>`book-upload` — 運営者が目録の表（CSV）から中央図書館へ本をまとめて入れる。手元の命令 `scripts/sc_book_upload.py` が運営者本人のログインで運営 MCP を呼び、PDF を券で Storage に直接上げる（PDF と券はチャットを通らない）

## 前提

1. SynapseConnect の MCP コネクタに接続済みであること（接続手順は提供元の接続ガイド参照）。
2. 基本ルール（システムプロンプト）を設定済みであること。基本ルールが「いつ動くか」を決め、
   本リポジトリのスキルが「どうやるか」を決める2層構成です。基本ルール全文は
   `plugins/sc-ops/skills/setting-synapse/references/base-rules.md` にあります。
3. グループの実名・ID などの固有値はスキルに含まれません。**0.8 以降、設定メモは任意（上書き用）です。**
   無ければ各スキルが `list_groups` から棚を自動解決し、選んだ結果を `.synapse/shelves.json` に保存します
   （優先順位: 設定メモ > `.synapse/shelves.json` > `list_groups` の自動解決 > 既定）。
   決め打ちしたい棚・宛先表・上限があるときだけ、`docs/config-template.md` を写して
   「設定メモ」を1枚作り、プロジェクトのナレッジ（Claude Code なら CLAUDE.md の1節）に置いてください。

## 導入

- **Claude Code**:
  ```
  /plugin marketplace add solon-inc/synapseconnect-skills
  /plugin install sc-skills@synapseconnect-skills
  ```
  （導入・管理担当は `sc-ops@synapseconnect-skills` も）
- **Claude.ai（チャット）/ Claude Desktop**: `plugins/sc-skills/skills/` 配下の各スキルフォルダを
  zip にして「設定 → Skills」からアップロード。Team/Enterprise は組織一括配布（Organization-provisioned skills）が使えます。
- スキルのアップロードが使えない環境では、SKILL.md 本文をプロジェクトの指示欄・ナレッジに貼っても同じ効果があります。

## 更新

- 各プラグインの `plugin.json` の `version` で版を管理します。
- Claude Code は `/plugin marketplace update synapseconnect-skills` で更新（自動更新も既定で有効）。
  更新したあと、開いているセッションに反映するには `/reload-plugins` を実行する（新しいセッションでは不要）。
- zip 導入の場合は、新しい zip を再アップロードしてください。

## ライセンス

© Solon Inc. All rights reserved.
本スキル集は SynapseConnect 利用者向けに提供しています。再配布・改変配布はご相談ください。
