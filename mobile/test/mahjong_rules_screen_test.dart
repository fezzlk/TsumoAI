import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:tsumoai_mobile/models/score_request.dart';
import 'package:tsumoai_mobile/screens/mahjong_rules_screen.dart';

void main() {
  testWidgets('chip details appear only when chips are enabled', (tester) async {
    var settings = const MahjongRuleSettings();
    await tester.pumpWidget(
      MaterialApp(
        home: MahjongRulesScreen(
          settings: settings,
          onChanged: (value) => settings = value,
        ),
      ),
    );

    expect(find.text('副露ありでも有効'), findsNothing);
    final chips = find.widgetWithText(SwitchListTile, 'チップ');
    await tester.scrollUntilVisible(chips, 100);
    await tester.pumpAndSettle();
    await tester.tap(chips);
    await tester.pump();

    expect(settings.chipsEnabled, isTrue);
    expect(find.text('副露ありでも有効'), findsOneWidget);
  });

  testWidgets('calculation rule changes are returned immediately', (
    tester,
  ) async {
    var settings = const MahjongRuleSettings();
    await tester.pumpWidget(
      MaterialApp(
        home: MahjongRulesScreen(
          settings: settings,
          onChanged: (value) => settings = value,
        ),
      ),
    );

    // 赤牌 defaults to あり; its なし is the first なし on the screen.
    await tester.tap(find.text('なし').first);
    await tester.pump();

    expect(settings.rules.akaAri, isFalse);
  });

  testWidgets('three-player ron honba can be switched to 300 and is kept', (
    tester,
  ) async {
    // The narrowest supported width: the longest row must still fit.
    tester.view.physicalSize = const Size(320, 640);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    var settings = const MahjongRuleSettings();
    expect(settings.rules.sanmaRonHonba, 200);
    await tester.pumpWidget(
      MaterialApp(
        home: MahjongRulesScreen(
          settings: settings,
          onChanged: (value) => settings = value,
        ),
      ),
    );

    await tester.scrollUntilVisible(find.text('300点'), 100);
    await tester.tap(find.text('300点'));
    await tester.pump();

    expect(settings.rules.sanmaRonHonba, 300);
    expect(settings.rules.toJson()['sanma_ron_honba'], 300);
    final restored = MahjongRuleSettings.fromJson(settings.toJson());
    expect(restored.rules.sanmaRonHonba, 300);
    // Settings saved before this rule existed fall back to the default.
    expect(RuleSet.fromJson(const {}).sanmaRonHonba, 200);
  });
}
