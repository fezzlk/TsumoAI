from __future__ import annotations

import json
import logging
import time
import zlib
from collections import defaultdict, deque
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from PIL import Image, ImageOps
from starlette.concurrency import run_in_threadpool

from app.config import resolve_gcp_project, settings
from app.auth import delete_login, get_current_user, require_admin
from app.ai_chat import AIChatUnavailableError, answer_ai_chat
from app.ai_usage_store import AIUsageLimitReached, AIUsageStore
from app.ai_chat_template_store import AIChatTemplateStore
from app.client_address import client_rate_limit_key
from app.gcs_feedback_store import GCSFeedbackStore
from app.scan_diagnostics_store import ScanDiagnosticsStore
from app.hand_extraction import extract_hand_from_image, hand_shape_from_estimate_with_warnings
from app.recognition_feedback_store import RecognitionFeedbackStore
from app.recognition_job_manager import RecognitionJobManager
from app.hand_scoring import score_hand_shape
from app.hand_analysis import analyze_call_options, analyze_discard_options, analyze_tenpai
from app.history_store import HistoryDetailsTooLargeError, HistoryStore, details_json
from app.user_settings_store import UserSettingsStore
from app.question_template_store import QuestionTemplateStore
from app.interpretation import interpret_observations, request_from_hand_estimate
from app.interpretation.confirmation import assemble_confirmed_hand_state
from app.interpretation.models import (
    ConfirmedHandAssemblyRequest,
    ConfirmedHandStateV1,
    InterpretationRequest,
    InterpretationResponse,
    InterpretationV1Request,
    RecognitionInterpretationRequest,
)
from app.repository import InMemoryRepository
from app.schemas import (
    AIChatRequest,
    AIChatResponse,
    AIUsageStatus,
    OfficialAIChatTemplateConfig,
    OfficialAIChatTemplateUpdate,
    ContextInput,
    CallAnalysisRequest,
    CallAnalysisResponse,
    HistoryItem,
    HistoryItemUpsert,
    HistoryListResponse,
    MahjongRuleSettings,
    MahjongRuleSettingsDocument,
    QuestionTemplateItem,
    QuestionTemplateListResponse,
    QuestionTemplateUpsert,
    DatasetUploadRequest,
    DatasetUploadResponse,
    DiscardAnalysisRequest,
    DiscardAnalysisResponse,
    MyDataDeletionResponse,
    RecognizeJobCreateResponse,
    RecognizeJobStatusResponse,
    RecognitionFeedbackRequest,
    RecognitionFeedbackResponse,
    RecognizeAndScoreResponse,
    RecognizeResponse,
    ResultGetResponse,
    RuleSet,
    ScoreFeedbackRequest,
    ScoreFeedbackResponse,
    ScoreRequest,
    ScoreResponse,
    TenpaiAnalysisRequest,
    TenpaiAnalysisResponse,
)
from app.validators import validate_score_request, validate_tile
from app.web_app import StaticAssets, mount_web_app

try:  # pragma: no cover
    from pillow_heif import register_heif_opener

    register_heif_opener()
    HEIC_ENABLED = True
except Exception:  # pragma: no cover
    HEIC_ENABLED = False

app = FastAPI(title="Mahjong Hand Score PoC", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
repo = InMemoryRepository(ttl_hours=settings.image_ttl_hours)
recognition_jobs = RecognitionJobManager(repo=repo, model_name=settings.openai_model)
STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticAssets(directory=STATIC_DIR), name="static")
mount_web_app(app, Path(__file__).resolve().parent.parent / "web")
gcs_feedback_store = GCSFeedbackStore()
history_store = HistoryStore()
# Call advice for one hand has reached 200,000 characters.
MAX_HISTORY_DETAILS_CHARS = 1_000_000
user_settings_store = UserSettingsStore()
question_template_store = QuestionTemplateStore()
gcs_dataset_store = GCSFeedbackStore(prefix=settings.gcs_dataset_prefix)
accuracy_store = GCSFeedbackStore(prefix=settings.gcs_accuracy_prefix)
logger = logging.getLogger(__name__)
recognition_feedback_store = RecognitionFeedbackStore()
scan_diagnostics_store = ScanDiagnosticsStore()

from app.training_data_store import TrainingDataStore
training_data_store = TrainingDataStore()
_recognition_rate_windows: dict[str, deque[float]] = defaultdict(deque)
_ai_chat_rate_windows: dict[str, deque[float]] = defaultdict(deque)
ai_chat_template_store = AIChatTemplateStore()
ai_usage_store = AIUsageStore()


def _drop_expired_windows(windows: dict[str, deque[float]], now: float) -> None:
    """Forget requests older than a minute, and callers with none left."""
    for key in list(windows):
        window = windows[key]
        while window and now - window[0] >= 60:
            window.popleft()
        if not window:
            del windows[key]


@app.middleware("http")
async def limit_anonymous_recognition(request: Request, call_next):
    if request.method == "POST" and request.url.path in {
        "/api/v1/recognize",
        "/api/v1/recognize-only",
        "/api/v1/recognize-only/jobs",
        "/api/v1/recognize-and-score",
    }:
        now = time.monotonic()
        _drop_expired_windows(_recognition_rate_windows, now)
        window = _recognition_rate_windows[client_rate_limit_key(request)]
        if len(window) >= settings.anonymous_recognition_requests_per_minute:
            return JSONResponse(status_code=429, content={"detail": "recognition rate limit exceeded"})
        window.append(now)
    return await call_next(request)


def _enforce_ai_chat_rate(subject: str) -> None:
    # Keyed by verified user rather than client IP: behind Cloud Run's proxy
    # every request can share one peer address, which would make the limit
    # global across all users.
    now = time.monotonic()
    window = _ai_chat_rate_windows[subject]
    while window and now - window[0] >= 60:
        window.popleft()
    if len(window) >= settings.ai_chat_requests_per_minute:
        raise HTTPException(status_code=429, detail="AI chat rate limit exceeded")
    window.append(now)


@app.get("/")
def root() -> HTMLResponse:
    return HTMLResponse("""<!DOCTYPE html>
<html lang="ja"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>TsumoAI</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,sans-serif;background:#1a1a2e;color:#e0e0e0;
  display:flex;flex-direction:column;align-items:center;min-height:100vh;padding:40px 16px}
h1{font-size:28px;margin-bottom:8px;color:#fff}
.subtitle{color:#888;margin-bottom:32px;font-size:14px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px;width:100%;max-width:700px}
a.card{display:flex;align-items:center;gap:12px;background:#16213e;padding:16px;border-radius:10px;
  text-decoration:none;color:#e0e0e0;transition:background .15s}
a.card:hover{background:#1a3055}
.icon{font-size:28px;width:40px;text-align:center}
.card-body .name{font-size:15px;font-weight:bold;color:#4ecca3}
.card-body .desc{font-size:11px;color:#999;margin-top:2px}
</style></head><body>
<h1>TsumoAI</h1>
<p class="subtitle">麻雀点数計算 &amp; 牌認識</p>
<div class="grid">
  <a class="card" href="/app/"><div class="icon">📱</div><div class="card-body"><div class="name">TsumoAI アプリ</div><div class="desc">写真から認識・分析／ホーム画面に追加</div></div></a>
  <a class="card" href="/score-ui"><div class="icon">🀄</div><div class="card-body"><div class="name">点数計算UI</div><div class="desc">牌画像から点数を計算</div></div></a>
  <a class="card" href="/terms"><div class="icon">📜</div><div class="card-body"><div class="name">利用規約</div><div class="desc">サービスの利用条件</div></div></a>
  <a class="card" href="/privacy"><div class="icon">🔒</div><div class="card-body"><div class="name">プライバシーポリシー</div><div class="desc">データの取り扱い</div></div></a>
</div>
</body></html>""")


_LEGAL_STYLE = """
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,sans-serif;background:#1a1a2e;color:#e0e0e0;
  display:flex;justify-content:center;min-height:100vh;padding:40px 16px}
main{max-width:680px;width:100%;line-height:1.7}
h1{font-size:24px;margin-bottom:4px;color:#fff}
.updated{color:#888;font-size:13px;margin-bottom:24px}
h2{font-size:17px;color:#4ecca3;margin-top:24px;margin-bottom:8px}
p,li{font-size:14px;color:#e0e0e0}
ul,ol{padding-left:20px;margin:4px 0}
a{color:#4ecca3}
code{background:#16213e;padding:1px 5px;border-radius:4px;font-size:12px}
"""


def _contact_html() -> str:
    if settings.contact_form_url:
        return f'<a href="{settings.contact_form_url}">こちらのフォーム</a>'
    return '<a href="https://github.com/fezzlk/TsumoAI/issues">GitHub Issues</a>'


@app.get("/terms")
def terms() -> HTMLResponse:
    provider = settings.service_provider_name
    contact = _contact_html()
    return HTMLResponse(f"""<!DOCTYPE html>
<html lang="ja"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>利用規約 - TsumoAI</title><style>{_LEGAL_STYLE}</style></head><body><main>
<h1>利用規約</h1>
<p class="updated">最終更新日: 2026-10-01</p>

<h2>1. サービス概要</h2>
<p>TsumoAI（以下「本サービス」）は、{provider}（以下「運営者」）が提供する、麻雀の手牌画像をAIで認識し、点数計算を行うツールです。</p>

<h2>2. 利用条件</h2>
<p>本サービスは現時点で無料で提供しています。牌画像の認識・点数計算は未ログインでも利用できますが、
認識結果へのフィードバック投稿・学習データ提供には認証（Firebaseログイン）が必要です。
料金体系を変更する場合は、本規約の改定として事前に告知します。</p>

<h2>3. 認識結果に関する免責事項</h2>
<p>牌の認識・点数計算はAI（機械学習モデル・外部の画像認識API）により行われており、
撮影条件や牌の状態によっては誤認識・誤判定が発生することがあります。本サービスは認識結果・点数計算結果の
正確性を保証しません。実際の対局における点数の確定や精算は、必ずご自身で最終確認のうえ行ってください。
運営者は、認識結果の誤りに起因して生じた損害（対局結果・精算に関する紛争等を含む）について、
故意または重過失による場合を除き責任を負いません。</p>

<h2>4. 禁止事項</h2>
<ul>
<li>法令または公序良俗に違反する内容の画像を送信する行為</li>
<li>他者の権利（著作権・肖像権等）を侵害する画像を送信する行為</li>
<li>本サービスに過度な負荷をかける行為、不正アクセスや脆弱性を悪用する行為</li>
</ul>

<h2>5. 規約の変更・サービスの終了</h2>
<p>運営者は、本サービスの内容を予告なく変更・終了することがあります。本規約は必要に応じて改定し、本ページで告知します。</p>

<h2>6. 準拠法</h2>
<p>本規約は日本法に準拠します。</p>

<h2>7. お問い合わせ</h2>
<p>本サービスに関するお問い合わせは、{contact}からご連絡ください。</p>
</main></body></html>""")


@app.get("/privacy")
def privacy() -> HTMLResponse:
    provider = settings.service_provider_name
    contact = _contact_html()
    ttl = settings.image_ttl_hours
    return HTMLResponse(f"""<!DOCTYPE html>
<html lang="ja"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>プライバシーポリシー - TsumoAI</title><style>{_LEGAL_STYLE}</style></head><body><main>
<h1>プライバシーポリシー</h1>
<p class="updated">最終更新日: 2026-12-24</p>

<h2>1. 収集する情報と保存方針</h2>
<p>{provider}（以下「運営者」）は、TsumoAI（以下「本サービス」）の提供にあたり、利用方法に応じて次のように情報を取り扱います。</p>
<ul>
<li><b>未ログインでの牌認識・点数計算</b>: 送信された手牌画像・対局データはサーバーのメモリ上に一時保存され、
送信から{ttl}時間後に自動的に削除されます。永続的なストレージには保存されません。</li>
<li><b>ログイン情報</b>: Googleアカウントでログインすると、氏名・メールアドレス・プロフィール画像のURLと、
本サービス用のユーザーIDを、Firebase Authenticationに保存します。</li>
<li><b>ログインしての投稿（点数フィードバック・データセット・学習画像）</b>: Firebase認証のユーザーIDと、
投稿内容をGoogle Cloud Storageに保存し、機能・認識モデルの改善に利用します。この情報は「5. 削除」の方法で
ご自身が削除するまで保持されます。</li>
<li><b>牌認識結果の訂正</b>: Firebase認証のユーザーIDと修正内容・コメントを、処理中のサーバーインスタンス内の
一時ファイルに保存します。このファイルはインスタンスの更新・再作成により消去されることがあり、恒久保存はしません。</li>
<li><b>利用履歴</b>: 未ログイン時は認識牌・計算または分析結果・入力条件・AIとの会話を端末内に保存します。
ログイン中は同じ内容をFirebase認証のユーザーIDに紐付けてCloud Firestoreへ自動同期します。撮影した元画像は
利用履歴として同期しません。</li>
<li><b>AI相談</b>: ログイン中にAIへ質問すると、質問文、それまでの会話、手牌、局の情報、アプリの分析結果を、
回答を作るために外部のAI（OpenAI API）へ送信します。Firebase認証のユーザーID・氏名・メールアドレスは送信しません。
質問文に個人情報を書かないでください。月ごとの利用回数を、ユーザーIDを変換した値に紐付けてCloud Firestoreへ保存します。</li>
<li><b>質問テンプレート・ルール設定</b>: ログイン中に保存した質問テンプレートと麻雀のルール設定を、
Firebase認証のユーザーIDに紐付けてCloud Firestoreへ保存します。</li>
<li><b>開発者向け撮影診断</b>: 設定で明示的に有効にした端末からのみ、撮影の元画像、検出に使った画像、
検出枠を重ねた画像、検出枚数・カメラ情報・処理時間などを、Firebase認証のユーザーIDとともに
Google Cloud Storageへ保存します。無効のときは送信しません。</li>
<li><b>操作・エラーログ</b>: 画面操作、撮影・認識の処理段階、エラーの種類と発生箇所を端末内に直近7日・最大2000件保存します。
画像・会話・入力内容・認証情報は記録しません。開発者設定から期間を選び「ログを送信」を押した場合だけ、
その期間のログをFirebase認証のユーザーIDとともにGoogle Cloud Storageへ保存します。</li>
</ul>

<h2>2. 利用目的</h2>
<p>収集した情報は、本サービスの牌認識・点数計算・AI相談機能の提供、AI相談の利用回数の管理、認識モデルの精度改善、
および開発者向け撮影診断・不具合調査のためにのみ利用します。</p>

<h2>3. 第三者提供</h2>
<p>本サービスは、サーバー内で牌を認識できなかったときの画像認識とAI相談の回答のために外部のAI（OpenAI API）を、認証にFirebase Authenticationを、
保存先としてGoogle Cloud StorageおよびCloud Firestoreを利用しています。これらの外部サービスへの情報提供は本サービスの提供に
必要な範囲に限られ、法令に基づく場合を除き、それ以外の第三者への提供は行いません。</p>

<h2>4. 保存期間</h2>
<p>未ログイン利用時のデータは{ttl}時間で自動削除されます。Google Cloud Storageに保存されたログイン投稿は、
ユーザーが削除しない限り、本サービスの提供に必要な期間保存します。開発者向け撮影診断の画像と送信された操作・エラーログも
設定を無効にするだけでは過去分は消えず、手動で削除するまで保存します。Cloud Firestoreへ保存した利用履歴・
質問テンプレート・ルール設定・AI相談の利用回数と、ログイン情報も、ユーザーが削除するまで保存します。牌認識結果の訂正はサーバーの一時ファイルでのみ扱います。</p>

<h2>5. 削除</h2>
<p>アプリの設定画面にある「アカウントを削除」から、ログイン情報と、アカウントに紐付けて保存したデータを
すべて削除できます（取り消しはできません）。消える内容と手順は<a href="/account-deletion">アカウントの削除</a>をご覧ください。</p>
<p>アカウントを残してデータだけを消す場合は、認証済みで <code>DELETE /api/v1/me/data</code> を呼び出してください。
当月のAI相談の利用回数だけは、上限を管理するため残ります。</p>
<p>利用履歴とAIとの会話だけなら、アプリの設定画面にある「利用履歴を削除」から、端末内とアカウント同期分を削除できます。</p>
<p>Google Cloud Storageから削除したデータは、誤って消したときの復元用に最大7日間残り、その後消えます。
ご自身で操作できない場合は、下記のお問い合わせ窓口からご依頼いただければ運営者が代行して削除します。</p>

<h2>6. 収益化について</h2>
<p>本サービスは現在無料で提供しています。将来的に収益化を検討する場合も、本ページで告知します。</p>

<h2>7. 変更</h2>
<p>本ポリシーは必要に応じて改定し、本ページで告知します。</p>

<h2>8. お問い合わせ</h2>
<p>本サービスの情報の取り扱いに関するお問い合わせは、{contact}からご連絡ください。</p>
</main></body></html>""")


@app.get("/account-deletion", include_in_schema=False)
def account_deletion() -> HTMLResponse:
    # Google Play requires a page that explains deletion without installing the app.
    contact = _contact_html()
    return HTMLResponse(f"""<!DOCTYPE html>
<html lang="ja"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>アカウントの削除 - TsumoAI</title><style>{_LEGAL_STYLE}</style></head><body><main>
<h1>アカウントの削除</h1>
<p class="updated">TsumoAI のアカウントと、保存したデータを削除する方法です。</p>

<h2>アプリから削除する</h2>
<ol>
<li>TsumoAI アプリ、または<a href="/app/">Web版</a>を開き、削除したいアカウントでログインします。</li>
<li>設定画面を開き、「アカウントを削除」を押します。</li>
<li>消える内容を確認し、「削除する」を押します。</li>
</ol>
<p>削除はすぐに行われ、取り消しはできません。</p>

<h2>削除されるもの</h2>
<ul>
<li>ログイン情報（氏名・メールアドレス・プロフィール画像のURL）</li>
<li>利用履歴とAIとの会話</li>
<li>質問テンプレートとルール設定</li>
<li>AI相談の利用回数</li>
<li>投稿した点数フィードバック・牌認識の訂正・データセット・学習画像</li>
<li>送信した撮影診断と操作・エラーログ</li>
</ul>

<h2>しばらく残るもの</h2>
<p>投稿した画像などの Google Cloud Storage 上のデータは、誤って消したときの復元用に最大7日間残り、その後消えます。</p>

<h2>アプリを使えない場合</h2>
<p>{contact}から削除をご依頼ください。公開される場所には、メールアドレスなどの個人情報を書かないでください。</p>

<p style="margin-top:24px"><a href="/privacy">プライバシーポリシー</a></p>
</main></body></html>""")


@app.get("/contact", include_in_schema=False)
def contact() -> RedirectResponse:
    return RedirectResponse(
        settings.contact_form_url or "https://github.com/fezzlk/TsumoAI/issues",
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/score-ui")
def score_ui() -> FileResponse:
    return FileResponse(STATIC_DIR / "score_ui.html")


@app.get("/score-dataset")
def score_dataset() -> FileResponse:
    return FileResponse(STATIC_DIR / "score_dataset.html")


def _to_recognition_image_bytes(upload: UploadFile, image_bytes: bytes) -> tuple[int, int, bytes]:
    try:
        with Image.open(BytesIO(image_bytes)) as source:
            # Freeze the displayed orientation into pixels before stripping EXIF.
            # Both returned dimensions and recognition bboxes use these pixels.
            img = ImageOps.exif_transpose(source)
            width, height = img.size
            rgb = img.convert("RGB")
            out = BytesIO()
            rgb.save(out, format="JPEG", quality=95)
    except Exception as exc:  # pragma: no cover
        filename = (upload.filename or "").lower()
        content_type = (upload.content_type or "").lower()
        if (filename.endswith(".heic") or filename.endswith(".heif") or "heic" in content_type or "heif" in content_type) and not HEIC_ENABLED:
            raise HTTPException(
                status_code=400,
                detail="HEIC/HEIF is not enabled. Install pillow-heif and restart the server.",
            ) from exc
        raise HTTPException(status_code=400, detail="invalid image file") from exc

    return width, height, out.getvalue()


async def _read_limited_image(upload: UploadFile) -> bytes:
    image_bytes = await upload.read(settings.max_image_bytes + 1)
    if not image_bytes:
        raise HTTPException(status_code=400, detail="image is required")
    if len(image_bytes) > settings.max_image_bytes:
        raise HTTPException(status_code=413, detail="image is too large")
    return image_bytes


def _build_recognize_response(width: int, height: int, game_id: str | None, payload: dict) -> RecognizeResponse:
    model_name = payload.get("model_name", settings.openai_model)
    model_version = "local" if model_name == "tflite-mobilenetv2" else "api-current"
    record = repo.create(
        "recognition",
        {
            "game_id": game_id,
            "image": {"width": width, "height": height},
            "hand_estimate": {"tiles_count": payload["tiles_count"], "slots": payload["slots"]},
            "model": {"name": model_name, "version": model_version},
            "warnings": payload.get("warnings", []),
        },
    )
    return RecognizeResponse(
        recognition_id=record.id,
        status="ok",
        image={
            "width": width,
            "height": height,
            "expires_at": record.expires_at,
        },
        hand_estimate=record.data["hand_estimate"],
        model=record.data["model"],
        warnings=record.data["warnings"],
    )


@app.post("/api/v1/recognize", response_model=RecognizeResponse)
async def recognize(image: UploadFile = File(...), game_id: str | None = Form(None)) -> RecognizeResponse:
    image_bytes = await _read_limited_image(image)

    width, height, recognition_image_bytes = await run_in_threadpool(_to_recognition_image_bytes, image, image_bytes)
    payload = await run_in_threadpool(extract_hand_from_image, recognition_image_bytes)
    return _build_recognize_response(width=width, height=height, game_id=game_id, payload=payload)


@app.post("/api/v1/recognize-only", response_model=RecognizeResponse)
async def recognize_only(image: UploadFile = File(...), game_id: str | None = Form(None)) -> RecognizeResponse:
    """Dedicated image-recognition endpoint."""
    return await recognize(image=image, game_id=game_id)


@app.post("/api/v1/recognize-only/jobs", response_model=RecognizeJobCreateResponse)
async def create_recognize_job(image: UploadFile = File(...), game_id: str | None = Form(None)) -> RecognizeJobCreateResponse:
    image_bytes = await _read_limited_image(image)
    width, height, recognition_image_bytes = await run_in_threadpool(_to_recognition_image_bytes, image, image_bytes)
    job = recognition_jobs.create_job(
        image_bytes=recognition_image_bytes,
        width=width,
        height=height,
        game_id=game_id,
    )
    return RecognizeJobCreateResponse(job_id=job.id, status=job.status, cancel_requested=job.cancel_requested)


@app.get("/api/v1/recognize-only/jobs/{job_id}", response_model=RecognizeJobStatusResponse)
def get_recognize_job(job_id: UUID) -> RecognizeJobStatusResponse:
    job = recognition_jobs.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="job not found")
    result = RecognizeResponse.model_validate(job.result) if job.result else None
    return RecognizeJobStatusResponse(
        job_id=job.id,
        status=job.status,
        cancel_requested=job.cancel_requested,
        created_at=job.created_at,
        updated_at=job.updated_at,
        result=result,
        error=job.error,
    )


@app.post("/api/v1/recognize-only/jobs/{job_id}/cancel", response_model=RecognizeJobStatusResponse)
def cancel_recognize_job(job_id: UUID) -> RecognizeJobStatusResponse:
    job = recognition_jobs.request_cancel(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="job not found")
    result = RecognizeResponse.model_validate(job.result) if job.result else None
    return RecognizeJobStatusResponse(
        job_id=job.id,
        status=job.status,
        cancel_requested=job.cancel_requested,
        created_at=job.created_at,
        updated_at=job.updated_at,
        result=result,
        error=job.error,
    )


@app.post("/api/v1/score", response_model=ScoreResponse)
def score(req: ScoreRequest) -> ScoreResponse:
    validate_score_request(req)
    try:
        result = score_hand_shape(req.hand, req.context, req.rules)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    record = repo.create(
        "score",
        {
            "recognition_id": str(req.recognition_id) if req.recognition_id else None,
            "hand": req.hand.model_dump(),
            "context": req.context.model_dump(),
            "rules": req.rules.model_dump(),
            "result": result.model_dump(),
            "warnings": [],
        },
    )
    return ScoreResponse(score_id=record.id, status="ok", result=result, warnings=[])


@app.post("/api/v1/tenpai/analyze", response_model=TenpaiAnalysisResponse)
def analyze_tenpai_endpoint(req: TenpaiAnalysisRequest) -> TenpaiAnalysisResponse:
    try:
        return analyze_tenpai(req)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/discards/analyze", response_model=DiscardAnalysisResponse)
def analyze_discards_endpoint(req: DiscardAnalysisRequest) -> DiscardAnalysisResponse:
    try:
        return analyze_discard_options(req)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/calls/analyze", response_model=CallAnalysisResponse)
def analyze_calls_endpoint(req: CallAnalysisRequest) -> CallAnalysisResponse:
    try:
        return analyze_call_options(req)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _ai_usage_subject(user: dict) -> str:
    # AI chat is login-only: an anonymous identifier would be chosen by the
    # client, so rotating it could reset the monthly allowance indefinitely.
    return f"user:{user['uid']}"


def _ai_usage_status(subject: str) -> AIUsageStatus:
    try:
        return AIUsageStatus.model_validate(ai_usage_store.get_status(subject))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="AI usage status unavailable") from exc


@app.get("/api/v1/ai-chat/usage", response_model=AIUsageStatus)
def get_ai_chat_usage(
    user: dict = Depends(get_current_user),
) -> AIUsageStatus:
    return _ai_usage_status(_ai_usage_subject(user))


@app.post("/api/v1/ai-chat", response_model=AIChatResponse)
async def ai_chat_endpoint(
    req: AIChatRequest,
    user: dict = Depends(get_current_user),
) -> AIChatResponse:
    subject = _ai_usage_subject(user)
    _enforce_ai_chat_rate(subject)
    try:
        reservation = ai_usage_store.consume(subject)
    except AIUsageLimitReached as exc:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "monthly_ai_limit_reached",
                "usage": AIUsageStatus.model_validate(exc.status).model_dump(mode="json"),
            },
        ) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="AI usage status unavailable") from exc
    try:
        answer = await run_in_threadpool(answer_ai_chat, req)
    except AIChatUnavailableError as exc:
        try:
            ai_usage_store.refund(subject, reservation.source)
        except Exception:
            pass
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        try:
            ai_usage_store.refund(subject, reservation.source)
        except Exception:
            pass
        raise HTTPException(status_code=502, detail="AI chat request failed") from exc
    return AIChatResponse(
        answer=answer,
        usage=AIUsageStatus.model_validate(reservation.status),
    )


@app.get(
    "/api/v1/ai-chat/templates",
    response_model=OfficialAIChatTemplateConfig,
)
def get_official_ai_chat_templates() -> OfficialAIChatTemplateConfig:
    try:
        return OfficialAIChatTemplateConfig.model_validate(
            ai_chat_template_store.get()
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail="AI chat templates unavailable") from exc


@app.put(
    "/api/v1/ai-chat/templates",
    response_model=OfficialAIChatTemplateConfig,
)
def update_official_ai_chat_templates(
    payload: OfficialAIChatTemplateUpdate,
    _admin: dict = Depends(require_admin),
) -> OfficialAIChatTemplateConfig:
    if len({item.id for item in payload.items}) != len(payload.items):
        raise HTTPException(status_code=422, detail="Template ids must be unique")
    try:
        stored = ai_chat_template_store.upsert(
            [item.model_dump(mode="json") for item in payload.items]
        )
        return OfficialAIChatTemplateConfig.model_validate(stored)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="AI chat templates could not be saved") from exc


@app.get("/api/v1/history", response_model=HistoryListResponse)
def list_history(
    request: Request,
    limit: int = Query(default=200, ge=1, le=500),
    user: dict = Depends(get_current_user),
) -> StreamingResponse:
    try:
        entries = []
        for item in history_store.list(user["uid"], limit=limit):
            details = item.get("details")
            # Read every entry once before responding: a broken one must be a
            # 503, not a response that stops halfway.
            details_json(details)
            summary = HistoryItem.model_validate({**item, "details": {}})
            entries.append((summary.model_dump_json(exclude={"details"}), details))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="History synchronization is unavailable") from exc

    chunks = _history_list_json(entries)
    headers = {"Vary": "Accept-Encoding"}
    if "gzip" in request.headers.get("accept-encoding", ""):
        chunks = _gzip_chunks(chunks)
        headers["Content-Encoding"] = "gzip"
    return StreamingResponse(chunks, media_type="application/json", headers=headers)


def _history_list_json(entries: list[tuple[str, Any]]) -> Iterator[bytes]:
    """Build a HistoryListResponse one entry at a time.

    200 large entries are about 36 MB of JSON, too much to hold in memory.
    """
    yield b'{"items":['
    for index, (summary, details) in enumerate(entries):
        separator = b"," if index else b""
        yield separator + summary[:-1].encode() + b',"details":' + details_json(details) + b"}"
    yield b"]}"


def _gzip_chunks(chunks: Iterator[bytes]) -> Iterator[bytes]:
    compressor = zlib.compressobj(level=5, wbits=zlib.MAX_WBITS | 16)
    for chunk in chunks:
        if compressed := compressor.compress(chunk):
            yield compressed
    yield compressor.flush()


@app.put("/api/v1/history/{item_id}", response_model=HistoryItem)
def upsert_history(
    item_id: UUID,
    payload: HistoryItemUpsert,
    user: dict = Depends(get_current_user),
) -> HistoryItem:
    try:
        if len(json.dumps(payload.details, ensure_ascii=False)) > MAX_HISTORY_DETAILS_CHARS:
            raise HTTPException(status_code=422, detail="History details are too large")
        stored = history_store.upsert(user["uid"], str(item_id), payload.model_dump(mode="json"))
        return HistoryItem.model_validate(stored)
    except HTTPException:
        raise
    except HistoryDetailsTooLargeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="History synchronization is unavailable") from exc


@app.delete("/api/v1/history")
def delete_history(user: dict = Depends(get_current_user)) -> dict:
    try:
        return {"deleted_count": history_store.delete_all(user["uid"])}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="History synchronization is unavailable") from exc


@app.get("/api/v1/settings/mahjong-rules", response_model=MahjongRuleSettingsDocument)
def get_mahjong_rule_settings(
    user: dict = Depends(get_current_user),
) -> MahjongRuleSettingsDocument:
    try:
        stored = user_settings_store.get(user["uid"], "mahjong_rules")
        if stored is None:
            raise HTTPException(status_code=404, detail="Mahjong rule settings are not saved")
        return MahjongRuleSettingsDocument.model_validate(stored)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Settings synchronization is unavailable") from exc


@app.put("/api/v1/settings/mahjong-rules", response_model=MahjongRuleSettingsDocument)
def upsert_mahjong_rule_settings(
    payload: MahjongRuleSettings,
    user: dict = Depends(get_current_user),
) -> MahjongRuleSettingsDocument:
    try:
        stored = user_settings_store.upsert(
            user["uid"], "mahjong_rules", payload.model_dump(mode="json")
        )
        return MahjongRuleSettingsDocument.model_validate(stored)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Settings synchronization is unavailable") from exc


@app.get("/api/v1/question-templates", response_model=QuestionTemplateListResponse)
def list_question_templates(
    user: dict = Depends(get_current_user),
) -> QuestionTemplateListResponse:
    try:
        items = question_template_store.list(user["uid"])
        return QuestionTemplateListResponse(
            items=[QuestionTemplateItem.model_validate(item) for item in items]
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Template synchronization is unavailable") from exc


@app.put("/api/v1/question-templates/{item_id}", response_model=QuestionTemplateItem)
def upsert_question_template(
    item_id: UUID,
    payload: QuestionTemplateUpsert,
    user: dict = Depends(get_current_user),
) -> QuestionTemplateItem:
    try:
        duplicate = next(
            (
                item
                for item in question_template_store.list(user["uid"])
                if item.get("body") == payload.body and item.get("id") != str(item_id)
            ),
            None,
        )
        if duplicate is not None:
            return QuestionTemplateItem.model_validate(duplicate)
        stored = question_template_store.upsert(
            user["uid"], str(item_id), payload.model_dump(mode="json")
        )
        return QuestionTemplateItem.model_validate(stored)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Template synchronization is unavailable") from exc


@app.delete("/api/v1/question-templates/{item_id}", status_code=204)
def delete_question_template(
    item_id: UUID,
    user: dict = Depends(get_current_user),
) -> Response:
    try:
        question_template_store.delete(user["uid"], str(item_id))
        return Response(status_code=204)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Template synchronization is unavailable") from exc


@app.post("/api/v1/interpretations", response_model=InterpretationResponse)
def create_interpretation(req: InterpretationV1Request) -> InterpretationResponse:
    try:
        return interpret_observations(req.to_interpretation_request())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/confirmed-hands", response_model=ConfirmedHandStateV1)
def create_confirmed_hand(req: ConfirmedHandAssemblyRequest) -> ConfirmedHandStateV1:
    try:
        return assemble_confirmed_hand_state(req.observation, req.confirmation)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/recognitions/{recognition_id}/interpret", response_model=InterpretationResponse)
def interpret_recognition(
    recognition_id: UUID, req: RecognitionInterpretationRequest
) -> InterpretationResponse:
    record = repo.get(recognition_id)
    if record is None or record.type != "recognition":
        raise HTTPException(status_code=404, detail="recognition not found or expired")
    try:
        interpretation_request = request_from_hand_estimate(record.data["hand_estimate"], req)
        return interpret_observations(interpretation_request)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/recognize-and-score", response_model=RecognizeAndScoreResponse)
async def recognize_and_score(
    image: UploadFile = File(...),
    context_json: str = Form(...),
    rules_json: str = Form(...),
) -> RecognizeAndScoreResponse:
    recognized = await recognize(image=image)
    try:
        context = ContextInput.model_validate(json.loads(context_json))
        rules = RuleSet.model_validate(json.loads(rules_json))
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Invalid JSON payload: {exc}") from exc

    try:
        hand_input, conversion_warnings = await run_in_threadpool(
            hand_shape_from_estimate_with_warnings, recognized.hand_estimate.model_dump()
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    score_req = ScoreRequest(
        recognition_id=recognized.recognition_id,
        hand=hand_input,
        context=context,
        rules=rules,
    )
    scored = await run_in_threadpool(score, score_req)
    scored.warnings = recognized.warnings + conversion_warnings
    return RecognizeAndScoreResponse(recognition=recognized, score=scored)


@app.get("/api/v1/results/{item_id}", response_model=ResultGetResponse)
def get_result(item_id: UUID) -> ResultGetResponse:
    record = repo.get(item_id)
    if not record:
        raise HTTPException(status_code=404, detail="record not found or expired")
    return ResultGetResponse(
        id=record.id,
        type=record.type,
        created_at=record.created_at,
        expires_at=record.expires_at,
        data=record.data,
    )


@app.post("/api/v1/score/feedback", response_model=ScoreFeedbackResponse)
def score_feedback(req: ScoreFeedbackRequest, _user: dict = Depends(get_current_user)) -> ScoreFeedbackResponse:
    payload = req.model_dump(mode="json")
    payload["comment"] = req.comment.strip()
    payload["uid"] = _user.get("uid")
    try:
        storage_info = gcs_feedback_store.save(payload)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover
        raise HTTPException(status_code=500, detail=f"Failed to save feedback to GCS: {exc}") from exc
    return ScoreFeedbackResponse(status="ok", storage=storage_info)


@app.post("/api/v1/recognition/feedback", response_model=RecognitionFeedbackResponse)
def recognition_feedback(req: RecognitionFeedbackRequest, _user: dict = Depends(get_current_user)) -> RecognitionFeedbackResponse:
    if len(req.corrected_tiles) != 14:
        raise HTTPException(status_code=422, detail="corrected_tiles must contain exactly 14 tiles")
    for tile in req.corrected_tiles:
        validate_tile(tile)

    payload = req.model_dump(mode="json")
    payload["comment"] = req.comment.strip()
    payload["uid"] = _user.get("uid")
    storage_info = recognition_feedback_store.save(payload)
    return RecognitionFeedbackResponse(status="ok", storage=storage_info)


@app.post("/api/v1/dataset/upload", response_model=DatasetUploadResponse)
def upload_dataset(req: DatasetUploadRequest, _user: dict = Depends(get_current_user)) -> DatasetUploadResponse:
    if not req.entries:
        raise HTTPException(status_code=422, detail="entries must not be empty")
    try:
        payload = {"entries": req.entries, "uid": _user.get("uid")}
        if req.contributor:
            payload["contributor"] = req.contributor
        storage_info = gcs_dataset_store.save(payload, contributor=req.contributor)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover
        raise HTTPException(status_code=500, detail=f"Failed to upload dataset to GCS: {exc}") from exc
    return DatasetUploadResponse(status="ok", count=len(req.entries), storage=storage_info)


@app.get("/api/v1/dataset/list")
def list_datasets(_admin: dict = Depends(require_admin)) -> dict:
    bucket_name = gcs_dataset_store.bucket_name
    prefix = gcs_dataset_store.prefix
    if not bucket_name:
        raise HTTPException(status_code=503, detail="GCS bucket is not configured")
    client = gcs_dataset_store._get_client()
    bucket = client.bucket(bucket_name)
    blobs = bucket.list_blobs(prefix=prefix + "/")
    files = []
    for blob in blobs:
        if blob.name.endswith(".json"):
            files.append({
                "name": blob.name,
                "size": blob.size,
                "updated": blob.updated.isoformat() if blob.updated else None,
            })
    files.sort(key=lambda f: f["updated"] or "", reverse=True)
    return {"files": files}


@app.get("/api/v1/dataset/download")
def download_dataset(name: str = Query(...), _admin: dict = Depends(require_admin)) -> JSONResponse:
    bucket_name = gcs_dataset_store.bucket_name
    if not bucket_name:
        raise HTTPException(status_code=503, detail="GCS bucket is not configured")
    client = gcs_dataset_store._get_client()
    bucket = client.bucket(bucket_name)
    allowed_prefix = gcs_dataset_store.prefix.rstrip("/") + "/"
    if not name.startswith(allowed_prefix) or not name.endswith(".json") or ".." in name:
        raise HTTPException(status_code=400, detail="invalid dataset object name")
    blob = bucket.blob(name)
    if not blob.exists():
        raise HTTPException(status_code=404, detail="file not found")
    data = json.loads(blob.download_as_text())
    return JSONResponse(content=data)


# --- Training data endpoints ---

@app.post("/api/v1/scan-diagnostics")
async def upload_scan_diagnostics(
    raw_image: UploadFile = File(...),
    framed_image: UploadFile = File(...),
    metadata: str = Form(...),
    admin: dict = Depends(require_admin),
) -> dict:
    """Save one explicitly enabled developer capture for offline diagnosis."""
    if len(metadata.encode("utf-8")) > 64 * 1024:
        raise HTTPException(status_code=413, detail="diagnostic metadata is too large")
    try:
        parsed = json.loads(metadata)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=422, detail="invalid diagnostic metadata") from exc
    boxes = parsed.get("boxes", []) if isinstance(parsed, dict) else None
    if not isinstance(boxes, list) or len(boxes) > 18:
        raise HTTPException(status_code=422, detail="invalid diagnostic boxes")
    raw = await _read_limited_image(raw_image)
    framed = await _read_limited_image(framed_image)
    try:
        with Image.open(BytesIO(raw)) as image:
            if image.format != "JPEG" or max(image.size) > 8000:
                raise ValueError("invalid raw JPEG")
            image.verify()
        with Image.open(BytesIO(framed)) as image:
            if image.format != "JPEG" or max(image.size) > 8000:
                raise ValueError("invalid framed JPEG")
            image.verify()
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="invalid diagnostic JPEG") from exc
    try:
        capture_id = await run_in_threadpool(
            scan_diagnostics_store.save,
            uid=admin["uid"], raw=raw, framed=framed, metadata=parsed,
        )
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="diagnostic storage unavailable") from exc
    return {"status": "saved", "capture_id": capture_id}


@app.post("/api/v1/scan-diagnostics/logs")
async def upload_scan_diagnostic_logs(
    request: Request,
    admin: dict = Depends(require_admin),
) -> dict:
    """Receive only the interval deliberately selected in developer settings."""
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 1024 * 1024:
            raise HTTPException(status_code=413, detail="diagnostic log is too large")
        body.extend(chunk)
    try:
        payload = json.loads(body)
        start = datetime.fromisoformat(payload["period_start"])
        end = datetime.fromisoformat(payload["period_end"])
        entries = payload["entries"]
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail="invalid diagnostic log") from exc
    if (
        not isinstance(payload, dict)
        or start.tzinfo is None
        or end.tzinfo is None
        or end <= start
        or end - start > timedelta(days=30)
        or end > datetime.now(timezone.utc) + timedelta(minutes=5)
        or not isinstance(entries, list)
        or not 1 <= len(entries) <= 2000
    ):
        raise HTTPException(status_code=422, detail="invalid diagnostic period")
    allowed = {"time", "event", "count", "elapsed_ms", "status_code", "error_type", "stack"}
    known_events = {
        "appStarted", "appReady", "appInitializationFailed", "settingsOpened",
        "scanOpened", "guidedModeSelected", "detectionModeSelected",
        "matchOpened", "cameraReady", "cameraFailed",
        "captureRequested", "captureCompleted", "captureFailed",
        "segmentationCompleted", "classificationCompleted", "analysisRequested",
        "analysisCompleted", "analysisFailed", "logsUploadRequested",
        "logsUploadSucceeded", "logsUploadFailed", "flutterUnhandledError",
        "platformUnhandledError", "apiRequestFailed",
    }
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) - allowed:
            raise HTTPException(status_code=422, detail="invalid diagnostic entry")
        try:
            event_time = datetime.fromisoformat(entry["time"])
            event = entry["event"]
        except (ValueError, TypeError, KeyError) as exc:
            raise HTTPException(status_code=422, detail="invalid diagnostic entry") from exc
        if (
            event_time.tzinfo is None
            or event_time < start
            or event_time > end
            or not isinstance(event, str)
            or event not in known_events
            or any(
                not isinstance(entry[key], int) or isinstance(entry[key], bool)
                or entry[key] < 0 or entry[key] > 1_000_000
                for key in ("count", "elapsed_ms", "status_code") if key in entry
            )
            or ("error_type" in entry and (
                not isinstance(entry["error_type"], str)
                or not entry["error_type"].isidentifier()
                or len(entry["error_type"]) > 64
            ))
            or ("stack" in entry and (
                not isinstance(entry["stack"], str)
                or len(entry["stack"]) > 2000
            ))
        ):
            raise HTTPException(status_code=422, detail="invalid diagnostic entry")
    try:
        log_id = await run_in_threadpool(
            scan_diagnostics_store.save_logs,
            uid=admin["uid"],
            period_start=start.astimezone(timezone.utc).isoformat(),
            period_end=end.astimezone(timezone.utc).isoformat(),
            entries=entries,
        )
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="diagnostic storage unavailable") from exc
    return {"status": "saved", "log_id": log_id, "entry_count": len(entries)}

from app.schemas import TrainingDataListResponse, TrainingDataUploadResponse


@app.post("/api/v1/training-data/upload", response_model=TrainingDataUploadResponse)
async def upload_training_data(
    image: UploadFile = File(...),
    tile_code: str = Form(...),
    predicted_tile_code: str | None = Form(None),
    predicted_confidence: float | None = Form(None),
    recognition_model_version: str | None = Form(None),
    recognition_model_source: str | None = Form(None),
    preprocessing_version: str | None = Form(None),
    source: str = Form("user"),
    _user: dict = Depends(get_current_user),
) -> TrainingDataUploadResponse:
    validate_tile(tile_code)
    if predicted_tile_code is not None:
        validate_tile(predicted_tile_code)
    if predicted_confidence is not None and not 0 <= predicted_confidence <= 1:
        raise HTTPException(status_code=422, detail="predicted_confidence must be between 0 and 1")
    for field_name, value in {
        "recognition_model_version": recognition_model_version,
        "preprocessing_version": preprocessing_version,
    }.items():
        if value is not None and (not value.strip() or len(value) > 128):
            raise HTTPException(status_code=422, detail=f"invalid {field_name}")
    if recognition_model_source not in {None, "bundled", "downloaded"}:
        raise HTTPException(status_code=422, detail="invalid recognition_model_source")
    image_bytes = await _read_limited_image(image)
    try:
        result = training_data_store.upload(
            image_bytes,
            tile_code,
            source,
            uid=_user.get("uid"),
            predicted_tile_code=predicted_tile_code,
            predicted_confidence=predicted_confidence,
            recognition_model_version=recognition_model_version.strip()
            if recognition_model_version is not None
            else None,
            recognition_model_source=recognition_model_source,
            preprocessing_version=preprocessing_version.strip()
            if preprocessing_version is not None
            else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return TrainingDataUploadResponse(status="ok", **result)


@app.get("/api/v1/training-data/list")
def list_training_data(
    tile_code: str | None = Query(None),
    source: str | None = Query(None),
    model_version: str | None = Query(None),
    corrected_only: bool = Query(False),
    limit: int = Query(500),
    refresh: bool = Query(False),
    _admin: dict = Depends(require_admin),
) -> dict:
    try:
        if refresh:
            training_data_store.invalidate_cache()
        entries = training_data_store.list_entries(
            tile_code=tile_code,
            source=source,
            limit=limit,
            model_version=model_version,
            corrected_only=corrected_only,
        )
        stats = training_data_store.get_stats()
        timeline = training_data_store.get_daily_timeline()
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"entries": entries, "stats": stats, "timeline": timeline}


@app.get("/api/v1/training-data/image/{entry_id}")
def get_training_image(entry_id: str, _admin: dict = Depends(require_admin)) -> Response:
    try:
        data = training_data_store.get_image(entry_id)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if data is None:
        raise HTTPException(status_code=404, detail="image not found")
    return Response(content=data, media_type="image/jpeg")


@app.delete("/api/v1/training-data/{entry_id}")
def delete_training_data(entry_id: str, _admin: dict = Depends(require_admin)) -> dict:
    try:
        deleted = training_data_store.delete_entry(entry_id)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="entry not found")
    return {"status": "deleted", "id": entry_id}


@app.patch("/api/v1/training-data/{entry_id}")
def update_training_data_label(
    entry_id: str,
    tile_code: str = Query(...),
    _admin: dict = Depends(require_admin),
) -> dict:
    validate_tile(tile_code)
    try:
        updated = training_data_store.update_tile_code(entry_id, tile_code)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="entry not found")
    return {"status": "updated", "id": entry_id, "tile_code": tile_code}


@app.get("/training-data")
def training_data_viewer() -> FileResponse:
    return FileResponse(STATIC_DIR / "training_data.html", headers={"Cache-Control": "no-cache"})


# --- Privacy: self-service deletion ---
# Anonymous recognize/score calls are never persisted beyond the in-memory
# repository's TTL (settings.image_ttl_hours), so there is nothing to delete
# for them. Everything stored under a signed-in user's uid is covered here; a
# new per-user store must be added to _delete_user_data.


def _delete_user_data(user: dict, *, closing_account: bool) -> MyDataDeletionResponse:
    uid = user["uid"]
    return MyDataDeletionResponse(
        status="ok",
        deleted_training_data=training_data_store.delete_by_uid(uid),
        deleted_score_feedback=gcs_feedback_store.delete_by_uid(uid),
        deleted_recognition_feedback=recognition_feedback_store.delete_by_uid(uid),
        deleted_dataset_uploads=gcs_dataset_store.delete_by_uid(uid),
        deleted_scan_diagnostics=scan_diagnostics_store.delete_by_uid(uid),
        deleted_history=history_store.delete_all(uid),
        deleted_question_templates=question_template_store.delete_all(uid),
        deleted_settings=user_settings_store.delete_all(uid),
        # While the account stays open, removing this month's count would let
        # anyone reset their AI chat allowance by deleting their data.
        deleted_ai_usage=ai_usage_store.delete_all(
            _ai_usage_subject(user), include_current_period=closing_account
        ),
    )


@app.delete("/api/v1/me/data", response_model=MyDataDeletionResponse)
def delete_my_data(_user: dict = Depends(get_current_user)) -> MyDataDeletionResponse:
    if not _user.get("uid"):
        raise HTTPException(status_code=400, detail="token has no uid")
    try:
        return _delete_user_data(_user, closing_account=False)
    except Exception as exc:
        logger.exception("deleting a user's data failed")
        raise HTTPException(
            status_code=503,
            detail="Failed to delete all stored data; retry the request",
        ) from exc


@app.delete("/api/v1/me/account", response_model=MyDataDeletionResponse)
def delete_my_account(_user: dict = Depends(get_current_user)) -> MyDataDeletionResponse:
    """Delete the caller's stored data, then their login."""
    if not _user.get("uid"):
        raise HTTPException(status_code=400, detail="token has no uid")
    try:
        # The login goes last: without it the caller could not authenticate to
        # retry, and data left behind by a failure would have no owner.
        deleted = _delete_user_data(_user, closing_account=True)
        delete_login(_user["uid"])
        return deleted
    except Exception as exc:
        logger.exception("deleting an account failed")
        raise HTTPException(
            status_code=503,
            detail="Failed to delete the account; retry the request",
        ) from exc


def _is_model_version(version: str) -> bool:
    return version.isdigit() and len(version) == 14


def _load_accuracy_history(bucket, strict: bool = False) -> list[dict]:
    """Read recorded recognition evaluations, oldest first.

    Missing metrics stay ``None``; they are never reported as 0.
    Unreadable records are skipped unless ``strict`` is true, in which case
    the first one raises: callers that infer "not evaluated" from absence
    cannot tell a skipped record from a missing one.
    """
    history = []
    for blob in bucket.list_blobs(prefix=accuracy_store.prefix + "/"):
        if not blob.name.endswith(".json"):
            continue
        try:
            data = json.loads(blob.download_as_text())
            if not isinstance(data, dict):
                raise ValueError("evaluation record is not an object")
            payload = data.get("payload", {})
            if not isinstance(payload, dict):
                raise ValueError("evaluation payload is not an object")
        except Exception:
            if strict:
                raise
            continue
        history.append({
            "evaluated_at": payload.get("evaluated_at", data.get("saved_at")),
            "tile_accuracy": payload.get("tile_accuracy"),
            "exact_match_rate": payload.get("exact_match_rate"),
            "n": payload.get("n"),
            # Evaluations identify the model by file hash, not by version.
            "model_sha256": payload.get("model_sha256"),
            "mode": payload.get("mode"),
        })
    history.sort(key=lambda h: h["evaluated_at"] or "")
    return history


@app.get("/api/v1/metrics/accuracy-history")
def get_accuracy_history(
    version: str | None = Query(None, description="Candidate model version (YYYYMMDDHHMMSS)"),
    mode: str | None = Query(None, description="Evaluation mode recorded by the script: local or pipeline"),
    _admin: dict = Depends(require_admin),
) -> dict:
    bucket_name = accuracy_store.bucket_name
    if not bucket_name:
        raise HTTPException(status_code=503, detail="GCS bucket is not configured")
    if version is not None and not _is_model_version(version):
        raise HTTPException(status_code=400, detail="invalid model version")
    client = accuracy_store._get_client()
    model_sha256 = None
    if version is not None:
        # Evaluations store only the model hash, so resolve the version
        # through its candidate metadata.
        candidate = client.bucket(settings.gcs_bucket_name or bucket_name).blob(
            f"models/candidates/{version}.json"
        )
        if not candidate.exists():
            raise HTTPException(status_code=404, detail="model candidate not found")
        try:
            model_sha256 = json.loads(candidate.download_as_text()).get("model_sha256")
        except Exception as exc:
            raise HTTPException(status_code=500, detail="invalid model candidate metadata") from exc
        if not model_sha256:
            # Without a hash no evaluation can be attributed to this version.
            return {"history": []}
    history = _load_accuracy_history(client.bucket(bucket_name))
    if model_sha256 is not None:
        history = [h for h in history if h["model_sha256"] == model_sha256]
    if mode is not None:
        history = [h for h in history if h["mode"] == mode]
    return {"history": history}




# --- Model retraining endpoints ---


def _serialize_training_build(build) -> dict:
    status = getattr(build.status, "name", None) or str(build.status).rsplit(".", 1)[-1]
    start_time = getattr(build, "start_time", None)
    finish_time = getattr(build, "finish_time", None)
    duration_seconds = None
    if start_time and finish_time:
        duration_seconds = max(0, int((finish_time - start_time).total_seconds()))
    failure_info = getattr(build, "failure_info", None)
    failure_detail = getattr(failure_info, "detail", "") if failure_info else ""

    def isoformat(value):
        return value.isoformat() if value else None

    return {
        "build_id": build.id,
        "status": status,
        "create_time": isoformat(getattr(build, "create_time", None)),
        "start_time": isoformat(start_time),
        "finish_time": isoformat(finish_time),
        "duration_seconds": duration_seconds,
        "log_url": getattr(build, "log_url", "") or None,
        "failure_detail": failure_detail or None,
    }


@app.get("/api/v1/model/retraining-history")
def get_retraining_history(
    limit: int = Query(20, ge=1, le=50),
    _admin: dict = Depends(require_admin),
) -> dict:
    project_id = resolve_gcp_project()
    if not project_id:
        raise HTTPException(status_code=503, detail="GCP project not configured")
    try:
        from google.cloud.devtools import cloudbuild_v1

        parent = f"projects/{project_id}/locations/{settings.gcp_region}"
        client = cloudbuild_v1.CloudBuildClient()
        builds = client.list_builds(
            request={"project_id": project_id, "parent": parent, "page_size": 50}
        )
        history = [
            _serialize_training_build(build)
            for build in builds
            if "tsumoai-model-training" in build.tags
        ]
        history.sort(key=lambda item: item["create_time"] or "", reverse=True)
        return {"builds": history[:limit], "region": settings.gcp_region}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Cloud Build履歴取得エラー: {e}")


@app.get("/api/v1/model/latest")
def get_latest_model_info() -> dict:
    """Get info about the latest trained model on GCS."""
    if not settings.gcs_bucket_name:
        raise HTTPException(status_code=503, detail="GCS not configured")
    try:
        from google.cloud import storage
        client = storage.Client(project=resolve_gcp_project())
        bucket = client.bucket(settings.gcs_bucket_name)
        blob = bucket.blob("models/latest.json")
        if not blob.exists():
            return {"status": "no_model", "message": "学習済みモデルがありません"}
        meta = json.loads(blob.download_as_text())
        return {"status": "ok", **meta}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/v1/model/retrain")
def trigger_retrain(_admin: dict = Depends(require_admin)) -> dict:
    """Trigger model retraining via Cloud Build."""
    project_id = resolve_gcp_project()
    if not project_id:
        raise HTTPException(status_code=503, detail="GCP project not configured")
    if not settings.gcs_bucket_name:
        raise HTTPException(status_code=503, detail="GCS not configured")
    try:
        from google.cloud.devtools import cloudbuild_v1
        client = cloudbuild_v1.CloudBuildClient()
        location = settings.gcp_region
        parent = f"projects/{project_id}/locations/{location}"
        repository = (
            f"{parent}/connections/tsumoai-github/repositories/tsumoai-repo"
        )

        active_statuses = {
            cloudbuild_v1.Build.Status.QUEUED,
            cloudbuild_v1.Build.Status.WORKING,
        }
        for existing in client.list_builds(
            request={"project_id": project_id, "parent": parent, "page_size": 50}
        ):
            if "tsumoai-model-training" in existing.tags and existing.status in active_statuses:
                raise HTTPException(
                    status_code=409,
                    detail=f"model retraining is already active: {existing.id}",
                )

        build = cloudbuild_v1.Build(
            steps=[
                cloudbuild_v1.BuildStep(
                    name="python:3.11-slim",
                    entrypoint="bash",
                    args=[
                        "-c",
                        "pip install --no-cache-dir tensorflow-cpu==2.15.1 'scikit-learn>=1.3' 'Pillow>=10.0' 'google-cloud-storage>=2.0' && "
                        f"cd ml && python train.py --epochs 50 --gcs-bucket {settings.gcs_bucket_name} --upload",
                    ],
                )
            ],
            source=cloudbuild_v1.Source(
                connected_repository={
                    "repository": repository,
                    "revision": "refs/heads/main",
                }
            ),
            options=cloudbuild_v1.BuildOptions(
                logging=cloudbuild_v1.BuildOptions.LoggingMode.CLOUD_LOGGING_ONLY,
            ),
            timeout={"seconds": 3600},
            tags=["tsumoai-model-training"],
        )

        operation = client.create_build(
            request={"project_id": project_id, "parent": parent, "build": build}
        )
        build_id = operation.metadata.build.id
        return {
            "status": "started",
            "build_id": build_id,
            "message": "モデル再学習を開始しました（完了まで30〜60分）",
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Cloud Build起動エラー: {e}")


@app.get("/api/v1/model/candidates")
def list_model_candidates(_admin: dict = Depends(require_admin)) -> dict:
    """List model candidates with their serving and evaluation state.

    ``status`` is ``serving`` for the version in ``models/latest.json``,
    ``candidate`` otherwise, and ``invalid`` when the metadata is unreadable.
    ``evaluation_status`` is ``evaluated`` / ``not_evaluated`` based on
    recorded recognition evaluations matched by ``model_sha256``, or
    ``unavailable`` when the evaluation records could not be read.
    """
    if not settings.gcs_bucket_name:
        raise HTTPException(status_code=503, detail="GCS not configured")
    try:
        from google.cloud import storage
        client = storage.Client(project=resolve_gcp_project())
        bucket = client.bucket(settings.gcs_bucket_name)

        latest_blob = bucket.blob("models/latest.json")
        current = json.loads(latest_blob.download_as_text()) if latest_blob.exists() else None
        current_version = current.get("version") if isinstance(current, dict) else None

        history: list[dict] | None
        try:
            history = _load_accuracy_history(
                client.bucket(accuracy_store.bucket_name or settings.gcs_bucket_name),
                strict=True,
            )
        except Exception:
            logger.warning("Failed to load accuracy history for model candidates", exc_info=True)
            history = None

        candidates = []
        for blob in bucket.list_blobs(prefix="models/candidates/"):
            if not blob.name.endswith(".json"):
                continue
            version = blob.name.rsplit("/", 1)[-1][: -len(".json")]
            try:
                meta = json.loads(blob.download_as_text())
                if not isinstance(meta, dict):
                    raise ValueError("candidate metadata is not an object")
            except Exception:
                candidates.append({
                    "version": version,
                    "status": "invalid",
                    "approvable": False,
                    "evaluation_status": "unavailable",
                })
                continue
            model_sha256 = meta.get("model_sha256")
            evaluations = None
            if history is not None:
                evaluations = [h for h in history if model_sha256 and h["model_sha256"] == model_sha256]
            if evaluations is None:
                evaluation_status = "unavailable"
            elif evaluations:
                evaluation_status = "evaluated"
            else:
                evaluation_status = "not_evaluated"
            is_serving = version == current_version
            candidates.append({
                "version": version,
                "created_at": meta.get("created_at"),
                "status": "serving" if is_serving else "candidate",
                "approvable": _is_model_version(version) and not is_serving,
                "model_sha256": model_sha256,
                "dataset_size": meta.get("dataset_size"),
                # Training-time validation; see evaluation_scope for how it was split.
                "val_accuracy": meta.get("val_accuracy"),
                "evaluation_scope": meta.get("evaluation_scope"),
                "evaluation_status": evaluation_status,
                "evaluation_count": len(evaluations) if evaluations is not None else None,
                "latest_evaluation": evaluations[-1] if evaluations else None,
            })
        candidates.sort(key=lambda c: c["version"], reverse=True)

        current_summary = None
        if isinstance(current, dict):
            current_summary = {
                "version": current_version,
                "created_at": current.get("created_at"),
                "approved_by": current.get("approved_by"),
            }
        return {"current": current_summary, "candidates": candidates}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/v1/model/candidates/{version}/approve")
def approve_model_candidate(version: str, _admin: dict = Depends(require_admin)) -> dict:
    if not version.isdigit() or len(version) != 14:
        raise HTTPException(status_code=400, detail="invalid model version")
    if not settings.gcs_bucket_name:
        raise HTTPException(status_code=503, detail="GCS not configured")
    try:
        from google.cloud import storage
        client = storage.Client(project=resolve_gcp_project())
        bucket = client.bucket(settings.gcs_bucket_name)
        candidate = bucket.blob(f"models/candidates/{version}.json")
        if not candidate.exists():
            raise HTTPException(status_code=404, detail="model candidate not found")
        meta = json.loads(candidate.download_as_text())
        bucket.blob("models/latest.json").upload_from_string(
            json.dumps({**meta, "approved_by": _admin.get("uid")}),
            content_type="application/json",
        )
        return {"status": "approved", **meta}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/v1/model/download/{filename}")
def download_model_file(filename: str) -> Response:
    """Download the latest model file (tflite or labels.txt) from GCS."""
    if filename not in ("tile_classifier.tflite", "labels.txt"):
        raise HTTPException(status_code=400, detail="Invalid filename")
    if not settings.gcs_bucket_name:
        raise HTTPException(status_code=503, detail="GCS not configured")
    try:
        from google.cloud import storage
        client = storage.Client(project=resolve_gcp_project())
        bucket = client.bucket(settings.gcs_bucket_name)

        # Get latest version
        latest_blob = bucket.blob("models/latest.json")
        if not latest_blob.exists():
            raise HTTPException(status_code=404, detail="No model available")
        meta = json.loads(latest_blob.download_as_text())
        version = meta["version"]

        blob = bucket.blob(f"models/{version}/{filename}")
        if not blob.exists():
            raise HTTPException(status_code=404, detail=f"{filename} not found")

        data = blob.download_as_bytes()
        content_type = "application/octet-stream" if filename.endswith(".tflite") else "text/plain"
        return Response(content=data, media_type=content_type,
                        headers={"X-Model-Version": version})
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/v1/capabilities")
def get_capabilities():
    return {"mahjong_variants": ["yonma", "sanma"], "sanma_profile": "sanma_standard_v1", "extracted_tiles": "manual_north"}
