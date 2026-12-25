# Mahjong Hand Score PoC

FastAPI + OpenAI (`gpt-4o-mini`) で、手牌画像から候補抽出し、和了点を返すPoCです。

## Quickstart

必要なPythonバージョンは3.14です。Dockerだけで起動する場合、ホスト側へのPython環境構築は不要です。

```bash
cp .env.example .env
./scripts/download_tiles.sh
docker compose up --build
```

ホスト上でテストやスクリプトを実行する場合:

```bash
python3.14 -m venv venv
venv/bin/python -m pip install --upgrade pip
venv/bin/python -m pip install -r requirements-dev.txt
venv/bin/python -m pytest -q
```

既存の`venv`がPython 3.9などで作成されている場合は、その環境を削除または別名へ退避してから
Python 3.14で作り直してください。バックエンドの言語選定理由は
[`docs/adr/0001-python-runtime.md`](docs/adr/0001-python-runtime.md)、Pythonのバージョンは
[`docs/adr/0002-python-3-14.md`](docs/adr/0002-python-3-14.md)に記録しています。
牌分類モデルの再学習（`ml/`）だけは、TensorFlow 2.15の都合でPython 3.11を使います。

開発時ホットリロード:

- `docker-compose.yml` は `uvicorn --reload` + `./app` のボリュームマウント設定済みです。
- `app/` 配下のコード変更は、保存後にコンテナ内で自動反映されます（通常はリビルド不要）。
- `requirements.txt` 変更時だけは再ビルドが必要です。

API docs:

- `http://localhost:8000/docs`
- `http://localhost:8000/` は案内レスポンスを返します
- `http://localhost:8000/score-ui` は点数算出UIです

設計資料:

- [製品・UI・システム全体設計](docs/tsumoai-product-ui-system-design.md)
- [モバイルナビゲーション仕様](docs/tsumoai-mobile-navigation-spec.md)
- [モバイルナビゲーション（draw.io）](docs/tsumoai-mobile-navigation.drawio)
- [画面レイアウト仕様](docs/tsumoai-screen-layout-spec.md)
- [画面レイアウト（draw.io）](docs/tsumoai-screen-layout.drawio)

Health check:

```bash
curl http://localhost:8000/health
```

### Google Cloud project settings

TsumoAIが操作するリソースのproject IDは `GCP_PROJECT=tsumoai` を正本とします。
`GOOGLE_CLOUD_PROJECT` または `GCLOUD_PROJECT` も設定されている場合、すべて同じ値でなければ
アプリは起動時に停止します。Application Default Credentials (ADC) から推定されるprojectは、
これらの明示値が1つもない場合だけfallbackとして使用します。

認証に使うgcloud configurationのactive projectと、処理対象projectは別の概念です。
ローカルのComposeは `.env` の `GCP_PROJECT` を `GOOGLE_CLOUD_PROJECT` に反映しますが、
手動のgcloudコマンドでは引き続き `--project=tsumoai` と `--region=asia-northeast1` を明示してください。

## Deploy (Google Cloud Run)

この構成は Cloud Run 向けに対応済みです（`Dockerfile` が `PORT` 環境変数で起動）。

### 1. 前提

- `gcloud` CLI インストール済み
- GCP プロジェクト作成済み
- 課金有効化済み
- `GCS_BUCKET_NAME`（フィードバック保存先）作成済み

### 2. 初回ログイン

```bash
gcloud auth login
gcloud auth application-default login
```

### 3. OpenAI APIキーを Secret Manager に登録（任意）

未登録でもデプロイ可能ですが、`/recognize` はダミー応答になります。

```bash
export PROJECT_ID="<your-gcp-project-id>"
export OPENAI_API_KEY="<your-openai-api-key>"

printf '%s' "${OPENAI_API_KEY}" | gcloud secrets create openai-api-key \
  --project "${PROJECT_ID}" \
  --replication-policy="automatic" \
  --data-file=-
```

すでに secret がある場合は新バージョン追加:

```bash
printf '%s' "${OPENAI_API_KEY}" | gcloud secrets versions add openai-api-key \
  --project "${PROJECT_ID}" \
  --data-file=-
```

### 4. デプロイ実行

デプロイはレビュー済みの `cloudbuild.yaml` を参照する Cloud Build トリガーだけで行います。
`gcloud run deploy --source` と Console のソースリポジトリ接続は、重複トリガーを作るため使用しません。
既定では 1 リージョン、min instances 0、max instances 1、CPU boost 無効、非公開です。

TsumoAI の正式なトリガーは、グローバルトリガーではなく `asia-northeast1` の
第2世代リポジトリ接続に登録されています。確認・実行時は必ずプロジェクトと
リージョンを明示します。リージョンを省略すると一覧が空に見えるため、
「トリガーが存在しない」と判断しないでください。

```bash
gcloud builds triggers list \
  --project=tsumoai \
  --region=asia-northeast1

gcloud builds triggers run tsumoai-deploy \
  --project=tsumoai \
  --region=asia-northeast1 \
  --branch=main
```

- トリガー名: `tsumoai-deploy`
- 対象リポジトリ: `fezzlk/TsumoAI`
- 対象ブランチ: `main`
- ビルド構成: `cloudbuild.yaml`
- GitHub接続: `tsumoai-github` / `tsumoai-repo`

デプロイ前には、上記の一覧結果が `tsumoai-deploy` の1件だけであることを確認します。
過去の `rmgpgab-` プレフィックスのConsole自動生成トリガーは再作成しません。

### 5. 動作確認

```bash
SERVICE_URL="$(gcloud run services describe "${SERVICE_NAME}" --region "${REGION}" --format='value(status.url)')"
curl "${SERVICE_URL}/health"
```

サービスは非公開なので、確認時は権限を持つ ID トークンを使用してください。

### 6. 精度の定期測定（Cloud Run Job）

`cloudbuild.yaml` は上記デプロイと同じビルドで、認識精度を評価する Cloud Run Job（`tsumoai-accuracy-eval`、既定名）も更新します。**現時点では Cloud Scheduler による自動実行は設定していません** — 必要なタイミングで以下のコマンドを手動実行してください（1回の実行で `/training-data` の精度推移グラフに1点データが追加されます）。

```bash
gcloud run jobs execute tsumoai-accuracy-eval --region="${REGION}" --wait
```

自動化したくなった場合は、以下の手順で Cloud Scheduler ジョブを追加すれば同じ Job を定期実行できます（未実施・任意）。追加すると Cloud Scheduler の課金（月3ジョブまで無料）と OpenAI API 呼び出しが定期的に発生するようになるため、実施前に費用を確認してください。

```bash
gcloud scheduler jobs create http tsumoai-accuracy-eval-trigger \
  --location="${REGION}" \
  --schedule="0 9 * * 1" \
  --time-zone="Asia/Tokyo" \
  --uri="https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT_ID}/jobs/tsumoai-accuracy-eval:run" \
  --http-method=POST \
  --oauth-service-account-email="${SERVICE_ACCOUNT}"
```

`${SERVICE_ACCOUNT}` に Job を実行する権限（`roles/run.invoker`、不足する場合は `roles/run.developer`）が無ければ付与してください:

```bash
gcloud run jobs add-iam-policy-binding tsumoai-accuracy-eval \
  --region="${REGION}" \
  --member="serviceAccount:${SERVICE_ACCOUNT}" \
  --role="roles/run.invoker"
```

**費用の目安（週1回実行を想定）**: Cloud Scheduler は月3ジョブまで無料枠（他にスケジューラジョブが無ければ実質¥0、`gcloud scheduler jobs list` で事前確認推奨）。Cloud Run Job の実行時間はごく短く無料枠内。評価セット（`data/recognition_eval_set.jsonl`、8件）の画像を OpenAI (`gpt-4o-mini`) に送るコストは月あたり数円〜十数円程度。**合計で月100円は超えない見込み**ですが、評価セットを大きく増やす場合は比例して増加します。頻度を上げる（毎日等）場合も同様に確認してください。

## Authentication and authorization

- 点数計算と牌認識は匿名利用可能です（画像 10 MiB、認識 20 回/分/IP）。
- フィードバック、データセット投稿、学習画像投稿は Firebase ID token が必要です。
- データ閲覧・削除、再学習、モデル承認には Firebase custom claim `admin: true` が必要です。
- `CORS_ORIGINS` は許可するオリジンをカンマ区切りで明示します。未設定時は cross-origin を許可しません。
- 学習完了時はモデル候補だけが作られ、管理者が承認するまで `models/latest.json` は更新されません。

## Endpoints

- `POST /api/v1/recognize`
  - `multipart/form-data`
  - fields: `image` (file), `game_id` (optional)
- `POST /api/v1/recognize-only/jobs`
  - `multipart/form-data`
  - fields: `image` (file), `game_id` (optional)
- `GET /api/v1/recognize-only/jobs/{job_id}`
- `POST /api/v1/recognize-only/jobs/{job_id}/cancel`
- `POST /api/v1/score`
  - `application/json`
- `POST /api/v1/tenpai/analyze`
  - ユーザーがテンパイ解析を選択した場合に、シャンテン数、有効牌、待ち牌別点数予測を返す
- `POST /api/v1/discards/analyze`
  - ユーザーが打牌分析を選択した場合に、打牌候補ごとのシャンテン数、有効牌、残り枚数を返す
- `POST /api/v1/interpretations`
  - 牌候補・座標・向き・画像上のグループを、鳴き候補・和了牌候補へ解釈する
  - 推定根拠と確信度を返し、不明な情報はユーザー確認を要求する
- `POST /api/v1/confirmed-hands`
  - ObservationV1とユーザーのConfirmationV1から、推定を含まないConfirmedHandStateV1を構築する
- `POST /api/v1/recognitions/{recognition_id}/interpret`
  - 保存済み認識結果を解釈層へ渡し、必要に応じてユーザー確定情報を適用する
- `POST /api/v1/recognize-and-score`
  - `multipart/form-data`
  - fields: `image` (file), `context_json`, `rules_json`
- `GET /api/v1/results/{id}`
- `POST /api/v1/score/feedback`
  - `application/json`
  - score-ui の誤り指摘フォームから送信される訂正内容を GCS に保存
- `POST /api/v1/recognition/feedback`
  - `application/json`
  - 識別結果と正解14牌をローカルJSONLに保存（`RECOGNITION_FEEDBACK_PATH`）

## Notes

- `OPENAI_API_KEY` 未設定時は、`/recognize` はフォールバックのダミー結果を返します。
- `RECOGNIZE_ENSEMBLE_PASSES` で画像認識の多重推論回数（最大3）を調整できます（既定: `3`）。
- 保存はメモリ実装（TTL 24時間）。再起動で消えます。
- スコア計算はPoC簡易版です（現在は補完情報フラグ中心）。フル役判定は次フェーズで実装します。
- モジュール責務は分離済みです。
  - `app/hand_extraction.py`: 画像を読み取り、牌姿候補を抽出
  - `app/recognition_postprocess.py`: 識別後処理ポリシー（重み・ルール）を一元管理
  - `app/tile_weighting.py`: 34牌テンプレ画像（上部オレンジ枠を除去）から重み・類似度を算出
  - `app/hand_scoring.py`: 牌姿（和了形）と補完情報から点数算出
  - `app/domain/`: 牌表現、和了分解、シャンテン、待ち・打牌分析の純粋なドメインロジック
  - `app/interpretation/`: 画像観測の解釈、確認Policy、ConfirmedHandStateの組み立て
  - `app/scoring/`: 役・符・ドラ・支払い計算を分離した点数計算コンポーネント
  - `app/hand_analysis.py`: ドメイン解析と点数予測を組み合わせるユースケース
- 今後のカメラリアルタイム認識導入メモ: `docs/recognition_roadmap.md`
- 牌画像は `scripts/download_tiles.sh` でネット上（Wikimedia Commons）から取得し、`app/static/tiles` に保存します。
- 点数訂正フィードバックは GCS に保存されます。
  - `.env` に `GCS_BUCKET_NAME` を設定してください
  - 必要なら `GCS_FEEDBACK_PREFIX` で保存先プレフィックスを変更できます

## Feedback Flow

1. `http://localhost:8000/score-ui` で点数算出する
2. 結果が誤っている場合、同ページの「誤り指摘（GCS保存）」フォームに訂正値を入力する
3. 送信すると、元の入力・元の算出結果・訂正内容が GCS に JSON で保存される
4. 保存データを参照して計算ロジックを修正する

## Tests

```bash
pytest -q
```

- `tests/test_hand_scoring.py`: 点数算出モジュール単体テスト
- `tests/test_scoring_crosscheck.py`: ランダムな和了形を外部の点数計算ライブラリ`mahjong`（MIT、テスト専用）と照合。
  `requirements-dev.txt`を入れていない環境ではスキップされます。手数を増やす場合は`TSUMOAI_CROSSCHECK_HANDS=200000`を指定します
- `tests/test_api_score.py`: `/score-ui` と `/api/v1/score` のAPIテスト

## Recognition Analysis Scripts

```bash
python scripts/init_recognition_eval_set.py --images-dir data/eval_images --limit 20
python scripts/recognition_confusion_matrix.py --input data/recognition_feedback.jsonl
python scripts/tune_recognition_policy.py --input data/recognition_feedback.jsonl
python scripts/evaluate_recognition_set.py --input data/recognition_eval_set.jsonl
```

- `init_recognition_eval_set.py`: 評価セットJSONLの初期化（先頭20件など）
- `evaluate_recognition_set.py`: ラベル済み評価セットで tile精度/完全一致率を算出
- `recognition_confusion_matrix.py`: 正解牌→誤認識牌の頻度を集計
- `tune_recognition_policy.py`: `RecognitionPolicy` のグリッドサーチ土台（tile精度/完全一致率）
