// 撮影・結果・設定などの画面を撮る。generate.sh が、アプリの複製の
// mobile/test/screenshots/ に置いて実行する。
import 'dart:async';
import 'dart:io';
import 'dart:math' as math;
import 'dart:ui' as ui;

import 'package:camera_platform_interface/camera_platform_interface.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:tsumoai_mobile/config.dart';
import 'package:tsumoai_mobile/main.dart';
import 'package:tsumoai_mobile/models/score_request.dart';
import 'package:tsumoai_mobile/models/history_entry.dart';
import 'package:tsumoai_mobile/models/match_state.dart';
import 'package:tsumoai_mobile/models/scan_purpose.dart';
import 'package:tsumoai_mobile/screens/history_screen.dart';
import 'package:tsumoai_mobile/screens/match_home_screen.dart';
import 'package:tsumoai_mobile/screens/north_count_screen.dart';
import 'package:tsumoai_mobile/screens/scan_screen.dart';
import 'package:tsumoai_mobile/screens/settings_screen.dart';
import 'package:tsumoai_mobile/screens/training_data_screen.dart';
import 'package:tsumoai_mobile/services/auth_service.dart';
import 'package:tsumoai_mobile/services/history_service.dart';
import 'package:tsumoai_mobile/services/test_hand_image.dart';
import 'package:tsumoai_mobile/widgets/photo_input.dart';
import 'package:tsumoai_mobile/widgets/screen_header.dart';
import 'package:tsumoai_mobile/widgets/purpose_switch_dialogs.dart';

import 'screenshot_theme.dart';

const out = String.fromEnvironment('SCREENSHOT_DIR');
const cams = [
  CameraDescription(name: 'back', lensDirection: CameraLensDirection.back, sensorOrientation: 90),
];
late Uint8List previewBytes;

class FakeCamera extends CameraPlatform {
  @override
  Future<int> createCameraWithSettings(CameraDescription d, MediaSettings? s) async => 1;
  @override
  Future<int> createCamera(CameraDescription d, ResolutionPreset? p, {bool enableAudio = false}) async => 1;
  @override
  Stream<CameraInitializedEvent> onCameraInitialized(int id) => Stream.value(
    const CameraInitializedEvent(1, 1280, 720, ExposureMode.auto, false, FocusMode.auto, false));
  @override
  Future<void> initializeCamera(int id, {ImageFormatGroup imageFormatGroup = ImageFormatGroup.unknown}) async {}
  @override
  Stream<DeviceOrientationChangedEvent> onDeviceOrientationChanged() => StreamController<Never>.broadcast().stream;
  @override
  Stream<CameraErrorEvent> onCameraError(int id) => StreamController<Never>.broadcast().stream;
  @override
  Stream<CameraClosingEvent> onCameraClosing(int id) => StreamController<Never>.broadcast().stream;
  @override
  Future<void> lockCaptureOrientation(int id, DeviceOrientation o) async {}
  @override
  Future<void> setFlashMode(int id, FlashMode m) async {}
  @override
  Future<void> dispose(int id) async {}
  @override
  Widget buildPreview(int id) => ColoredBox(
    color: const Color(0xFF125C3A),
    child: Align(alignment: const Alignment(0, 0.06), child: FractionallySizedBox(widthFactor: .82, child: Image.memory(previewBytes, fit: BoxFit.fitWidth))),
  );
}

Future<void> settle(WidgetTester t, {int rounds = 8, int ms = 120}) async {
  for (var i = 0; i < rounds; i++) {
    await t.runAsync(() => Future<void>.delayed(Duration(milliseconds: ms)));
    await t.pump(const Duration(milliseconds: 400));
  }
}

Future<void> shot(WidgetTester t, String name) async {
  await settle(t, rounds: 3);
  final b = t.renderObject<RenderRepaintBoundary>(find.byKey(const ValueKey('shot')));
  await t.runAsync(() async {
    final im = await b.toImage(pixelRatio: 2);
    final png = await im.toByteData(format: ui.ImageByteFormat.png);
    await File('$out/$name.png').writeAsBytes(png!.buffer.asUint8List());
  });
  debugPrint('shot $name');
}

Future<void> show(WidgetTester t, Widget w, {double height = 874, bool push = false}) async {
  t.view.devicePixelRatio = 2;
  t.view.physicalSize = Size(402, height) * 2;
  t.view.padding = const FakeViewPadding(top: 40, bottom: 40);
  addTearDown(t.view.reset);
  await t.pumpWidget(const SizedBox());
  await t.pumpWidget(RepaintBoundary(
    key: const ValueKey('shot'),
    child: MaterialApp(debugShowCheckedModeBanner: false, theme: screenshotTheme(), home: w),
  ));
  await settle(t);
  if (push) {
    final nav = t.state<NavigatorState>(find.byType(Navigator).first);
    unawaited(nav.push(MaterialPageRoute<void>(builder: (_) => w)));
    await settle(t);
  }
}

Future<void> tapText(WidgetTester t, String s, {bool last = false}) async {
  final f = last ? find.text(s).last : find.text(s).first;
  await t.ensureVisible(f);
  await t.pump(const Duration(milliseconds: 300));
  await t.tap(f);
  await settle(t);
}

Future<void> loadHand(WidgetTester t, String label) async {
  await tapText(t, 'テスト牌姿');
  await t.tap(find.widgetWithText(ListTile, label).first);
  await settle(t, rounds: 14);
}

void main() {
  setUpAll(() async {
    Future<void> load(String fam, String path) async {
      final bytes = await File(path).readAsBytes();
      await (FontLoader(fam)..addFont(Future.value(ByteData.sublistView(bytes)))).load();
    }
    await load('Roboto', '/System/Library/Fonts/Hiragino Sans GB.ttc');
    await load('MaterialIcons', '/usr/local/share/flutter/bin/cache/artifacts/material_fonts/MaterialIcons-Regular.otf');
    HttpOverrides.global = null;
    CameraPlatform.instance = FakeCamera();
    AppConfig.setApiBaseUrl(const String.fromEnvironment('API_URL'));
  });

  setUp(() { AuthService.shotAdmin = false; shotHideDev = false; shotHold = Duration.zero; });

  Future<void> prep(WidgetTester t) async {
    HttpOverrides.global = null;
    t.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, (_) async => null);
    final r = await t.runAsync(() => renderTestHand(const ['2m','3m','4m','5m','6m','7m','3p','4p','9p','9p','6s','7s','8s','5p'],
      loadAsset: (p) => File(p).readAsBytes()));
    previewBytes = r!.bytes;
  }

  testWidgets('camera', (t) async {
    await prep(t);
    await show(t, const ScanScreen(cameras: cams));
    await shot(t, 's02_camera');
    await tapText(t, '枠に合わせる');
    await shot(t, 's02b_camera_guides');
    await show(t, const ScanScreen(cameras: []));
    await shot(t, 's02c_camera_error');
    await show(t, Scaffold(body: SafeArea(child: Column(children: [
      const ScreenHeader(title: '点数計算', subtitle: '手牌の写真から確認', trailing: HeaderHomeButton()),
      Expanded(child: PhotoInput(busy: false, onPick: (_) {})),
    ]))));
    await shot(t, 's02d_web_photo_input');
  });

  for (final (p, name, hand) in [
    (ScanPurpose.score, 's04a_score', '平和'),
    (ScanPurpose.wait, 's04b_wait', '平和'),
    (ScanPurpose.discard, 's04c_discard', '平和'),
    (ScanPurpose.callAdvice, 's04d_call', '平和'),
  ]) {
    testWidgets(name, (t) async {
      await prep(t);
      AuthService.shotAdmin = true;
      shotHideDev = true;
      if (p == ScanPurpose.score) {
        shotHold = const Duration(seconds: 6);
        await show(t, ScanScreen(cameras: cams, purpose: p));
        await tapText(t, 'テスト牌姿');
        await shot(t, 's90_test_hands');
        await t.tap(find.widgetWithText(ListTile, hand).first);
        await settle(t, rounds: 4);
        await shot(t, 's03_detecting');
        shotHold = Duration.zero;
        await settle(t, rounds: 20);
      } else {
        await show(t, ScanScreen(cameras: cams, purpose: p));
        await loadHand(t, hand);
      }
      await shot(t, '${name}_before');
      if (p == ScanPurpose.score) {
        await tapText(t, '写真・枚数');
        await shot(t, 's04_recognition_open');
        await tapText(t, '写真・枚数');
        await tapText(t, '副露を追加');
        await shot(t, 's04_meld_dialog');
        await t.tap(find.byType(CloseButton).first);
        await settle(t);
        await tapText(t, '和了牌を選択').catchError((_) {});
        await settle(t);
      }
      final run = find.text('実行');
      if (run.evaluate().isNotEmpty) {
        await t.tap(run.first);
        await settle(t, rounds: 25);
      }
      await shot(t, '${name}_after');
      t.view.physicalSize = const Size(402, 1500) * 2;
      await settle(t);
      await shot(t, '${name}_full');
      t.view.physicalSize = const Size(402, 874) * 2;
      await settle(t);
      if (p == ScanPurpose.callAdvice) {
        final c = find.textContaining('上家から切られた場合のみ成立').first;
        await t.ensureVisible(c); await settle(t);
        await t.tap(c); await settle(t);
        await shot(t, 's04e_call_detail');
      }
      if (find.text('同じ牌で別の確認をする').evaluate().isNotEmpty && p == ScanPurpose.score) {
        await tapText(t, '同じ牌で別の確認をする');
        await shot(t, 's04_switch_dialog');
        await tapText(t, '待ち確認', last: true);
        await shot(t, 's04_remove_tile_dialog');
      }
    });
  }

  testWidgets('match', (t) async {
    await prep(t);
    AuthService.shotAdmin = true;
    shotHideDev = true;
    final m = MatchState()..recordWin(TableSeat.right);
    m.setDoraIndicators(const []);
    await show(t, MatchHomeScreen(cameras: cams, autoClassify: true, showTrainingDataActions: false, matchState: m));
    await tapText(t, '流局');
    await shot(t, 's05b_draw_dialog');
    await t.tap(find.byType(CloseButton).first);
    await settle(t);
    await t.tap(find.text('起家の右隣'), warnIfMissed: false);
    await settle(t);
    await loadHand(t, '平和');
    await shot(t, 's06a_riichi');
    await tapText(t, 'はい');
    await shot(t, 's06b_dora');
    await tapText(t, 'あとで');
    await shot(t, 's06c_ura');
    await tapText(t, 'あとで');
    await shot(t, 's06d_match_before');
    await tapText(t, '実行');
    await settle(t, rounds: 20);
    t.view.physicalSize = const Size(402, 1500) * 2;
    await settle(t);
    await shot(t, 's06d_match_result');
  });

  testWidgets('match sanma', (t) async {
    await prep(t);
    await show(t, const NorthCountScreen());
    await shot(t, 's07_north_count');
  });

  testWidgets('homes', (t) async {
    await prep(t);
    Widget home({String v = 'yonma', bool active = false, MatchState? m}) => HomeScreen(
      cameras: cams, variant: v, onVariantChanged: (_) {}, autoClassify: true, roundWind: 'E',
      showTrainingDataActions: AuthService.shotAdmin, ruleSettings: const MahjongRuleSettings(),
      matchState: m ?? MatchState(), matchActive: active,
      onAutoClassifyChanged: (_) {}, onRoundWindChanged: (_) {}, onShowTrainingDataActionsChanged: (_) {},
      onRuleSettingsChanged: (_) {}, onAuthenticationChanged: () async {}, onMatchStarted: () {}, onMatchReturned: () {}, onMatchEnded: () {});
    await show(t, home());
    await shot(t, 's01_home');
    await show(t, home(active: true, m: MatchState()..recordWin(TableSeat.right)));
    await shot(t, 's01b_home_match_active');
    await show(t, home(v: 'sanma'));
    await shot(t, 's01c_home_sanma');
    AuthService.shotAdmin = true;
    Widget settings() => SettingsScreen(autoClassify: true, onAutoClassifyChanged: (_) {}, showTrainingDataActions: false,
      onShowTrainingDataActionsChanged: (_) {}, ruleSettings: const MahjongRuleSettings(), onRuleSettingsChanged: (_) {});
    AuthService.shotAdmin = false;
    await show(t, settings(), height: 1040);
    await shot(t, 's08_settings');
    await tapText(t, '利用履歴を削除');
    await shot(t, 's08b_delete_history');
    await show(t, const NorthCountScreen());
  });

  testWidgets('dev', (t) async {
    await prep(t);
    AuthService.shotAdmin = true;
    await show(t, DeveloperSettingsScreen(showTrainingDataActions: true, onShowTrainingDataActionsChanged: (_) {}), push: true);
    await shot(t, 's20_developer_settings');
    await show(t, const TrainingDataScreen(cameras: cams));
    await shot(t, 's21_training_camera');
    await show(t, HistoryDetailScreen(entry: HistoryEntry(
      id: 'a', createdAt: DateTime(2026, 12, 26, 9, 30), updatedAt: DateTime(2026, 12, 26, 9, 30),
      purpose: 'discard', title: '何切る', summary: '第一候補 五筒', roundLabel: '東2局',
      details: const {
        'tiles': ['2m','3m','4m','5m','6m','7m','3p','4p','9p','9p','6s','7s','8s','5p'],
        'context': {'round_wind': 'E', 'seat_wind': 'S'},
        'result': {'shanten': 1, 'discards': [
          {'discard': '9p','shanten': 1,'total_remaining': 12,'improving_tiles': [{'tile':'2p','remaining':4}]}]},
        'ai_conversation': [
          {'role': 'user', 'content': '親リーチの状況です。何を切る？'},
          {'role': 'assistant', 'content': '安全牌を優先し、受け入れを残す打牌がおすすめです。'}],
      },
    ), service: HistoryService()), push: true);
    await shot(t, 's11_history_detail');
  });
}
