import 'package:dio/dio.dart';

import '../config.dart';
import 'auth_service.dart';
import 'history_service.dart';
import 'question_template_service.dart';

/// Closes the signed-in account on the server, then clears its traces here.
class AccountDeletionService {
  AccountDeletionService({
    Dio? dio,
    String? Function()? currentUidProvider,
    Future<String> Function()? tokenProvider,
    HistoryService? history,
    QuestionTemplateService? questionTemplates,
    Future<void> Function()? signOut,
  }) : _dio =
           dio ??
           Dio(
             BaseOptions(
               connectTimeout: const Duration(seconds: 10),
               // The server walks through every stored upload before replying.
               receiveTimeout: const Duration(minutes: 5),
             ),
           ),
       _currentUidProvider =
           currentUidProvider ?? (() => AuthService.currentUser?.uid),
       _tokenProvider = tokenProvider ?? (() => AuthService.idToken()),
       _history = history ?? HistoryService(),
       _questionTemplates = questionTemplates ?? QuestionTemplateService(),
       _signOut = signOut ?? AuthService.signOut;

  final Dio _dio;
  final String? Function() _currentUidProvider;
  final Future<String> Function() _tokenProvider;
  final HistoryService _history;
  final QuestionTemplateService _questionTemplates;
  final Future<void> Function() _signOut;

  /// Throws, leaving this device untouched, unless the server confirms that
  /// the account is gone. Returns whether the device was fully cleared too.
  Future<bool> deleteAccount() async {
    final uid = _currentUidProvider();
    if (uid == null) throw StateError('Google login is required.');
    final token = await _tokenProvider();
    await _dio.delete<dynamic>(
      '${AppConfig.apiBaseUrl}/api/v1/me/account',
      options: Options(headers: {'Authorization': 'Bearer $token'}),
    );

    var cleared = true;
    for (final step in <Future<void> Function()>[
      () => _history.forgetAccount(uid),
      () => _questionTemplates.forgetAccount(uid),
      _signOut,
    ]) {
      try {
        await step();
      } catch (_) {
        // The account no longer exists, so the remaining steps must still run.
        cleared = false;
      }
    }
    return cleared;
  }
}
