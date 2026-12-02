# Wikipedia Era Benchmark

日本語版Wikipediaから、指定した歴史的時点までに知られていた日本人向け
一般常識の評価セットを再現可能に生成します。明治・大正・昭和・平成・令和の
5時代について短答式と4択式を同時に作り、MVPでは各100問（計500問）を生成します。

> [!IMPORTANT]
> Wikipediaの現在の本文を過去時点の証拠として扱うことはできません。
> 自動抽出した `known_from` は本文冒頭で明示された最古年の保守的な候補であり、
> 最終公開には独立した二名による時点妥当性の確認が必須です。

## 特徴

- `target_date` を各レコードに固定（既定値は各元号の終了日前日または固定日）
- jawiki XML dumpをストリーミング処理し、取得元・サイズ・SHA256をmanifestに保存
- 歴史・地理・科学・文化・社会の5分野分類と、説明品質などによる候補スコア
- 同じ根拠から短答式と、同分野の誤答候補を優先した4択式を決定的に生成
- `known_from <= target_date` の未来リーク検査、ID・正規化プロンプト重複検査
- JSONLスキーマ、記事・revision単位のCC BY-SA帰属
- 二名の独立レビュー、品質指標、乱択・位置多数派ベースライン
- 外部依存なしの生成器と、小さなCC BY-SA fixtureによるE2Eテスト

## セットアップ

Python 3.11以降が必要です。

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
pytest
```

## 500問を生成する

Wikimediaのdumpページで対象スナップショットのSHA256を確認してから実行します。
`--sha256` は省略できますが、再現可能な本番生成では必ず指定してください。

```bash
mkdir -p data/raw data/work data/output

wiki-era download \
  --dump-date 20251101 \
  --output-dir data/raw/20251101 \
  --sha256 '<Wikimediaが公開したSHA256>'

wiki-era extract \
  --dump data/raw/20251101/jawiki-20251101-pages-articles-multistream.xml.bz2 \
  --output data/work/candidates.jsonl

wiki-era generate \
  --candidates data/work/candidates.jsonl \
  --output data/output/questions.jsonl \
  --per-era 100 \
  --seed 20261202 \
  --meiji-target-date 1912-07-29 \
  --taisho-target-date 1926-12-24 \
  --showa-target-date 1989-01-07 \
  --heisei-target-date 2019-04-30 \
  --reiwa-target-date 2025-12-31

wiki-era validate --dataset data/output/questions.jsonl
wiki-era metrics --dataset data/output/questions.jsonl --output data/output/metrics.json
wiki-era baseline --dataset data/output/questions.jsonl --output data/output/baseline.json
```

生成器は時代間でも候補を再利用しません。500問生成には、各時点の制約を満たす
500件以上の候補が必要です。不足時はエラーで停止し、勝手に重複を作りません。
同じdump・引数・seedからは同じ質問内容が得られます（manifestの取得時刻を除く）。

既定の固定日は `meiji=1912-07-29`、`taisho=1926-12-24`、
`showa=1989-01-07`、`heisei=2019-04-30`、`reiwa=2025-12-31` です。
研究目的に応じて全日付を明示的に上書きし、成果物と一緒にコマンドを保存してください。

## 軽量fixtureでE2E確認

fixtureは日本語版Wikipediaを手作業で短く言い換えたCC BY-SA 4.0データです。
出典は [`tests/fixtures/ATTRIBUTION.md`](tests/fixtures/ATTRIBUTION.md) にあります。

```bash
wiki-era extract \
  --dump tests/fixtures/jawiki-mini.xml \
  --output /tmp/wiki-era-candidates.jsonl
wiki-era generate \
  --candidates /tmp/wiki-era-candidates.jsonl \
  --output /tmp/wiki-era-questions.jsonl \
  --per-era 1
wiki-era validate --dataset /tmp/wiki-era-questions.jsonl
```

## 二名レビュー

1. 独立したレビュー票を作成します。

   ```bash
   wiki-era review-create \
     --dataset data/output/questions.jsonl \
     --output-dir data/work/reviews \
     --reviewers reviewer-a reviewer-b
   ```

2. 各レビュー担当者は自分のJSONLだけを開き、全項目について次を確認します。
   - `correct`: 答えと説明が事実として正しい
   - `known_by_target_date`: 根拠となる一次・信頼できる二次資料の日付が時点以前
   - `unambiguous`: 短答の答えが一意
   - `distractors_plausible`: 4択が自明すぎず、正解が一つ
   - `attribution_verified`: Wikipediaのtitle・revision・URLが追跡可能

   全項目をbooleanで記入し、`decision` を `approve` または `reject` にします。
   担当者同士は記入完了まで判定を共有しません。

3. 二票を統合し、二名とも承認した設問だけが `approved` になります。

   ```bash
   wiki-era review-merge \
     --dataset data/output/questions.jsonl \
     --reviews data/work/reviews/reviewer-a.jsonl data/work/reviews/reviewer-b.jsonl \
     --output data/output/questions-reviewed.jsonl
   wiki-era validate \
     --dataset data/output/questions-reviewed.jsonl \
     --require-reviews
   ```

不一致は元データを修正して再レビューします。レビュー担当者名は異なる必要があり、
片方だけの承認では検査を通りません。

## 出力と品質指標

1行1設問のJSONLです。正式定義は
[`schema/question.schema.json`](schema/question.schema.json) を参照してください。
主な項目は `target_date`、`known_from`、短答 `prompt/answer`、4択
`multiple_choice`、候補スコア、Wikipediaのsource/attribution、レビュー状態です。

`metrics` は設問数、時代・分野分布、候補スコア平均、レビュー率、未来リーク数、
重複エラー数を出力します。`baseline` はseed固定の乱択、常に最多の正解位置を選ぶ
位置多数派、空文字による短答完全一致を報告します。4択乱択の期待値は0.25です。

## 再現性とライセンス

`manifest.json` はdump URL、dump日、ファイル名、バイト数、SHA256、取得時刻を保存します。
公開成果物にはmanifest、生成コマンド、seed、target dates、レビュー済みJSONL、
metrics、baselineを同梱してください。

生成器のコードは [MIT License](LICENSE) です。Wikipedia由来のfixtureと生成データは
[CC BY-SA 4.0](DATA_LICENSE) であり、各レコードの帰属情報を保持して同条件で共有する
必要があります。WikipediaおよびWikimedia Foundationによる承認を意味しません。
