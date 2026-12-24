import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:dio/dio.dart';
import 'package:firebase_auth/firebase_auth.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:tsumoai_mobile/models/history_entry.dart';
import 'package:tsumoai_mobile/models/score_request.dart';
import 'package:tsumoai_mobile/screens/settings_screen.dart';
import 'package:tsumoai_mobile/services/account_deletion_service.dart';
import 'package:tsumoai_mobile/services/auth_service.dart';
import 'package:tsumoai_mobile/services/history_service.dart';
import 'package:tsumoai_mobile/services/question_template_service.dart';

class _FakeUser extends Fake implements User {
  @override
  String get uid => 'me';

  @override
  String? get email => 'me@example.com';
}

/// Answers every request with [status], recording what was asked.
Dio _server(int status, List<RequestOptions> requests) =>
    Dio()
      ..interceptors.add(
        InterceptorsWrapper(
          onRequest: (options, handler) {
            requests.add(options);
            final response = Response<dynamic>(
              requestOptions: options,
              statusCode: status,
              data: const {'status': 'ok'},
            );
            if (status == 200) return handler.resolve(response);
            handler.reject(
              DioException.badResponse(
                statusCode: status,
                requestOptions: options,
                response: response,
              ),
            );
          },
        ),
      );

class _FakeDeletion extends Fake implements AccountDeletionService {
  _FakeDeletion(this.result);

  final Future<bool> Function() result;
  int calls = 0;

  @override
  Future<bool> deleteAccount() {
    calls++;
    return result();
  }
}

void main() {
  group('AccountDeletionService', () {
    late Directory directory;
    late List<RequestOptions> requests;
    late int signOuts;

    File history() => File('${directory.path}/usage_history.json');
    File templates() => File('${directory.path}/question_templates.json');
    List<String> owners(File file) => [
      for (final item in jsonDecode(file.readAsStringSync()) as List)
        '${(item as Map)['account_uid']}',
    ];

    setUp(() async {
      directory = await Directory.systemTemp.createTemp('account-deletion-');
      requests = [];
      signOuts = 0;
      final now = DateTime.utc(2026, 12, 24);
      history().writeAsStringSync(
        jsonEncode([
          for (final owner in ['me', 'other', null])
            HistoryEntry(
              id: 'history-$owner',
              createdAt: now,
              updatedAt: now,
              purpose: 'wait',
              title: '待ち確認',
              summary: '',
              details: const {},
              accountUid: owner,
            ).toJson(),
        ]),
      );
      templates().writeAsStringSync(
        jsonEncode([
          for (final owner in ['me', 'other', null])
            {
              'id': 'template-$owner',
              'name': 'name',
              'body': 'body-$owner',
              'created_at': now.toIso8601String(),
              'updated_at': now.toIso8601String(),
              'account_uid': owner,
            },
        ]),
      );
    });
    tearDown(() => directory.delete(recursive: true));

    AccountDeletionService service(int status, {String? uid = 'me'}) =>
        AccountDeletionService(
          dio: _server(status, requests),
          currentUidProvider: () => uid,
          tokenProvider: () async => 'token',
          history: HistoryService(directoryProvider: () async => directory),
          questionTemplates: QuestionTemplateService(
            directoryProvider: () async => directory,
          ),
          signOut: () async => signOuts++,
        );

    test('clears only the deleted account and signs out', () async {
      expect(await service(200).deleteAccount(), isTrue);

      expect(requests.single.method, 'DELETE');
      expect(requests.single.path, endsWith('/api/v1/me/account'));
      expect(requests.single.headers['Authorization'], 'Bearer token');
      expect(owners(history()), ['other', 'null']);
      expect(owners(templates()), ['other', 'null']);
      expect(signOuts, 1);
    });

    test('changes nothing here when the server fails', () async {
      final before = [
        history().readAsStringSync(),
        templates().readAsStringSync(),
      ];
      await expectLater(
        service(503).deleteAccount(),
        throwsA(isA<DioException>()),
      );
      expect([
        history().readAsStringSync(),
        templates().readAsStringSync(),
      ], before);
      expect(signOuts, 0);
    });

    test('does not call the server when signed out', () async {
      await expectLater(
        service(200, uid: null).deleteAccount(),
        throwsStateError,
      );
      expect(requests, isEmpty);
    });

    for (final unreadable in ['broken', '{}']) {
      test('keeps an unreadable file ($unreadable) and signs out', () async {
        for (final (file, other) in [
          (templates(), history()),
          (history(), templates()),
        ]) {
          final original = file.readAsStringSync();
          file.writeAsStringSync(unreadable);
          expect(await service(200).deleteAccount(), isFalse);
          expect(file.readAsStringSync(), unreadable);
          expect(owners(other), ['other', 'null']);
          file.writeAsStringSync(original);
        }
        expect(signOuts, 2);
      });
    }
  });

  group('SettingsScreen', () {
    tearDown(() => AuthService.debugCurrentUser = null);

    Future<void> open(
      WidgetTester tester, {
      AccountDeletionService? service,
      Future<void> Function()? onAuthenticationChanged,
    }) async {
      await tester.pumpWidget(
        MaterialApp(
          home: SettingsScreen(
            autoClassify: true,
            onAutoClassifyChanged: (_) {},
            showTrainingDataActions: false,
            onShowTrainingDataActionsChanged: (_) {},
            ruleSettings: const MahjongRuleSettings(),
            onRuleSettingsChanged: (_) {},
            onAuthenticationChanged: onAuthenticationChanged,
            accountDeletionService: service,
          ),
        ),
      );
      await tester.pumpAndSettle();
    }

    Future<void> openDialog(WidgetTester tester) async {
      await tester.scrollUntilVisible(find.text('アカウントを削除'), 200);
      await tester.pumpAndSettle();
      await tester.tap(find.text('アカウントを削除'));
      await tester.pumpAndSettle();
      expect(find.textContaining('取り消しはできません'), findsOneWidget);
    }

    testWidgets('hides account deletion when signed out', (tester) async {
      await open(tester);
      await tester.drag(find.byType(ListView), const Offset(0, -3000));
      await tester.pumpAndSettle();
      expect(find.text('プライバシーポリシー'), findsOneWidget);
      expect(find.text('アカウントを削除'), findsNothing);
    });

    testWidgets('cancelling keeps the account', (tester) async {
      AuthService.debugCurrentUser = _FakeUser();
      final service = _FakeDeletion(() async => true);
      await open(tester, service: service);
      await openDialog(tester);
      await tester.tap(find.text('キャンセル'));
      await tester.pumpAndSettle();
      expect(service.calls, 0);
      expect(find.text('アカウントを削除'), findsOneWidget);
    });

    testWidgets('deletes once and returns to the signed-out state', (
      tester,
    ) async {
      AuthService.debugCurrentUser = _FakeUser();
      final server = Completer<bool>();
      final service = _FakeDeletion(() => server.future);
      var refreshes = 0;
      await open(
        tester,
        service: service,
        onAuthenticationChanged: () async => refreshes++,
      );
      await openDialog(tester);
      await tester.tap(find.text('削除する'));
      await tester.pumpAndSettle();

      expect(find.text('アカウントを削除しました'), findsNothing);
      await tester.tap(find.text('アカウントを削除しています…'));
      await tester.pumpAndSettle();
      expect(find.byType(AlertDialog), findsNothing);

      AuthService.debugCurrentUser = null;
      server.complete(true);
      await tester.pumpAndSettle();
      expect(service.calls, 1);
      expect(refreshes, 1);
      expect(find.text('アカウントを削除しました'), findsOneWidget);
      expect(find.text('アカウントを削除'), findsNothing);
    });

    for (final (status, advice) in [(503, '通信状態を確認して'), (401, 'ログインし直して')]) {
      testWidgets('reports a $status failure and allows a retry', (
        tester,
      ) async {
        AuthService.debugCurrentUser = _FakeUser();
        final request = RequestOptions();
        final service = _FakeDeletion(
          () async => throw DioException.badResponse(
            statusCode: status,
            requestOptions: request,
            response: Response(requestOptions: request, statusCode: status),
          ),
        );
        await open(tester, service: service);
        await openDialog(tester);
        await tester.tap(find.text('削除する'));
        await tester.pumpAndSettle();
        expect(find.textContaining('アカウントを削除できませんでした'), findsOneWidget);
        expect(find.textContaining(advice), findsOneWidget);
        expect(find.text('アカウントを削除しました'), findsNothing);
        expect(find.text('アカウントを削除'), findsOneWidget);
      });
    }
  });
}
