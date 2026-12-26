// 管理ダッシュボード。API の結果は dashboardState にだけ保存し、画面は render* が
// そこから描く。load* は DOM を直接触らない。API が返さない値は表示しない。

const TILES = [
  ...Array.from({length: 9}, (_, i) => `${i + 1}m`), '5mr',
  ...Array.from({length: 9}, (_, i) => `${i + 1}p`), '5pr',
  ...Array.from({length: 9}, (_, i) => `${i + 1}s`), '5sr',
  'E', 'S', 'W', 'N', 'P', 'F', 'C',
];
const TILE_NAMES = {
  '1m':'一萬', '2m':'二萬', '3m':'三萬', '4m':'四萬', '5m':'五萬',
  '6m':'六萬', '7m':'七萬', '8m':'八萬', '9m':'九萬', '5mr':'赤五萬',
  '1p':'一筒', '2p':'二筒', '3p':'三筒', '4p':'四筒', '5p':'五筒',
  '6p':'六筒', '7p':'七筒', '8p':'八筒', '9p':'九筒', '5pr':'赤五筒',
  '1s':'一索', '2s':'二索', '3s':'三索', '4s':'四索', '5s':'五索',
  '6s':'六索', '7s':'七索', '8s':'八索', '9s':'九索', '5sr':'赤五索',
  'E':'東', 'S':'南', 'W':'西', 'N':'北', 'P':'白', 'F':'發', 'C':'中',
};
const TILE_GROUPS = [
  ['萬子', TILES.slice(0, 10)], ['筒子', TILES.slice(10, 20)],
  ['索子', TILES.slice(20, 30)], ['字牌', TILES.slice(30)],
];
const SOURCE_NAMES = {user: 'ユーザー撮影', camerash: 'Camerash', kaggle: 'Kaggle'};
const MODE_NAMES = {local: 'ローカルモデル単体（local）', pipeline: '認識処理全体（pipeline）'};
const REGION_NAMES = {data: '学習データ', model: '現在のモデル', accuracy: '精度推移', history: '再学習履歴'};
const BUILD_STATUSES = {
  SUCCESS: ['成功', 'success'], QUEUED: ['待機中', 'active'], WORKING: ['実行中', 'active'],
  FAILURE: ['失敗', 'failure'], INTERNAL_ERROR: ['内部エラー', 'failure'],
  TIMEOUT: ['タイムアウト', 'failure'], EXPIRED: ['期限切れ', 'failure'],
  CANCELLED: ['キャンセル', 'other'],
};
const PAGE_SIZE = 60;
const POLL_INTERVAL_MS = 15000;
// 起動直後の build が履歴に出るまで待つ回数。超えたら履歴どおりの表示に戻す。
const PENDING_BUILD_POLLS = 4;
// 学習データの集計 API が数える上限（training_data_store.get_stats の limit）。
const STATS_LIMIT = 10000;

function createDashboardState() {
  const region = () => ({status: 'loading', data: null, error: null});
  return {
    session: null,
    updatedAt: null,
    regions: {data: region(), model: region(), accuracy: region(), history: region()},
    period: '',
    list: {
      status: 'loading', error: null, moreFailed: false, ids: [], limit: PAGE_SIZE, hasMore: false,
      filters: {tile: '', source: ''}, sequence: 0,
    },
    cards: new Map(),
    deletedIds: new Set(),
    mutationCount: 0,
    retrain: {phase: 'idle', message: '', error: false, pendingBuildId: null, pendingPolls: 0, wasActive: false},
  };
}
let dashboardState = createDashboardState();
let started = false;
let pollTimer = null;
let statsTimer = null;
let mutationQueue = Promise.resolve();

const byId = id => document.getElementById(id);
const authFetch = (url, options = {}) => window.TsumoAuth.fetch(url, options, {admin: true});
const tileName = code => TILE_NAMES[code] || code || '不明';
const sourceName = source => SOURCE_NAMES[source] || source || '不明';

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>'"]/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;',
  })[char]);
}

// ── 表示用の整形 ──

function validDate(value) {
  const date = value ? new Date(value) : null;
  return date && !Number.isNaN(date.getTime()) ? date : null;
}
function formatDateTime(value) {
  return validDate(value)?.toLocaleString('ja-JP', {dateStyle: 'medium', timeStyle: 'short'}) || '記録なし';
}
function formatDate(value) {
  return validDate(value)?.toLocaleDateString('ja-JP') || '記録なし';
}
function formatDuration(seconds) {
  if (seconds == null) return '—';
  const minutes = Math.floor(seconds / 60);
  return minutes ? `${minutes}分 ${seconds % 60}秒` : `${seconds}秒`;
}
function formatRate(rate) {
  return typeof rate === 'number' ? `${(rate * 100).toFixed(1)}%` : '未計測';
}
function formatCount(value) {
  return Number(value).toLocaleString('ja-JP');
}
function buildStatus(status) {
  const [label, kind] = BUILD_STATUSES[status] || [status || '不明', 'other'];
  return {label, kind};
}
const isActiveBuild = build => buildStatus(build.status).kind === 'active';

// ── 集計（API の応答だけから求める） ──

// 不足の基準は API にないため、1牌種あたりの平均の半分未満とし、画面にも書く。
function summarizeTiles(stats) {
  const byTile = stats.by_tile_code || {};
  const items = TILES.map((tile, order) => ({tile, count: Number(byTile[tile] || 0), order}));
  const average = items.reduce((sum, item) => sum + item.count, 0) / TILES.length;
  const threshold = average / 2;
  items.forEach(item => { item.short = item.count === 0 || item.count < threshold; });
  const ranking = [...items].sort((a, b) => a.count - b.count || a.order - b.order);
  return {
    items, ranking, average,
    collected: items.filter(item => item.count > 0).length,
    shortages: ranking.filter(item => item.short),
    unknown: Object.entries(byTile).filter(([tile]) => !TILE_NAMES[tile]),
  };
}

// 値がある最新の評価と、同じ評価方法での一つ前の評価。評価方法が違う値とは比べない。
function latestMetric(history, key) {
  const measured = history.filter(item => typeof item[key] === 'number');
  const latest = measured.at(-1);
  if (!latest) return null;
  const previous = measured.slice(0, -1).filter(item => item.mode === latest.mode).at(-1) || null;
  return {latest, previous, delta: previous ? latest[key] - previous[key] : null};
}

function withinPeriod(items, key, days, now = Date.now()) {
  if (!days) return items;
  const since = now - Number(days) * 86400000;
  return items.filter(item => (validDate(item[key])?.getTime() ?? -Infinity) >= since);
}

function trainingIsActive(state) {
  const builds = state.regions.history.data || [];
  return Boolean(state.retrain.pendingBuildId) || builds.some(isActiveBuild);
}

function attentionItems(state) {
  const {data, model, accuracy, history} = state.regions;
  const items = [];
  const failed = (key, error) => items.push({
    kind: 'error', text: `${REGION_NAMES[key]}を取得できませんでした: ${error.message}`, error, region: key,
  });
  if (data.error || state.list.error) failed('data', data.error || state.list.error);
  if (model.error) failed('model', model.error);
  if (accuracy.error) failed('accuracy', accuracy.error);
  if (history.error) failed('history', history.error);
  if (model.data?.status === 'no_model') {
    items.push({kind: 'warning', text: '公開中の学習済みモデルがありません。アプリ同梱モデルが使われます。'});
  }
  const latestBuild = history.data?.[0];
  if (latestBuild && buildStatus(latestBuild.status).kind === 'failure') {
    items.push({
      kind: 'warning', link: 'operationTitle', linkText: '履歴を見る',
      text: `直近の再学習が成功していません（${buildStatus(latestBuild.status).label}・${formatDateTime(latestBuild.start_time || latestBuild.create_time)}）。`,
    });
  }
  if (data.data) {
    const {shortages} = summarizeTiles(data.data.stats);
    if (shortages.length) {
      const names = shortages.slice(0, 5).map(item => `${tileName(item.tile)} ${item.count}枚`).join('、');
      items.push({
        kind: 'warning', link: 'shortageTitle', linkText: '不足を見る',
        text: `データが少ない牌が${shortages.length}種あります（${names}${shortages.length > 5 ? ' ほか' : ''}）。`,
      });
    }
  }
  return items;
}

// ── 描画の共通部品 ──

const renderedHtml = new Map();
// 内容が同じなら触らない。自動更新でスクロール位置・開いた詳細・フォーカスを失わせないため。
function setHtml(id, html) {
  if (renderedHtml.get(id) === html) return;
  const element = byId(id);
  const open = [...element.querySelectorAll('details[open][data-key]')].map(item => item.dataset.key);
  const scrolled = [...element.querySelectorAll('[data-scroll]')].map(item => [item.dataset.scroll, item.scrollTop]);
  element.innerHTML = html;
  renderedHtml.set(id, html);
  open.forEach(key => element.querySelector(`details[data-key="${key}"]`)?.setAttribute('open', ''));
  scrolled.forEach(([key, top]) => {
    const target = element.querySelector(`[data-scroll="${key}"]`);
    if (target) target.scrollTop = top;
  });
}

function recoveryButton(error, region) {
  // 401 と 403 は再試行しても直らないので、ログインし直す導線にする。
  if (error.status === 401 || error.status === 403) {
    return '<button class="button button-secondary button-small" type="button" data-action="sign-out">ログインし直す</button>';
  }
  return `<button class="button button-secondary button-small" type="button" data-action="reload" data-region="${region}">再試行</button>`;
}

function errorNotice(error, region, hasPreviousData = false) {
  return `<div class="notice notice-error"><p>${escapeHtml(error.message)}${
    hasPreviousData ? '<br>前回取得した内容を表示しています。' : ''}</p>${recoveryButton(error, region)}</div>`;
}

const loadingHtml = '<div class="skeleton">読み込み中…</div>';
const emptyHtml = text => `<p class="empty">${escapeHtml(text)}</p>`;

// 領域ごとの「読み込み中・失敗・前回分を表示中」をここだけで扱う。
function regionHtml(key, render) {
  const region = dashboardState.regions[key];
  const notice = region.error ? errorNotice(region.error, key, region.data !== null) : '';
  if (region.data === null) return notice || loadingHtml;
  return notice + render(region.data);
}

// ── ヘッダー・要対応・概要 ──

const badge = (label, kind) => `<span class="badge badge-${kind}">${escapeHtml(label)}</span>`;

function modelLabel(model) {
  if (model.status === 'ok') return `v${model.version}（配信モデル）`;
  return 'アプリ同梱モデル（配信なし）';
}

function shortRegion(key, render) {
  const region = dashboardState.regions[key];
  if (region.data !== null) return render(region.data) + (region.error ? ' <small>（更新に失敗）</small>' : '');
  return region.error ? '<span class="muted">取得できません</span>' : '<span class="muted">読み込み中…</span>';
}

function trainingBadge(builds) {
  if (dashboardState.retrain.pendingBuildId && !builds.some(isActiveBuild)) return badge('開始しました', 'active');
  if (!builds.length) return '<span class="muted">履歴なし</span>';
  const {label, kind} = buildStatus(builds[0].status);
  return `${badge(label, kind)} <small>${escapeHtml(formatDateTime(builds[0].start_time || builds[0].create_time))}</small>`;
}

function renderHeader() {
  const state = dashboardState;
  setHtml('headerModel', shortRegion('model', model => escapeHtml(modelLabel(model))));
  setHtml('headerTraining', shortRegion('history', trainingBadge));
  setHtml('headerUpdated', state.updatedAt ? escapeHtml(formatDateTime(state.updatedAt)) : '<span class="muted">未取得</span>');
  const errors = attentionItems(state).filter(item => item.kind === 'error').length;
  setHtml('headerErrors', errors ? `${badge(`取得失敗 ${errors}件`, 'failure')} <a href="#attention">内容を見る</a>` : '');
}

function renderAttention() {
  const items = attentionItems(dashboardState);
  byId('attention').hidden = items.length === 0;
  setHtml('attentionList', items.map(item => `
    <li class="attention-${item.kind}">
      <span>${escapeHtml(item.text)}</span>
      ${item.region ? recoveryButton(item.error, item.region) : ''}
      ${item.link ? `<a href="#${item.link}">${item.linkText}</a>` : ''}
    </li>`).join(''));
}

function kpiCard(label, key, render) {
  const region = dashboardState.regions[key];
  let content;
  if (region.data === null) {
    content = region.error ? {value: '取得できません', muted: true, notes: []} : {value: '読み込み中…', muted: true, notes: []};
  } else {
    content = render(region.data);
  }
  return `<div class="kpi">
    <div class="kpi-label">${label}</div>
    <div class="kpi-value${content.muted ? ' muted' : ''}${content.text ? ' kpi-text' : ''}">${escapeHtml(content.value)}</div>
    <div class="kpi-notes">${content.notes.map(note => `<span>${escapeHtml(note)}</span>`).join('')}</div>
  </div>`;
}

function metricCard(label, key) {
  return kpiCard(label, 'accuracy', history => {
    const metric = latestMetric(history, key);
    if (!metric) return {value: '未計測', muted: true, notes: ['評価の記録がありません']};
    const {latest, previous, delta} = metric;
    const points = delta === null ? '' : `${delta >= 0 ? '+' : ''}${(delta * 100).toFixed(1)}pt`;
    return {
      value: formatRate(latest[key]),
      notes: [
        `${formatDate(latest.evaluated_at)}の評価${latest.n == null ? '' : `・${latest.n}件`}・${latest.mode || '評価方法の記録なし'}`,
        previous ? `前回差 ${points}（${formatDate(previous.evaluated_at)}）` : '前回差なし（同じ評価方法の前回がありません）',
      ],
    };
  });
}

function renderKpis() {
  setHtml('kpis', [
    kpiCard('総画像数', 'data', ({stats, timeline}) => {
      const last = (timeline || []).at(-1);
      const total = Number(stats.total || 0);
      return {
        value: total >= STATS_LIMIT ? `${formatCount(total)}以上` : formatCount(total),
        notes: ['全期間', last ? `直近の登録日 ${formatDate(last.date)} に +${formatCount(last.count)}枚` : '登録日の記録なし'],
      };
    }),
    kpiCard('牌種', 'data', ({stats}) => {
      const tiles = summarizeTiles(stats);
      return {
        value: `${tiles.collected} / ${TILES.length}種`,
        notes: [`不足 ${tiles.shortages.length}種`, '全期間・平均枚数の半分未満を不足とする'],
      };
    }),
    kpiCard('訂正データ', 'data', ({stats}) => {
      const accuracy = stats.recognition_accuracy || {};
      if (!accuracy.total) return {value: '未計測', muted: true, notes: ['認識結果が残っているデータがありません']};
      const [day, last] = Object.entries(accuracy.by_day || {}).at(-1) || [];
      return {
        value: `${formatCount(accuracy.corrected || 0)}枚`,
        notes: [
          `全期間・認識結果のある${formatCount(accuracy.total)}枚中`,
          ...(last ? [`直近の登録日 ${formatDate(day)} に +${formatCount(last.total - last.correct)}枚`] : []),
        ],
      };
    }),
    metricCard('牌単位正解率', 'tile_accuracy'),
    metricCard('手牌完全一致率', 'exact_match_rate'),
    kpiCard('現在のモデル', 'model', model => model.status === 'ok'
      ? {value: `v${model.version}`, text: true, notes: ['配信モデル', `学習 ${formatDateTime(model.created_at)}`]}
      : {value: '配信なし', muted: true, notes: ['アプリ同梱モデルを使用']}),
  ].join(''));
}

// ── モデル運用 ──

function renderServingModel() {
  setHtml('servingModel', regionHtml('model', model => {
    if (model.status !== 'ok') return `<p>${escapeHtml(modelLabel(model))}</p>`;
    return `<dl class="facts">
      <div><dt>version</dt><dd>${escapeHtml(model.version)}</dd></div>
      <div><dt>source</dt><dd>配信モデル</dd></div>
      <div><dt>学習日時</dt><dd>${escapeHtml(formatDateTime(model.created_at))}</dd></div>
      <div><dt>学習時の検証精度</dt><dd>${escapeHtml(formatRate(model.val_accuracy))}<small>（参考値）</small></dd></div>
    </dl>`;
  }));
}

function renderRetrain() {
  const {retrain, regions} = dashboardState;
  const active = trainingIsActive(dashboardState);
  const build = (regions.history.data || []).find(isActiveBuild);
  const lines = [];
  if (active) {
    const start = build && validDate(build.start_time);
    lines.push(`<p>${badge(build ? buildStatus(build.status).label : '開始しました', 'active')}${
      start ? ` ${escapeHtml(formatDateTime(build.start_time))}に開始` : ''}</p>`);
    lines.push('<p class="note">15秒ごとに状態を確認しています。このページを閉じても、再学習は Cloud Build で続きます。</p>');
  } else {
    lines.push(`<p class="note">Cloud Build で学習データから候補モデルを作ります。完了しても自動では公開しません。</p>`);
  }
  if (retrain.message) lines.push(`<p class="${retrain.error ? 'text-error' : 'text-success'}">${escapeHtml(retrain.message)}</p>`);
  setHtml('retrainStatus', lines.join(''));
  const button = byId('retrainBtn');
  button.disabled = active || retrain.phase === 'starting';
  button.textContent = retrain.phase === 'starting' ? '開始しています…' : active ? '再学習中' : 'モデル再学習';
}

function renderHistory() {
  setHtml('trainingHistory', regionHtml('history', builds => {
    if (!builds.length) return emptyHtml('再学習の実行履歴はありません');
    return `<table class="history-table">
      <thead><tr><th>結果</th><th>開始日時</th><th>終了日時</th><th>所要時間</th><th>詳細</th></tr></thead>
      <tbody>${builds.map(build => {
        const {label, kind} = buildStatus(build.status);
        const safeLogUrl = typeof build.log_url === 'string' && build.log_url.startsWith('https://') ? build.log_url : null;
        return `<tr>
          <td data-label="結果"><div>${badge(label, kind)}${build.failure_detail ? `<br><small>${escapeHtml(build.failure_detail)}</small>` : ''}</div></td>
          <td data-label="開始日時">${escapeHtml(formatDateTime(build.start_time || build.create_time))}</td>
          <td data-label="終了日時">${build.finish_time ? escapeHtml(formatDateTime(build.finish_time)) : '—'}</td>
          <td data-label="所要時間">${escapeHtml(formatDuration(build.duration_seconds))}</td>
          <td data-label="詳細">${safeLogUrl ? `<a href="${escapeHtml(safeLogUrl)}" target="_blank" rel="noopener noreferrer">ログを開く</a>` : escapeHtml(build.build_id)}</td>
        </tr>`;
      }).join('')}</tbody>
    </table>`;
  }));
}

// ── グラフ（外部ライブラリなし） ──

const charts = new Map();

function niceMax(value) {
  if (value <= 4) return 4;
  const unit = 10 ** Math.floor(Math.log10(value));
  return [1, 2, 4, 5, 10].map(step => step * unit).find(step => step >= value);
}

// spec: {key, dates, series: [{name, className, values}], yMax, format, axisFormat?, extra?}
function lineChart(spec, width) {
  charts.set(spec.key, spec);
  const height = 180, left = 48, right = 56, top = 12, bottom = 26;
  const innerWidth = Math.max(width - left - right, 60), innerHeight = height - top - bottom;
  const times = spec.dates.map(date => validDate(date)?.getTime() ?? 0);
  const first = times[0], span = times.at(-1) - first;
  const x = index => left + (span ? (times[index] - first) / span : 0.5) * innerWidth;
  const y = value => top + innerHeight * (1 - value / spec.yMax);
  spec.x = x;
  const grid = [0, 0.5, 1].map(ratio => {
    const value = spec.yMax * ratio;
    return `<line class="${ratio ? 'gridline' : 'axis'}" x1="${left}" x2="${left + innerWidth}" y1="${y(value)}" y2="${y(value)}"/>
      <text x="${left - 8}" y="${y(value) + 4}" text-anchor="end">${escapeHtml((spec.axisFormat || spec.format)(value))}</text>`;
  }).join('');
  const ends = [];
  const lines = spec.series.map(series => {
    const points = series.values.map((value, index) => (value == null ? null : [x(index), y(value), value])).filter(Boolean);
    if (!points.length) return '';
    const [endX, endY, endValue] = points.at(-1);
    ends.push({endX, endY, label: spec.format(endValue)});
    return `<polyline class="line ${series.className}" points="${points.map(point => `${point[0]},${point[1]}`).join(' ')}"/>
      ${(points.length <= 20 ? points : points.slice(-1)).map(point => `<circle class="dot ${series.className}" cx="${point[0]}" cy="${point[1]}" r="4"/>`).join('')}`;
  }).join('');
  // 終点の値は重ならないときだけ添える。重なるときは凡例・ツールチップ・表で読む。
  const collides = ends.some((a, i) => ends.some((b, j) => i < j && Math.abs(a.endY - b.endY) < 14));
  const labels = collides ? '' : ends.map(end => `<text class="end-label" x="${end.endX + 9}" y="${end.endY + 4}">${escapeHtml(end.label)}</text>`).join('');
  const dates = span
    ? `<text x="${left}" y="${height - 6}">${escapeHtml(formatDate(spec.dates[0]))}</text>
       <text x="${left + innerWidth}" y="${height - 6}" text-anchor="end">${escapeHtml(formatDate(spec.dates.at(-1)))}</text>`
    : `<text x="${left + innerWidth / 2}" y="${height - 6}" text-anchor="middle">${escapeHtml(formatDate(spec.dates[0]))}</text>`;
  const legend = spec.series.length > 1
    ? `<div class="legend">${spec.series.map(series => `<span><i class="swatch ${series.className}"></i>${escapeHtml(series.name)}</span>`).join('')}</div>` : '';
  const rows = spec.dates.map((date, index) => `<tr><td>${escapeHtml(formatDate(date))}</td>${
    spec.series.map(series => `<td>${series.values[index] == null ? '未計測' : escapeHtml(spec.format(series.values[index]))}</td>`).join('')
  }${spec.extra ? `<td>${escapeHtml(spec.extra.values[index])}</td>` : ''}</tr>`).reverse().join('');
  return `${legend}
    <div class="chart-plot" data-chart="${escapeHtml(spec.key)}">
      <svg viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" role="img" aria-label="${escapeHtml(spec.label)}。値は下の表で確認できます。">
        ${grid}${lines}${labels}${dates}
        <line class="crosshair" x1="0" x2="0" y1="${top}" y2="${top + innerHeight}" visibility="hidden"/>
      </svg>
      <div class="chart-tooltip" hidden></div>
    </div>
    <details class="chart-table" data-key="${escapeHtml(spec.key)}"><summary>数値を表で見る</summary>
      <div class="table-scroll" data-scroll="${escapeHtml(spec.key)}"><table>
        <thead><tr><th>日付</th>${spec.series.map(series => `<th>${escapeHtml(series.name)}</th>`).join('')}${spec.extra ? `<th>${escapeHtml(spec.extra.name)}</th>` : ''}</tr></thead>
        <tbody>${rows}</tbody></table></div>
    </details>`;
}

function hideTooltips(except = null) {
  document.querySelectorAll('.chart-plot').forEach(plot => {
    if (plot === except) return;
    plot.querySelector('.chart-tooltip').hidden = true;
    plot.querySelector('.crosshair').setAttribute('visibility', 'hidden');
  });
}

function showTooltip(event) {
  const plot = event.target.closest?.('.chart-plot') || null;
  hideTooltips(plot);
  const spec = plot && charts.get(plot.dataset.chart);
  if (!spec) return;
  const position = event.clientX - plot.getBoundingClientRect().left;
  let index = 0;
  spec.dates.forEach((_, i) => { if (Math.abs(spec.x(i) - position) < Math.abs(spec.x(index) - position)) index = i; });
  const x = spec.x(index);
  const line = plot.querySelector('.crosshair');
  line.setAttribute('x1', x);
  line.setAttribute('x2', x);
  line.setAttribute('visibility', 'visible');
  const tooltip = plot.querySelector('.chart-tooltip');
  tooltip.innerHTML = `<strong>${escapeHtml(formatDate(spec.dates[index]))}</strong>${spec.series.map(series =>
    `<span><i class="swatch ${series.className}"></i>${escapeHtml(series.name)} <b>${series.values[index] == null ? '未計測' : escapeHtml(spec.format(series.values[index]))}</b></span>`).join('')}`;
  tooltip.hidden = false;
  tooltip.style.left = `${Math.max(0, Math.min(x + 10, plot.clientWidth - tooltip.offsetWidth))}px`;
}

const chartWidth = id => Math.max(240, Math.floor(byId(id).clientWidth || 480));

function renderAccuracyCharts() {
  setHtml('accuracyCharts', regionHtml('accuracy', history => {
    if (!history.length) return emptyHtml('未計測です。評価の記録がまだありません。');
    const visible = withinPeriod(history, 'evaluated_at', dashboardState.period).filter(item => validDate(item.evaluated_at));
    if (!visible.length) return emptyHtml('この期間の評価はありません。期間を広げてください。');
    const modes = [...new Set(visible.map(item => item.mode ?? null))];
    return modes.map(mode => {
      const items = visible.filter(item => (item.mode ?? null) === mode);
      const name = mode ? MODE_NAMES[mode] || mode : '評価方法の記録なし';
      return `<h4>${escapeHtml(name)}</h4>${lineChart({
        key: `accuracy-${mode}`, label: `認識精度の推移 ${name}`, dates: items.map(item => item.evaluated_at),
        series: [
          {name: '牌単位正解率', className: 'series-1', values: items.map(item => item.tile_accuracy)},
          {name: '手牌完全一致率', className: 'series-2', values: items.map(item => item.exact_match_rate)},
        ],
        extra: {name: '評価件数', values: items.map(item => item.n ?? '記録なし')},
        yMax: 1, format: formatRate, axisFormat: value => `${Math.round(value * 100)}%`,
      }, chartWidth('accuracyCharts'))}`;
    }).join('');
  }));
}

function renderTimeline() {
  setHtml('timelineChart', regionHtml('data', ({timeline}) => {
    if (!timeline?.length) return emptyHtml('登録日が記録されたデータがまだありません');
    const visible = withinPeriod(timeline, 'date', dashboardState.period);
    if (!visible.length) return emptyHtml('この期間に登録されたデータはありません。期間を広げてください。');
    return lineChart({
      key: 'timeline', label: '学習データの累積枚数の推移', dates: visible.map(item => item.date),
      series: [{name: '累積枚数', className: 'series-1', values: visible.map(item => item.cumulative_count)}],
      extra: {name: 'その日の登録', values: visible.map(item => item.count)},
      yMax: niceMax(visible.at(-1).cumulative_count), format: value => formatCount(Math.round(value)),
    }, chartWidth('timelineChart'));
  }));
}

// ── 分布・訂正実績 ──

function barRow(name, ratio, value, {short = false} = {}) {
  return `<li class="bar-row${short ? ' short' : ''}"><span>${escapeHtml(name)}</span>
    <span class="bar-track"><span style="width:${(ratio * 100).toFixed(1)}%"></span></span>
    <span class="bar-value">${escapeHtml(value)}${short ? '<span class="visually-hidden">（不足）</span>' : ''}</span></li>`;
}

function renderDistribution() {
  setHtml('distribution', regionHtml('data', ({stats}) => {
    if (!stats.total) return emptyHtml('学習データがまだありません');
    const tiles = summarizeTiles(stats);
    const max = Math.max(...tiles.items.map(item => item.count), 1);
    const find = tile => tiles.items.find(item => item.tile === tile);
    const sources = Object.entries(stats.by_source || {}).map(([source, count]) => `${sourceName(source)} ${formatCount(count)}枚`).join('・');
    return `<p class="note">取得元: ${escapeHtml(sources)}</p>
      <div class="legend"><span><i class="swatch series-1"></i>通常</span><span><i class="swatch swatch-short"></i>不足（平均の半分未満）</span></div>
      <div class="distribution-groups">${TILE_GROUPS.map(([label, group]) => `<div><h4>${label}</h4><ul class="bars">${
        group.map(tile => barRow(tileName(tile), find(tile).count / max, formatCount(find(tile).count), {short: find(tile).short})).join('')
      }</ul></div>`).join('')}</div>
      ${tiles.unknown.length ? `<p class="note">牌種にないラベル: ${escapeHtml(tiles.unknown.map(([tile, count]) => `${tile} ${count}枚`).join('、'))}</p>` : ''}`;
  }));
}

function renderShortage() {
  setHtml('shortageRanking', regionHtml('data', ({stats}) => {
    const tiles = summarizeTiles(stats);
    const row = (item, index) => `<li><span class="rank">${index + 1}</span><span>${escapeHtml(tileName(item.tile))}</span><b>${formatCount(item.count)}枚</b>${item.short ? badge('不足', 'failure') : ''}</li>`;
    return `<p class="note">1牌種あたりの平均は${tiles.average.toFixed(1)}枚です。その半分未満を不足としています。</p>
      <ol class="ranking">${tiles.ranking.slice(0, 10).map(row).join('')}</ol>
      <details data-key="ranking"><summary>11位以降を見る</summary><ol class="ranking">${tiles.ranking.slice(10).map((item, index) => row(item, index + 10)).join('')}</ol></details>`;
  }));
}

function renderCorrection() {
  setHtml('correctionAccuracy', regionHtml('data', ({stats}) => {
    const accuracy = stats.recognition_accuracy || {};
    if (!accuracy.total) return emptyHtml('未計測です。認識結果が残っている学習データがまだありません。');
    const rate = item => item.correct / item.total;
    const measured = TILES.filter(tile => accuracy.by_actual_tile?.[tile]);
    const missing = TILES.filter(tile => !accuracy.by_actual_tile?.[tile]);
    const days = withinPeriod(
      Object.entries(accuracy.by_day || {}).map(([day, item]) => ({day, ...item})), 'day', dashboardState.period);
    const confusions = accuracy.top_confusions || [];
    return `<dl class="facts facts-row">
        <div><dt>対象（全期間）</dt><dd>${formatCount(accuracy.total)}枚</dd></div>
        <div><dt>訂正なし</dt><dd>${formatCount(accuracy.correct || 0)}枚</dd></div>
        <div><dt>訂正あり</dt><dd>${formatCount(accuracy.corrected || 0)}枚</dd></div>
        <div><dt>一致率</dt><dd>${formatRate((accuracy.correct || 0) / accuracy.total)}</dd></div>
      </dl>
      <div class="correction-groups">
        <div><h4>牌種別（全期間）</h4><ul class="bars" data-scroll="correction-tile">${
          measured.map(tile => barRow(tileName(tile), rate(accuracy.by_actual_tile[tile]), `${formatRate(rate(accuracy.by_actual_tile[tile]))}（${accuracy.by_actual_tile[tile].total}枚）`)).join('')
        }</ul>${missing.length ? `<p class="note">未計測の牌: ${missing.map(tileName).join('、')}</p>` : ''}</div>
        <div><h4>登録日別（選んだ期間）</h4>${days.length ? `<ul class="bars" data-scroll="correction-day">${
          days.reverse().map(item => barRow(formatDate(item.day), rate(item), `${formatRate(rate(item))}（${item.total}枚）`)).join('')
        }</ul>` : emptyHtml('この期間のデータはありません')}</div>
        <div><h4>多い訂正（全期間）</h4>${confusions.length ? `<ol class="ranking">${
          confusions.map((item, index) => `<li><span class="rank">${index + 1}</span><span>${escapeHtml(tileName(item.predicted))} → ${escapeHtml(tileName(item.actual))}</span><b>${formatCount(item.count)}枚</b></li>`).join('')
        }</ol>` : emptyHtml('訂正はありません')}</div>
      </div>`;
  }));
}

// ── 学習データ一覧 ──

function createCard(entry) {
  return {
    entry, draft: null, phase: 'idle', message: '', mutation: 0,
    node: null, imageUrl: null, imageStatus: 'idle',
  };
}
const isBusy = card => ['saving', 'deleting'].includes(card.phase);

// 取得結果を一覧へ反映する。入力途中・保存中のカードは作り直さない。
function mergeEntries(state, entries, {replace, startedAt}) {
  const incoming = entries.filter(entry => !state.deletedIds.has(entry.id));
  const ids = replace ? [] : [...state.list.ids];
  const known = new Set(ids);
  incoming.forEach(entry => {
    const card = state.cards.get(entry.id);
    if (!card) {
      state.cards.set(entry.id, createCard(entry));
    } else if (replace && !isBusy(card) && card.mutation <= startedAt) {
      card.entry = entry;
      if (card.draft === entry.tile_code) card.draft = null;
      if (card.draft === null) Object.assign(card, {phase: 'idle', message: ''});
    }
    if (!known.has(entry.id)) {
      known.add(entry.id);
      ids.push(entry.id);
    }
  });
  state.list.ids = ids;
  for (const [id, card] of state.cards) {
    if (!known.has(id) && card.draft === null && !isBusy(card)) {
      releaseImage(card);
      state.cards.delete(id);
    }
  }
}

function releaseImage(card) {
  if (card.imageUrl) URL.revokeObjectURL(card.imageUrl);
  if (card.node) imageObserver?.unobserve(card.node);
  Object.assign(card, {node: null, imageUrl: null, imageStatus: 'idle'});
}

// 一度失敗した画像は監視から外れているため、もう一度監視に入れて読み直す。
function retryImage(card) {
  card.imageStatus = 'idle';
  if (!card.node) return;
  if (imageObserver) imageObserver.observe(card.node);
  else loadImage(card);
}

const imageObserver = typeof IntersectionObserver === 'function'
  ? new IntersectionObserver(items => items.forEach(item => {
    if (!item.isIntersecting) return;
    imageObserver.unobserve(item.target);
    const card = dashboardState.cards.get(item.target.dataset.id);
    if (card) loadImage(card);
  }), {rootMargin: '300px'})
  : null;

// <img src> には認証ヘッダーを付けられないため、取得してから blob URL を渡す。
async function loadImage(card) {
  if (card.imageStatus !== 'idle') return;
  const {session} = dashboardState;
  card.imageStatus = 'loading';
  try {
    const response = await authFetch(`/api/v1/training-data/image/${encodeURIComponent(card.entry.id)}`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const blob = await response.blob();
    if (session !== dashboardState.session || !card.node) return;
    card.imageUrl = URL.createObjectURL(blob);
    card.imageStatus = 'ready';
  } catch (_error) {
    if (session !== dashboardState.session || !card.node) return;
    card.imageStatus = 'failed';
  }
  renderCard(card);
}

function cardMessage(card) {
  if (card.phase === 'idle' && card.draft !== null) {
    return `未保存: ${tileName(card.entry.tile_code)} → ${tileName(card.draft)}`;
  }
  return card.message;
}

function buildCardNode(card) {
  const node = byId('cardTemplate').content.firstElementChild.cloneNode(true);
  node.dataset.id = card.entry.id;
  node.querySelector('.label-select').innerHTML =
    TILES.map(tile => `<option value="${tile}">${tileName(tile)}</option>`).join('');
  card.node = node;
  if (imageObserver) imageObserver.observe(node);
  else loadImage(card);
}

function renderCard(card) {
  if (!card.node) buildCardNode(card);
  const {node, entry} = card;
  const name = tileName(entry.tile_code);
  const image = node.querySelector('img');
  image.alt = `${name}の学習画像`;
  if (card.imageUrl && image.getAttribute('src') !== card.imageUrl) image.src = card.imageUrl;
  image.hidden = card.imageStatus !== 'ready';
  const imageStatus = node.querySelector('.image-status');
  imageStatus.hidden = card.imageStatus === 'ready';
  imageStatus.textContent = card.imageStatus === 'failed' ? '画像を取得できません' : '画像を読み込み中…';
  node.querySelector('.current-label').textContent = name;
  node.querySelector('.source').textContent = sourceName(entry.source);
  node.querySelector('.created').textContent = formatDate(entry.created_at);
  const select = node.querySelector('.label-select');
  select.value = card.draft ?? entry.tile_code;
  select.disabled = isBusy(card);
  select.setAttribute('aria-label', `${name}の正しいラベル`);
  node.querySelector('.draft-actions').hidden = card.draft === null;
  node.querySelectorAll('button').forEach(button => { button.disabled = isBusy(card); });
  node.querySelector('.delete-btn').setAttribute('aria-label', `${name}の学習画像を削除`);
  const status = node.querySelector('.card-status');
  status.textContent = cardMessage(card);
  status.className = `card-status ${card.phase}`;
}

function matchingTotal(state) {
  const {filters, hasMore, ids} = state.list;
  if (!hasMore) return ids.length;
  const stats = state.regions.data.data?.stats;
  if (!stats || (filters.tile && filters.source)) return null;
  if (filters.tile) return stats.by_tile_code?.[filters.tile] ?? null;
  if (filters.source) return stats.by_source?.[filters.source] ?? null;
  return stats.total < STATS_LIMIT ? stats.total : null;
}

function renderList() {
  const {list, cards} = dashboardState;
  const grid = byId('grid');
  const loading = ['loading', 'more'].includes(list.status);
  grid.setAttribute('aria-busy', String(loading));

  // 並びが変わった所だけ動かし、残るカードの選択状態とフォーカスを保つ。
  const nodes = list.ids.map(id => {
    const card = cards.get(id);
    renderCard(card);
    return card.node;
  });
  const wanted = new Set(nodes);
  [...grid.children].forEach(node => { if (!wanted.has(node)) node.remove(); });
  nodes.forEach((node, index) => {
    if (grid.children[index] !== node) grid.insertBefore(node, grid.children[index] || null);
  });

  let notice = '';
  if (list.error && !list.moreFailed) notice = errorNotice(list.error, 'data', nodes.length > 0);
  else if (!nodes.length) notice = loading ? loadingHtml : emptyHtml('条件に合う学習データはありません');
  setHtml('listNotice', notice);
  byId('moreError').textContent = list.error && list.moreFailed ? `続きを読み込めませんでした: ${list.error.message}` : '';

  const total = matchingTotal(dashboardState);
  const drafts = [...cards.values()].filter(card => card.draft !== null).length;
  const count = !nodes.length ? '' : total === null
    ? `${formatCount(nodes.length)}枚を表示（続きあり）` : `${formatCount(total)}枚中 ${formatCount(nodes.length)}枚を表示`;
  byId('listCount').textContent = [loading ? '読み込み中…' : count, drafts ? `未保存 ${drafts}件` : ''].filter(Boolean).join('・');
  const more = byId('loadMoreBtn');
  more.hidden = !list.hasMore || !nodes.length;
  more.disabled = loading;
  more.textContent = list.status === 'more' ? '読み込み中…' : 'さらに読み込む';
}

// ── 描画のまとめ ──

const REGION_RENDERERS = {
  data: () => { renderKpis(); renderTimeline(); renderShortage(); renderDistribution(); renderCorrection(); },
  model: () => { renderKpis(); renderServingModel(); },
  accuracy: () => { renderKpis(); renderAccuracyCharts(); },
  history: () => { renderRetrain(); renderHistory(); },
};

function renderRegion(key) {
  renderHeader();
  renderAttention();
  REGION_RENDERERS[key]();
}

function renderAll() {
  Object.keys(REGION_RENDERERS).forEach(renderRegion);
  renderList();
}

// ── API 取得 ──

async function readJson(response) {
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof body.detail === 'string' ? body.detail : '';
    throw Object.assign(new Error(detail || `HTTP ${response.status}`), {status: response.status});
  }
  return body;
}

async function loadRegion(key, url, select = body => body) {
  const {session} = dashboardState;
  const region = dashboardState.regions[key];
  region.sequence = (region.sequence || 0) + 1;
  const {sequence} = region;
  const isCurrent = () => session === dashboardState.session && sequence === region.sequence;
  try {
    const data = select(await readJson(await authFetch(url)));
    if (!isCurrent()) return;
    Object.assign(region, {status: 'ready', data, error: null});
  } catch (error) {
    if (!isCurrent()) return;
    Object.assign(region, {status: 'error', error});
  }
  renderRegion(key);
}

const loadModel = () => loadRegion('model', '/api/v1/model/latest');
const loadAccuracy = () => loadRegion('accuracy', '/api/v1/metrics/accuracy-history', body => body.history || []);

async function loadHistory() {
  clearTimeout(pollTimer);
  const {session} = dashboardState;
  await loadRegion('history', '/api/v1/model/retraining-history?limit=20', body => body.builds || []);
  if (session !== dashboardState.session) return;
  const {retrain, regions} = dashboardState;
  const builds = regions.history.data || [];
  if (retrain.pendingBuildId && !regions.history.error) {
    retrain.pendingPolls += 1;
    if (builds.some(build => build.build_id === retrain.pendingBuildId)) {
      retrain.pendingBuildId = null;
    } else if (retrain.pendingPolls >= PENDING_BUILD_POLLS) {
      Object.assign(retrain, {
        pendingBuildId: null, wasActive: false, error: true,
        message: `開始した再学習（build ${retrain.pendingBuildId}）が履歴に出てきません。Cloud Build を確認してください。`,
      });
    }
  }
  const active = trainingIsActive(dashboardState);
  if (retrain.wasActive && !active) {
    const finished = builds[0] && buildStatus(builds[0].status);
    retrain.error = finished?.kind === 'failure';
    retrain.message = finished ? `再学習が終わりました（${finished.label}）。` : '';
    loadModel();
  }
  retrain.wasActive = active;
  renderRegion('history');
  clearTimeout(pollTimer);
  // 取得に失敗しても、最後に分かっている状態が実行中なら確認を続ける。
  if (active) pollTimer = setTimeout(loadHistory, POLL_INTERVAL_MS);
}

// 学習データ API は一覧と集計を一度に返す。mode で使う部分を分ける。
//   refresh: 今の件数のまま取り直す / filter: 条件を変えて先頭から
//   more: 次のページを足す / stats: 集計だけ（一覧のカードに触れない）
async function loadTrainingData(mode) {
  const state = dashboardState;
  const {session, list} = state;
  const region = state.regions.data;
  const updatesList = mode !== 'stats';
  const limit = mode === 'filter' ? PAGE_SIZE : mode === 'more' ? list.limit + PAGE_SIZE : list.limit;
  const startedAt = state.mutationCount;
  region.sequence = (region.sequence || 0) + 1;
  const {sequence} = region;
  if (updatesList) {
    list.sequence += 1;
    list.status = mode === 'more' ? 'more' : 'loading';
    list.error = null;
    if (mode === 'filter') {
      // 失敗したときに別の条件の一覧を残さない。
      mergeEntries(state, [], {replace: true, startedAt});
      list.hasMore = false;
    }
    renderList();
  }
  const listSequence = list.sequence;
  const listIsCurrent = () => session === dashboardState.session && updatesList && listSequence === list.sequence;
  const statsAreCurrent = () => session === dashboardState.session && sequence === region.sequence;

  const params = new URLSearchParams();
  // 続きの有無は API が返さないため、1件多く取って判断する。
  params.set('limit', String(updatesList ? limit + 1 : 1));
  if (updatesList && list.filters.tile) params.set('tile_code', list.filters.tile);
  if (updatesList && list.filters.source) params.set('source', list.filters.source);
  if (mode === 'refresh' || mode === 'stats') params.set('refresh', 'true');
  try {
    const body = await readJson(await authFetch(`/api/v1/training-data/list?${params}`));
    if (statsAreCurrent()) {
      Object.assign(region, {status: 'ready', data: {stats: body.stats, timeline: body.timeline}, error: null});
      state.updatedAt = new Date();
    }
    if (listIsCurrent()) {
      const entries = body.entries || [];
      mergeEntries(state, entries.slice(0, limit), {replace: mode !== 'more', startedAt});
      Object.assign(list, {status: 'ready', error: null, limit, hasMore: entries.length > limit});
      if (mode === 'refresh') {
        state.cards.forEach(card => { if (card.imageStatus === 'failed') retryImage(card); });
      }
    }
  } catch (error) {
    if (statsAreCurrent()) Object.assign(region, {status: 'error', error});
    if (listIsCurrent()) Object.assign(list, {status: 'error', error, moreFailed: mode === 'more'});
  }
  if (session !== dashboardState.session) return;
  renderRegion('data');
  renderList();
}

const RELOADERS = {
  data: () => loadTrainingData('refresh'), model: loadModel, accuracy: loadAccuracy, history: loadHistory,
};

async function refreshDashboard() {
  const button = byId('refreshAllBtn');
  button.disabled = true;
  await Promise.all(Object.values(RELOADERS).map(load => load()));
  button.disabled = false;
}

// ── 操作 ──

// サーバーは索引ファイル全体を読み書きするため、変更は1件ずつ送り、上書きし合わないようにする。
function enqueueMutation(card, {phase, waiting, request, onSuccess, failure}) {
  const {session} = dashboardState;
  Object.assign(card, {phase, message: waiting});
  renderCard(card);
  const run = async () => {
    if (session !== dashboardState.session) return;
    try {
      await readJson(await request());
      if (session !== dashboardState.session) return;
      dashboardState.mutationCount += 1;
      card.mutation = dashboardState.mutationCount;
      onSuccess();
      scheduleStatsRefresh();
    } catch (error) {
      if (session !== dashboardState.session) return;
      Object.assign(card, {phase: 'failed', message: `${failure}: ${error.message}`});
    }
    renderList();
  };
  mutationQueue = mutationQueue.then(run);
  return mutationQueue;
}

function scheduleStatsRefresh() {
  clearTimeout(statsTimer);
  statsTimer = setTimeout(() => loadTrainingData('stats'), 800);
}

// 押したボタンは無効になるか消えるため、キーボード操作の位置をカードに残す。
function keepFocusInCard(card) {
  const hadFocus = Boolean(card.node?.contains(document.activeElement));
  if (hadFocus) card.node.focus({preventScroll: true});
  return hadFocus;
}

function changeDraft(card, tile) {
  card.draft = tile === card.entry.tile_code ? null : tile;
  Object.assign(card, {phase: 'idle', message: ''});
  renderList();
}

function saveEntry(card) {
  if (card.draft === null || isBusy(card)) return undefined;
  const tile = card.draft;
  return enqueueMutation(card, {
    phase: 'saving', waiting: '保存中…', failure: '保存できませんでした',
    request: () => authFetch(
      `/api/v1/training-data/${encodeURIComponent(card.entry.id)}?tile_code=${encodeURIComponent(tile)}`, {method: 'PATCH'}),
    onSuccess: () => {
      card.entry = {...card.entry, tile_code: tile};
      // 絞り込みから外れても、押し間違いを直せるよう次の更新まで一覧に残す。
      const filter = dashboardState.list.filters.tile;
      Object.assign(card, {
        draft: null, phase: 'saved',
        message: filter && filter !== tile ? '保存しました（次の更新でこの絞り込みから外れます）' : '保存しました',
      });
    },
  });
}

function deleteEntry(card) {
  if (isBusy(card)) return undefined;
  const {id, tile_code: tile} = card.entry;
  if (!confirm(`「${tileName(tile)}」の学習画像を削除しますか？\n\nID: ${id}\n削除した画像は元に戻せません。`)) return undefined;
  const hadFocus = keepFocusInCard(card);
  return enqueueMutation(card, {
    phase: 'deleting', waiting: '削除中…', failure: '削除できませんでした',
    request: () => authFetch(`/api/v1/training-data/${encodeURIComponent(id)}`, {method: 'DELETE'}),
    onSuccess: () => {
      const {list, cards, deletedIds} = dashboardState;
      const index = list.ids.indexOf(id);
      const next = cards.get(list.ids[index + 1] || list.ids[index - 1]);
      const lostFocus = hadFocus && document.activeElement === card.node;
      deletedIds.add(id);
      list.ids = list.ids.filter(item => item !== id);
      releaseImage(card);
      cards.delete(id);
      if (lostFocus) next?.node?.focus({preventScroll: true});
    },
  });
}

async function startRetraining() {
  const {session, retrain} = dashboardState;
  if (retrain.phase === 'starting' || trainingIsActive(dashboardState)) return;
  if (!confirm('モデルの再学習を開始しますか？\n\nCloud Build で main ブランチの学習処理を実行し、候補モデルを1つ作ります。現在の配信モデルは変わりません。\n\n課金が発生する場合があります。費用の目安は無料枠内〜1回100円程度で、実行時間と無料枠の残りによって変わります。')) return;
  Object.assign(retrain, {phase: 'starting', message: '', error: false});
  renderRetrain();
  try {
    const body = await readJson(await authFetch('/api/v1/model/retrain', {method: 'POST'}));
    if (session !== dashboardState.session) return;
    Object.assign(retrain, {
      phase: 'idle', message: `再学習を開始しました（build ${body.build_id}）。`,
      pendingBuildId: body.build_id, pendingPolls: 0, wasActive: true,
    });
  } catch (error) {
    if (session !== dashboardState.session) return;
    Object.assign(retrain, {phase: 'idle', message: `再学習を開始できませんでした: ${error.message}`, error: true});
  }
  renderRegion('history');
  await loadHistory();
}

function changeFilter() {
  dashboardState.list.filters = {tile: byId('filterTile').value, source: byId('filterSource').value};
  loadTrainingData('filter');
}

const ACTIONS = {
  'sign-out': () => window.TsumoAuth.signOut(),
  'refresh-all': refreshDashboard,
  'reload': button => RELOADERS[button.dataset.region](),
  'retrain': startRetraining,
  'load-more': () => loadTrainingData('more'),
  'save-entry': (_button, card) => {
    keepFocusInCard(card);
    saveEntry(card);
  },
  'cancel-entry': (_button, card) => {
    keepFocusInCard(card);
    changeDraft(card, card.entry.tile_code);
  },
  'delete-entry': (_button, card) => deleteEntry(card),
};
const cardFor = element => dashboardState.cards.get(element.closest('.tile-card')?.dataset.id);

// ── 起動と認証 ──

function startDashboard() {
  if (started) return;
  started = true;
  const content = byId('appContent');
  byId('filterTile').innerHTML += TILES.map(tile => `<option value="${tile}">${tileName(tile)}</option>`).join('');
  content.addEventListener('click', event => {
    const button = event.target.closest('[data-action]');
    if (button && !button.disabled) ACTIONS[button.dataset.action](button, cardFor(button));
  });
  content.addEventListener('change', event => {
    const target = event.target;
    if (target.matches('.label-select')) changeDraft(cardFor(target), target.value);
    else if (target.id === 'filterTile' || target.id === 'filterSource') changeFilter();
    else if (target.id === 'periodSelect') {
      dashboardState.period = target.value;
      renderAccuracyCharts();
      renderTimeline();
      renderCorrection();
    }
  });
  content.addEventListener('pointermove', showTooltip);
  content.addEventListener('pointerdown', showTooltip);
  content.addEventListener('pointerleave', () => hideTooltips());
  if (typeof ResizeObserver === 'function') {
    const observer = new ResizeObserver(() => {
      if (!dashboardState.session) return;
      document.documentElement.style.setProperty('--topbar-height', `${byId('topbar').offsetHeight}px`);
      renderAccuracyCharts();
      renderTimeline();
    });
    ['topbar', 'accuracyCharts', 'timelineChart'].forEach(id => observer.observe(byId(id)));
  }
}

// ログアウトや利用者の切り替えで、前の管理者のデータを画面にも変数にも残さない。
function resetDashboard() {
  clearTimeout(pollTimer);
  clearTimeout(statsTimer);
  dashboardState.cards.forEach(releaseImage);
  dashboardState = createDashboardState();
  if (!started) return;
  charts.clear();
  [...renderedHtml.keys()].forEach(id => { byId(id).innerHTML = ''; });
  renderedHtml.clear();
  byId('grid').replaceChildren();
  byId('listCount').textContent = '';
  byId('userInfo').textContent = '';
  ['filterTile', 'filterSource', 'periodSelect'].forEach(id => { byId(id).value = ''; });
  byId('refreshAllBtn').disabled = false;
}

window.TsumoAuth.subscribe(({user, isAdmin}) => {
  const gate = byId('authGate');
  const content = byId('appContent');
  const generation = window.TsumoAuth.sessionGeneration;
  const allowed = Boolean(user) && isAdmin === true;
  gate.hidden = allowed;
  content.hidden = !allowed;
  if (!allowed) {
    resetDashboard();
    // 認証そのものを確認できなかったときは、web_auth.js が出した理由を残す。
    const status = byId('webAuthStatus');
    if (user && !status.textContent.includes('認証を確認できません')) {
      status.textContent = 'このアカウントには管理者権限がありません。';
    }
    return;
  }
  // ID トークンの定期更新でも通知が来る。同じログインなら作業中の画面を保つ。
  const {session} = dashboardState;
  if (session && session.user === user && session.generation === generation) return;
  resetDashboard();
  dashboardState.session = {user, generation};
  startDashboard();
  byId('userInfo').textContent = user.email || user.displayName || '管理者';
  renderAll();
  refreshDashboard();
});
