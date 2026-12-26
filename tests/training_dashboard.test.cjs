// Run with: node --test tests/training_dashboard.test.cjs
// 管理ダッシュボードの集計・状態管理の確認。DOM・Firebase・API は使わない。
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = readFileSync(path.join(__dirname, '../app/static/training_data.js'), 'utf8');

function load({ respond = () => ({ status: 200, body: {} }), IntersectionObserver } = {}) {
  const calls = [];
  const context = vm.createContext({
    window: {
      TsumoAuth: {
        subscribe() {},
        fetch: async (url, options) => {
          calls.push({ url, method: options?.method || 'GET' });
          const { status, body } = await respond(url, options);
          return new Response(JSON.stringify(body), { status });
        },
      },
    },
    document: { getElementById: () => assert.fail('DOM must not be touched'), activeElement: null },
    URL, URLSearchParams, Response, console, clearTimeout, IntersectionObserver,
    setTimeout: () => 0,
    confirm: () => true,
  });
  vm.runInContext(source, context);
  // 状態だけを確かめるため、描画は止める。
  vm.runInContext('renderRegion = renderList = renderCard = renderRetrain = () => {};', context);
  const run = (code) => vm.runInContext(code, context);
  run("dashboardState.session = {user: 'admin', generation: 1}");
  return { context, calls, run, state: () => run('dashboardState') };
}
// vm の中で作られた値は prototype が違うため、JSON にしてから比べる。
const plain = (value) => JSON.parse(JSON.stringify(value));
const entry = (id, tile = '1m') => ({ id, tile_code: tile, source: 'user', created_at: '2026-12-01T00:00:00+00:00' });
const listBody = (entries) => ({
  entries, timeline: [], stats: { total: 500, by_tile_code: { '1m': 500 }, by_source: { user: 500 } },
});

test('shortage uses half of the per-tile average and always includes missing tiles', () => {
  const { context, run } = load();
  const counts = Object.fromEntries(plain(run('TILES')).map((tile) => [tile, 100]));
  Object.assign(counts, { '5mr': 10, P: 60, mystery: 3 });
  delete counts['5sr'];
  const result = context.summarizeTiles({ by_tile_code: counts });
  assert.deepEqual(plain(result.shortages.map((item) => item.tile)), ['5sr', '5mr']);
  assert.equal(result.collected, 36);
  assert.deepEqual(plain(result.unknown), [['mystery', 3]]);
});

test('metric differences compare only the same evaluation mode and keep 0 distinct from unmeasured', () => {
  const { context } = load();
  const history = [
    { evaluated_at: '2026-10-01', tile_accuracy: 0.8, exact_match_rate: 0, mode: 'local' },
    { evaluated_at: '2026-11-01', tile_accuracy: 0.95, exact_match_rate: null, mode: 'pipeline' },
    { evaluated_at: '2026-12-01', tile_accuracy: 0.85, exact_match_rate: null, mode: 'local' },
  ];
  const tile = context.latestMetric(history, 'tile_accuracy');
  assert.equal(tile.previous.evaluated_at, '2026-10-01');
  assert.ok(Math.abs(tile.delta - 0.05) < 1e-9);
  const exact = context.latestMetric(history, 'exact_match_rate');
  assert.equal(exact.latest.evaluated_at, '2026-10-01');
  assert.equal(context.formatRate(exact.latest.exact_match_rate), '0.0%');
  assert.equal(exact.delta, null);
  assert.equal(context.latestMetric([], 'tile_accuracy'), null);
  assert.equal(context.formatRate(undefined), '未計測');
});

test('attention lists only real problems and one entry per failed API', () => {
  const { context, run, state } = load();
  assert.equal(context.attentionItems(state()).length, 0, 'loading is not a problem');
  run(`dashboardState.regions.model.data = {status: 'no_model'};
    dashboardState.regions.history.data = [{status: 'TIMEOUT', create_time: '2026-12-01T00:00:00Z'}, {status: 'SUCCESS'}];
    dashboardState.regions.data.error = dashboardState.list.error = new Error('down');`);
  const items = context.attentionItems(state());
  assert.deepEqual(plain(items.map((item) => item.kind)), ['error', 'warning', 'warning']);
  assert.match(items[2].text, /タイムアウト/);
  run("dashboardState.regions.history.data = [{status: 'CANCELLED'}, {status: 'FAILURE'}]");
  assert.equal(context.attentionItems(state()).length, 2, 'an older failure is no longer current');
});

test('paging asks for one extra entry and appends without replacing existing cards', async () => {
  const all = Array.from({ length: 100 }, (_, i) => entry(`id${i}`));
  const { context, calls, state } = load({
    respond: (url) => {
      const limit = Number(new URL(url, 'http://test').searchParams.get('limit'));
      return { status: 200, body: listBody(all.slice(0, limit)) };
    },
  });
  await context.loadTrainingData('refresh');
  assert.match(calls[0].url, /limit=61&refresh=true/);
  assert.equal(state().list.ids.length, 60);
  assert.equal(state().list.hasMore, true);
  const first = state().cards.get('id0');
  first.draft = '9m';
  await context.loadTrainingData('more');
  assert.equal(state().list.ids.length, 100);
  assert.equal(state().list.hasMore, false);
  assert.equal(state().cards.get('id0'), first);
  await context.loadTrainingData('refresh');
  assert.equal(first.draft, '9m', 'a refresh keeps unsaved edits');
  assert.equal(state().list.ids.length, 100, 'a refresh keeps the loaded pages');
});

test('a refresh retries only the images that failed to load', async () => {
  const observed = new Set();
  let onIntersect;
  class IntersectionObserver {
    constructor(callback) { onIntersect = callback; }
    observe(node) { observed.add(node); }
    unobserve(node) { observed.delete(node); }
  }
  let imageStatus = 503;
  const { context, calls, state } = load({
    IntersectionObserver,
    respond: (url) => (url.includes('/image/')
      ? { status: url.endsWith('/bad') ? imageStatus : 200, body: {} }
      : { status: 200, body: listBody([entry('bad'), entry('good')]) }),
  });
  const imageCalls = () => calls.filter((call) => call.url.includes('/image/')).map((call) => call.url.split('/').pop());
  // 画面内に入った画像だけを読む動きを再現する。
  const showImages = async () => {
    onIntersect([...observed].map((target) => ({ isIntersecting: true, target })));
    await new Promise((resolve) => { setImmediate(resolve); });
  };
  await context.loadTrainingData('refresh');
  const [bad, good] = ['bad', 'good'].map((id) => state().cards.get(id));
  [bad, good].forEach((card) => {
    card.node = { dataset: { id: card.entry.id } };
    observed.add(card.node);
  });
  await showImages();
  assert.deepEqual([bad.imageStatus, good.imageStatus], ['failed', 'ready']);

  imageStatus = 200;
  await context.loadTrainingData('stats');
  await showImages();
  assert.deepEqual(imageCalls(), ['bad', 'good'], 'nothing is retried without a refresh');

  await context.loadTrainingData('refresh');
  await showImages();
  assert.deepEqual([bad.imageStatus, good.imageStatus], ['ready', 'ready']);
  assert.deepEqual(imageCalls(), ['bad', 'good', 'bad'], 'a loaded image is not fetched again');
});

test('a slower response for an old filter does not overwrite the current list', async () => {
  const pending = [];
  const { context, run, state } = load({
    respond: (url) => new Promise((resolve) => { pending.push({ url, resolve }); }),
  });
  run("dashboardState.list.filters = {tile: '1m', source: ''}");
  const old = context.loadTrainingData('filter');
  run("dashboardState.list.filters = {tile: 'E', source: ''}");
  const current = context.loadTrainingData('filter');
  pending[1].resolve({ status: 200, body: listBody([entry('east', 'E')]) });
  await current;
  pending[0].resolve({ status: 200, body: listBody([entry('man')]) });
  await old;
  assert.deepEqual(plain(state().list.ids), ['east']);
});

test('a failed filter change leaves no entries from the previous filter', async () => {
  let status = 200;
  const { context, state } = load({
    respond: () => ({ status, body: status === 200 ? listBody([entry('a')]) : { detail: 'down' } }),
  });
  await context.loadTrainingData('refresh');
  status = 500;
  await context.loadTrainingData('filter');
  assert.equal(state().list.ids.length, 0);
  assert.equal(state().list.error.message, 'down');
  assert.equal(state().regions.data.data.stats.total, 500, 'statistics stay visible');
});

test('saves are sent one at a time and a failure keeps the chosen label', async () => {
  let active = 0;
  const { context, run, state } = load({
    respond: async (url, options) => {
      if (options?.method !== 'PATCH') return { status: 200, body: listBody([entry('a'), entry('b')]) };
      active += 1;
      assert.equal(active, 1, 'the server rewrites one shared index file');
      await new Promise((resolve) => { setImmediate(resolve); });
      active -= 1;
      return url.includes('/b?') ? { status: 503, body: { detail: 'down' } } : { status: 200, body: {} };
    },
  });
  await context.loadTrainingData('refresh');
  const [a, b] = ['a', 'b'].map((id) => state().cards.get(id));
  a.draft = '2m';
  b.draft = '3m';
  context.saveEntry(a);
  await context.saveEntry(b);
  assert.deepEqual([a.phase, a.entry.tile_code, a.draft], ['saved', '2m', null]);
  assert.deepEqual([b.phase, b.entry.tile_code, b.draft], ['failed', '1m', '3m']);
  assert.match(b.message, /保存できませんでした: down/);
  assert.equal(run('dashboardState.mutationCount'), 1);
});

test('a card disappears only after the delete succeeds and does not return from a stale list', async () => {
  let status = 500;
  const { context, state } = load({
    respond: (_url, options) => (options?.method === 'DELETE'
      ? { status, body: { detail: 'down' } } : { status: 200, body: listBody([entry('a'), entry('b')]) }),
  });
  await context.loadTrainingData('refresh');
  await context.deleteEntry(state().cards.get('a'));
  assert.deepEqual(plain(state().list.ids), ['a', 'b']);
  assert.equal(state().cards.get('a').phase, 'failed');
  status = 200;
  await context.deleteEntry(state().cards.get('a'));
  assert.deepEqual(plain(state().list.ids), ['b']);
  await context.loadTrainingData('refresh');
  assert.deepEqual(plain(state().list.ids), ['b']);
});

test('a queued save is dropped when the session changes', async () => {
  const { context, calls, run, state } = load({
    respond: () => ({ status: 200, body: listBody([entry('a')]) }),
  });
  await context.loadTrainingData('refresh');
  const card = state().cards.get('a');
  card.draft = '2m';
  const save = context.saveEntry(card);
  run("dashboardState = createDashboardState(); dashboardState.session = {user: 'other', generation: 2}");
  await save;
  assert.equal(calls.filter((call) => call.method === 'PATCH').length, 0);
});

test('retraining cannot start twice and polling ends when no build is active', async () => {
  let builds = [];
  const { context, calls, state } = load({
    respond: (url, options) => {
      if (options?.method === 'POST') {
        builds = [{ build_id: 'new', status: 'WORKING' }];
        return { status: 200, body: { build_id: 'new' } };
      }
      return { status: 200, body: url.includes('retraining-history') ? { builds } : { status: 'no_model' } };
    },
  });
  let timers = 0;
  context.setTimeout = () => { timers += 1; return timers; };
  await context.startRetraining();
  assert.equal(context.trainingIsActive(state()), true);
  assert.equal(timers, 1);
  await context.startRetraining();
  assert.equal(calls.filter((call) => call.method === 'POST').length, 1);
  builds = [{ build_id: 'new', status: 'FAILURE' }];
  await context.loadHistory();
  assert.equal(timers, 1, 'polling stops');
  assert.equal(state().retrain.error, true);
  assert.match(state().retrain.message, /失敗/);
});
