#!/bin/sh
# 今のコードから docs/screens/ の画像と画面遷移図を作り直す。必要なものは README.md を参照
set -eu
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(dirname "$(dirname "$HERE")")
PYTHON=${PYTHON:-python3}
IMAGE=tsumoai-design-docs
RUN="$IMAGE-$$"
WORK=$(mktemp -d)
mkdir "$WORK/app" "$WORK/shots"
cleanup() {
  docker rm -f "$RUN" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT
trap 'exit 1' INT TERM

echo "1/4 計算用のサーバーを起動"
# APIキーを渡さないので、有料のAIは呼ばれない
docker build -q -t "$IMAGE" -f - "$ROOT" >/dev/null <<'DOCKERFILE'
FROM python:3.14-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
DOCKERFILE
docker run -d --name "$RUN" -p 127.0.0.1::8080 -v "$ROOT/app:/srv/app:ro" -v "$ROOT/ml/output:/srv/ml/output:ro" \
  -e PYTHONDONTWRITEBYTECODE=1 "$IMAGE" uvicorn app.main:app --host 0.0.0.0 --port 8080 >/dev/null
API="http://$(docker port "$RUN" 8080/tcp | head -1)"
i=0
until curl -sf -o /dev/null "$API/"; do
  i=$((i + 1))
  [ $i -lt 60 ] || { docker logs "$RUN" >&2; exit 1; }
  sleep 1
done

echo "2/4 アプリの画面を撮る"
# 撮影のための変更は、アプリの複製にだけ加える
(cd "$ROOT" && git ls-files -z -co --exclude-standard mobile | xargs -0 tar cf - ) | tar xf - -C "$WORK/app"
patch -s -p1 -d "$WORK/app" <"$HERE/app_for_capture.patch"
cp "$HERE/capture_extra_test.dart" "$WORK/app/mobile/test/screenshots/"
(
  cd "$WORK/app/mobile"
  flutter pub get >/dev/null
  flutter test test/screenshots/capture_test.dart test/screenshots/capture_extra_test.dart \
    --dart-define=SCREENSHOT_DIR="$WORK/shots" --dart-define=API_URL="$API"
) >"$WORK/flutter.log" 2>&1 || { tail -60 "$WORK/flutter.log" >&2; exit 1; }

echo "3/4 Web ページを撮る"
"$PYTHON" "$HERE/web_shots.py" "$API" "$WORK/shots"

echo "4/4 画像と図を書き出す"
"$PYTHON" "$HERE/export.py" "$WORK/shots" "$ROOT/docs/screens"
"$PYTHON" "$HERE/navigation_drawio.py" "$ROOT/docs/tsumoai-mobile-navigation.drawio"
