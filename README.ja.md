# little-c-cat-rsi

[English](README.md) | [简体中文](README.zh-CN.md) | **日本語**

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Tests](https://img.shields.io/badge/tests-152%20passed-38d9a9)](tests/unit)
[![MCP](https://img.shields.io/badge/MCP-JSON--RPC%202.0-7da6ff)](packages/rsi-core/src/rsi/mcp/server.py)
[![OpenAI Compatible](https://img.shields.io/badge/Serving-OpenAI%20API-f5b74f)](packages/rsi-core/src/rsi/hosting/manager.py)
[![Sponsor](https://img.shields.io/badge/Sponsor-%E2%9D%A4-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/danmuking)

業務非依存で本番運用に対応した **再帰的自己改善（RSI）コントロールプレーン & 評価プラットフォーム**。

**成果物の実行方法**、**変更可能なファイル範囲（`mutable`）**、**Badcase / 評価ロジック** の3点を渡すだけで、データ投入・マルチアルゴリズム進化・隔離サンドボックス評価・Holdout 検証・ホスト型推論サービング・オンライン Badcase 還流までの閉ループを自動化します。

![RSI Observatory — 概要と 8 ステージ・クロノメーター](docs/images/01-overview-chronometer.png)

<details>
<summary><b>その他の UI スクリーンショット</b>（トレンド、能力スライス、HITL 回帰レポート、ホスティング & AI コパイロット）</summary>

| 進化トレンドとコスト管理 | 能力スライス診断（ポーラーローズ） |
| :---: | :---: |
| ![トレンド](docs/images/02-trends-oscilloscope.png) | ![スライス](docs/images/03-slices-polar-rose.png) |
| **ケース単位の回帰比較と HITL 介入** | **ホスト型プレイグラウンド & 内蔵 AI コパイロット** |
| ![HITL](docs/images/04-control-hitl-regression.png) | ![ホスティングとコパイロット](docs/images/05-hosting-and-copilot.png) |

</details>

---

## 主な機能

- **低コスト導入 & オープンソース小型データセット**：Web UI / `rsi onboard` から CSV/JSONL を取り込み、PII マスキング・層化分割・7 種のゼロ依存スコアラー（リトライ・複数審判投票付き `llm_judge` を含む）を自動構成。[オープンソース小型データセット](examples/datasets/README.md)（GSM8K / MBPP / Banking77 / TruthfulQA）および [6 アルゴリズム比較ベンチマーク](docs/BENCHMARKS.md) 同梱。
- **10 種類の主流 Coding Agent 対応**：**Antigravity** (`agy`)、**Claude Code** (`claude`)、**OpenAI Codex** (`codex`)、**Cursor** (`cursor-agent`)、**Gemini CLI** (`gemini`)、**OpenCode**、**Aider**、**Pi Agent** および汎用 `command` テンプレートをネイティブ統合。ブラウザ上で CLI 導入状態の自動検知と設定切り替えが可能。
- **6 種類のプラグイン型進化アルゴリズム**：`hill_climb`、`harness2`（並列 Propose-Probe-Compose + `EXPERIENCE.md`）、`gepa`（パレート最適プール + 交叉）、`successive_halving`、`hyperband`（[arXiv:1603.06560](https://arxiv.org/abs/1603.06560)）、`map_elites`（マルチアイランド QD、[arXiv:1504.04909](https://arxiv.org/abs/1504.04909)）を搭載。オプションで **ACE Playbook メモリ**（[arXiv:2510.04618](https://arxiv.org/abs/2510.04618)）にも対応。
- **多目的ハード制約と不正防止ガードレール**：レイテンシ・形式・安全性のハード制約（`gate.constraints`）、オフライン Docker サンドボックス（`--network none`）、ホスト側 `PolicyProxyServer`、`diff_guard` による Reward Hacking 検知。
- **コスト・信頼性ガバナンス**：コスト / Token / 実行時間の3次元サーキットブレーカー、コンテンツアドレス型評価キャッシュ、SQLite WAL + JSONL によるクラッシュ耐性チェックポイント。
- **デプロイ・ホスティング・フィードバック循環**：ケース単位の回帰レポート付き ZIP/PR エクスポート、ロールバック対応の OpenAI 互換 API（`/v1/chat/completions`）、オンライン Badcase 還流によるデータセットバージョニング（`v2`, `v3`, …）。
- **エージェントネイティブ制御**：HITL 確認カード付き Web **AI コパイロット**、および Claude Code / Cursor / Antigravity 向けの JSON-RPC 2.0 stdio **MCP サーバー**（`rsi mcp`）。

---

## クイックスタート

必要環境：**Linux / WSL 2**、**Python 3.12+**、**[uv](https://docs.astral.sh/uv/)**、**git**、**Docker**（オフラインコンテナ評価時）。

```bash
uv sync --all-packages
cd web && npm install && npm run build && cd ..
uv run rsi serve --adapter examples/toy/log_parse --port 8765
```

ブラウザで `http://127.0.0.1:8765` を開きます（デモデータ読込ボタンから API キー不要で試用可能）。

### 基本的な CLI ワークフロー

```bash
# 1. 本番 Badcase の取り込み -> PII マスキング -> 層化分割
uv run rsi onboard --source badcases.csv --out adapters/my_biz --scorer json_schema --algo hyperband

# 2. 進化実行、リリースバンドル出力、または OpenAI 互換エンドポイント公開
uv run rsi run --adapter adapters/my_biz --rounds 10
uv run rsi export --adapter adapters/my_biz --out ./release_my_biz
uv run rsi host --adapter adapters/my_biz --publish
```

### MCP サーバー設定

```json
{
  "mcpServers": {
    "little-c-cat-rsi": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/little-c-cat-rsi", "rsi", "mcp", "--adapter", "examples/toy/log_parse"]
    }
  }
}
```

<details>
<summary><b>CLI リファレンス & テスト実行</b></summary>

| コマンド | 概要 |
| :--- | :--- |
| `rsi onboard` / `rsi new-adapter` | CSV/JSONL からアダプター生成、または空テンプレート作成 |
| `rsi validate` / `rsi baseline` | 契約スキーマ検証とベースラインスコア記録 |
| `rsi run` / `rsi status` / `rsi report` | 進化ラウンド実行、チャンピオン状態・台帳の確認 |
| `rsi intervene` / `rsi overseer` | ファイルロック、ルール追加、ラウンド却下、停滞アラート確認 |
| `rsi export` / `rsi host` / `rsi feedback` | PR バンドル出力、`/v1/chat/completions` 公開、Badcase マージ |
| `rsi serve` / `rsi mcp` | Web Observatory + API 起動、または stdio MCP サーバー起動 |

```bash
uv run pytest tests/unit/ -v   # 152 件の高速ユニットテスト
```

</details>

---

## スポンサー & 支援

`little-c-cat-rsi` が開発・評価の効率化に役立った場合は、継続的なメンテナンスをご支援いただけると嬉しいです：

- **GitHub Sponsors**：[github.com/sponsors/danmuking](https://github.com/sponsors/danmuking)
- **Buy Me a Coffee**：[buymeacoffee.com/danmuking](https://buymeacoffee.com/danmuking) *（プレースホルダー）*
- **Ko-fi**：[ko-fi.com/danmuking](https://ko-fi.com/danmuking) *（プレースホルダー）*
- **Afdian (愛発電)**：[afdian.com/a/danmuking](https://afdian.com/a/danmuking) *（プレースホルダー）*

リポジトリへの **Star** や Issue・PR の投稿も大きな励みになります！
